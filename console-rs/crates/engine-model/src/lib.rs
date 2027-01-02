//! # engine-model
//!
//! [`EngineMixer`] implements [`rack::MixerModel`] over the UA Mixer Engine: a
//! [`ua_engine::Store`] (live, or a snapshot offline), its [`Topology`](ua_engine::Topology), the
//! lock-free [`MeterStore`](ua_engine::MeterStore) and the gated writer. A port of ConsoleLab's
//! Swift `ConsoleScreens/EngineMixer.swift`.
//!
//! ```no_run
//! use engine_model::EngineMixer;
//! use rack::MixerModel;
//!
//! let mut mixer = EngineMixer::connect(ua_engine::Endpoint::parse("127.0.0.1:4710"), false); // read-only
//! loop {
//!     let changed = mixer.pump();          // once per frame: applies queued engine updates
//!     let strips = mixer.inputs();         // rack builds the window from the model
//!     # let _ = (changed, strips);
//!     # break;
//! }
//! ```
//!
//! Strip ids are the engine node paths (`/devices/0/inputs/0`, `/devices/0/auxs/1`).
//! [`rack::Action`]s map to writes: `GestureBegin`/`GestureEnd` → `begin_gesture`/`end_gesture`
//! (one `/UndoRecording` step), `Set` → coalesced `set`, `Toggle` → `commit` of the negated
//! value. `Tap`s (insert slots) are queued for the app ([`EngineMixer::take_taps`];
//! [`EngineMixer::insert_slot`] resolves the slot, whose plug-in parameters are at
//! [`InsertPaths::parameter`](ua_engine::InsertPaths::parameter)).

mod inserts;
mod settings;
mod sessions;
mod menus;
mod presets;
mod preamps;
mod slots;
mod surfaces;
mod midi;
mod correction;
mod panel;
mod local_panel;
pub use panel::{PanelControl, PanelOutput, PanelSurface, SurfaceInsert, SurfacePlugin};
mod input_fx;
pub use input_fx::{InputEditor, InputEffect, InputFx, InputFxState, InputPositions, InputSlot};
mod panel_monitor;
mod desktop;
pub use desktop::{Desktop, DesktopInput};

pub use preamps::PhysicalPreamp;
pub use slots::{SlotInfo, SlotSource};

use std::cell::{Cell, RefCell};
use std::path::Path;
use std::sync::Arc;
use std::time::{Duration, Instant};

use rack::geometry::StripKind;
use rack::model::{
    CueOutput, EngineSettings, HeadphoneOutput, InsertLabel, InsertState, MainState, MeterFrame,
    MixerModel, MonitorOptions, MonitorState, PluginEntry, PreampState, SendState, StatusInfo,
    StripInfo,
};
use rack::ballistics::{Hold, MeterBank};
use rack::{Action, Control, ControlId};
use ua_engine::{
    AuxStrip, Endpoint, InputKind, InputStrip, InsertPaths, MeterPaths, MeterReading, Options,
    SendPaths, Snapshot, Store, Value, tapers,
};

/// The preamp layout name in the skin (`preamp_channel_strip_controls.json`).
pub const PREAMP_LAYOUT: &str = "preamp_channel_strip_controls";
/// Insert slots Console's mixer shows per strip.
pub const INSERT_SLOTS: usize = 4;
/// `Control::Insert` index rack uses for the Unison slot.
pub const UNISON_SLOT: u8 = 255;

#[derive(Clone, Copy, PartialEq, Eq)]
enum PanelMode {
    Normal,
    Live,
    Offline,
    // A normal engine replaced the observer. Require an explicit WRITES
    // action before sending anything to a possibly different device.
    EngineChanged,
}

const PANEL_TIMEOUT: Duration = Duration::from_secs(2);

/// `rack::MixerModel` backed by the engine.
pub struct EngineMixer {
    store: Store,
    live_meters: bool,
    meters_asleep: bool,
    panel: PanelMode,
    panel_surface: PanelSurface,
    panel_device: Option<usize>,
    surface_edits: panel::SurfaceEdits,
    panel_only: bool,
    local_panel: Option<local_panel::Controls>,
    monitor_client: Option<panel_monitor::Client>,
    desktop: Option<Desktop>,
    taps: Vec<ControlId>,
    /// Plug-in name copied with the COPY modifier / insert menu, pasted into an empty slot.
    clipboard: Option<String>,
    native_load_notice: Option<(String, Instant)>,
    pending_inserts: Vec<InsertPaths>,
    /// UA Mixer Helper (4720) for native inserts and helper state.
    helper: Option<ua_engine::HelperStore>,
    automatic_helper: Option<slots::AutomaticHelper>,
    /// Console's client-side preferences (Settings › OPTIONS / MIDI). Saved to `prefs_path`
    /// when one is set ([`EngineMixer::set_prefs_path`]), as Console keeps its own preferences.
    prefs: rack::settings::Prefs,
    prefs_path: Option<std::path::PathBuf>,
    /// The engine's Sessions folder on this computer (Show In Finder), when the engine is local.
    local_sessions_dir: Option<String>,
    midi: midi::MidiState,
    correction: correction::CorrectionState,
    /// Tree revision and per-meter ballistics. A replacement tree can reuse every path.
    ballistics: RefCell<(u64, MeterBank)>,
    /// Epoch of the meter clock.
    meter_epoch: Instant,
    /// The frame's time on the meter clock, set by [`EngineMixer::pump`]; every meter drawn in a
    /// frame is evaluated at it.
    frame_time: Cell<Option<f64>>,
}

impl EngineMixer {
    /// A mixer over an existing store.
    pub fn new(mut store: Store) -> EngineMixer {
        // An existing store may already contain an observer. Lock it even
        // before the first pump, including a malformed marker.
        let local_panel = local_panel::Controls::from_store(&store);
        let panel = if local_panel.is_some() || store.tree().panel_restricted(0) {
            store.set_engine_writes(false);
            PanelMode::Offline
        } else {
            PanelMode::Normal
        };
        let mut mixer = EngineMixer {
            panel_device: None,
            surface_edits: Default::default(),
            panel_surface: PanelSurface::default(),
            store,
            live_meters: true,
            meters_asleep: false,
            panel,
            panel_only: false,
            local_panel,
            monitor_client: None,
            desktop: None,
            taps: Vec::new(),
            clipboard: None,
            native_load_notice: None,
            pending_inserts: Vec::new(),
            helper: None,
            automatic_helper: None,
            prefs: rack::settings::Prefs::default(),
            prefs_path: None,
            local_sessions_dir: None,
            midi: midi::MidiState::default(),
            correction: correction::CorrectionState::default(),
            ballistics: RefCell::default(),
            meter_epoch: Instant::now(),
            frame_time: Cell::new(None),
        };
        mixer.refresh_panel_surface();
        mixer
    }

    /// Connects to an engine. With `writes` false the connection is read-only (it refuses
    /// `set`/`post`) and the writer gate stays closed: controls move locally only. With `writes`
    /// true both gates open.
    pub fn connect(endpoint: Endpoint, writes: bool) -> EngineMixer {
        EngineMixer::connect_with(
            endpoint,
            Options {
                allow_writes: writes,
                ..Options::default()
            },
            writes,
        )
    }

    /// Only accept a live panel observer. Never connect to a helper, load
    /// user preferences or offer to enable engine writes on replacement.
    pub fn connect_panel(endpoint: Endpoint) -> Self {
        let mut store = Store::new();
        store.connect(endpoint, Options {
            allow_writes: false,
            console_hello: false,
            ..Options::default()
        });
        store.set_writes_enabled(false);
        let mut mixer = Self::new(store);
        mixer.panel_only = true;
        mixer.panel = PanelMode::Offline;
        mixer
    }

    /// Display layout is independent of the authenticated observer role.
    pub fn uses_panel(&self) -> bool {
        self.panel_only || self.panel_device.is_some()
    }

    pub fn panel_only(&self) -> bool {
        self.panel_only
    }

    pub fn panel_live(&self) -> bool {
        self.panel == PanelMode::Live
            && self.store.status() == &ua_engine::Status::Live
            && self.store.tree().is_panel(0)
            && matches!(self.store.value("/devices/0/DeviceOnline"), Some(Value::Bool(true)))
            && self.store.meters().last_panel_progress().is_some_and(|t| t.elapsed() < PANEL_TIMEOUT)
    }

    fn panel_offline(&self) -> bool {
        // A heartbeat can expire between pumping the store and rendering.
        self.panel == PanelMode::Offline || (self.panel == PanelMode::Live && !self.panel_live())
    }

    /// Like [`EngineMixer::connect`] with explicit connection options; `writes` opens the writer
    /// gate (it has no effect unless `options.allow_writes` is set too).
    pub fn connect_with(endpoint: Endpoint, options: Options, writes: bool) -> EngineMixer {
        // The default port can also serve a passive observer. Wait for the
        // engine tree to identify its role before opening the helper socket.
        let automatic_helper = Self::helper_endpoint(&endpoint).map(|helper| slots::AutomaticHelper {
            engine: endpoint.clone(),
            helper,
            writes: writes && options.allow_writes,
        });
        let local = is_loopback(&endpoint.host);
        let mut store = Store::new();
        store.connect(endpoint, options);
        store.set_writes_enabled(writes);
        let mut mixer = EngineMixer::new(store);
        if mixer.local_panel.is_some() {
            return mixer;
        }
        if local {
            mixer.local_sessions_dir = default_sessions_dir();
        }
        mixer.automatic_helper = automatic_helper;
        mixer
    }

    /// Offline, from a snapshot file (ConsoleLab snapshot, raw engine reply or open-apollo device
    /// map). Writes move local values only.
    pub fn from_snapshot(path: impl AsRef<Path>) -> ua_engine::Result<EngineMixer> {
        Ok(EngineMixer::new(Store::from_snapshot(Snapshot::load(
            path,
        )?)))
    }

    /// Applies queued engine updates and timed work (writer flush, echo holds). Call once per
    /// frame. Returns true when values, topology or status changed (meters are separate: see
    /// [`EngineMixer::meter_generation`]).
    pub fn pump(&mut self) -> bool {
        self.frame_time.set(Some(self.meter_epoch.elapsed().as_secs_f64()));
        let was_live = self.store.status() == &ua_engine::Status::Live;
        let previous_tree = self.store.tree_revision();
        let engine = self.store.drain();
        self.poll_artwork_inserts();
        let previous = self.panel;
        self.refresh_panel_surface();
        if self.store.tree().panel_restricted(0) {
            // A wedged observer can leave its TCP connection open indefinitely.
            self.panel = if self.store.status() == &ua_engine::Status::Live
                && self.store.tree().is_panel(0)
                && matches!(self.store.value("/devices/0/DeviceOnline"), Some(Value::Bool(true)))
                && self.panel_ready()
                && self.store.meters().last_panel_progress().is_some_and(|t| t.elapsed() < PANEL_TIMEOUT)
            {
                PanelMode::Live
            } else {
                PanelMode::Offline
            };
        } else if self.panel_only || self.local_panel.is_some() {
            self.panel = PanelMode::Offline;
        } else if previous != PanelMode::Normal {
            self.panel = PanelMode::EngineChanged;
        }
        if previous != self.panel || (was_live && self.store.status() != &ua_engine::Status::Live) {
            *self.ballistics.get_mut() = Default::default();
        }
        let cancelled = self.invalidate_surface_turn();
        let helper = self.pump_helper(previous_tree);
        if self.panel != PanelMode::Normal {
            if previous == PanelMode::Normal {
                // Discard pending replies and timers from the previous engine.
                self.midi = midi::MidiState::default();
                self.correction = correction::CorrectionState::default();
            }
            // The Store and the socket have independently configurable gates.
            self.store.set_engine_writes(false);
            let live = self.panel_live();
            let peer = self.local_panel.as_mut().is_some_and(|p| p.poll(&mut self.store, live));
            let desktop = self.desktop.as_mut().is_some_and(Desktop::poll);
            let monitor = self.poll_monitor();
            return engine || helper || monitor || desktop || peer || cancelled || previous != self.panel;
        }
        let midi = self.poll_midi();
        let correction = self.poll_correction();
        engine || helper || midi || correction || cancelled
    }

    /// Sets the meter clock (seconds) the next frames are drawn at, as [`EngineMixer::pump`] does
    /// with the wall clock: for tests and scripted runs that step time themselves.
    pub fn set_meter_time(&self, seconds: f64) {
        self.frame_time.set(Some(seconds));
    }

    /// Alias of [`EngineMixer::pump`].
    pub fn drain(&mut self) -> bool {
        self.pump()
    }

    /// When [`EngineMixer::pump`] next has timed work (to schedule a wake-up).
    pub fn next_deadline(&self) -> Option<Instant> {
        let helper = self.helper.as_ref().and_then(|h| h.next_deadline());
        // A stalled TCP connection may never send another frame to wake us.
        let expiry = if self.panel == PanelMode::Live {
            self.store.meters().last_panel_progress().map(|t| t + PANEL_TIMEOUT)
        } else {
            None
        };
        self.store.next_deadline().into_iter().chain(helper).chain(expiry)
            .chain(self.midi_deadline()).chain(self.correction_deadline()).min()
    }

    /// Moves on every meter push: redraw meters when it changes.
    pub fn meter_generation(&self) -> u64 {
        self.store.meters().generation()
    }

    pub fn store(&self) -> &Store {
        &self.store
    }

    pub fn store_mut(&mut self) -> &mut Store {
        &mut self.store
    }

    /// Off: meters read as silent (for deterministic one-shot renders).
    pub fn set_live_meters(&mut self, on: bool) {
        self.live_meters = on;
    }

    /// Taps since the last call (insert and Unison slots), for opening plug-in windows.
    pub fn take_taps(&mut self) -> Vec<ControlId> {
        std::mem::take(&mut self.taps)
    }

    /// The slot an `Insert(k)` control names (`Insert(255)` is the Unison slot).
    pub fn insert_slot(&self, id: &ControlId) -> Option<InsertPaths> {
        let (Control::Insert(k) | Control::BoundInsert(k, _)) = id.control else {
            return None;
        };
        if k == UNISON_SLOT {
            return self
                .input(&id.strip)?
                .preamp
                .as_ref()
                .map(|p| p.unison.clone());
        }
        let inserts = match self.input(&id.strip) {
            Some(s) => &s.inserts,
            None => &self.aux(&id.strip)?.inserts,
        };
        inserts.get(k as usize).cloned()
    }

    // MARK: lookups

    /// A shown input strip, or the talkback mic strip.
    fn input(&self, id: &str) -> Option<&InputStrip> {
        self.store.topologies().iter().find_map(|t| {
            t.all_inputs.iter().find(|s| s.base == id).or_else(|| t.talkback.strip.as_ref().filter(|s| s.base == id))
        })
    }

    fn aux(&self, id: &str) -> Option<&AuxStrip> {
        self.store.topologies().iter().flat_map(|t| &t.auxes).find(|a| a.base == id)
    }

    fn f64_at(&self, path: &str) -> Option<f64> {
        self.store.value(path).and_then(Value::as_f64)
    }

    fn panel_locked(&self) -> bool {
        self.panel != PanelMode::Normal || self.store.tree().panel_restricted(0)
    }

    fn bool_at(&self, path: &str) -> Option<bool> {
        self.store.value(path).and_then(Value::as_bool)
    }

    fn str_at(&self, path: &str) -> Option<&str> {
        self.store.value(path).and_then(Value::as_str)
    }

    /// The aux's cue sends Console shows: available (within `CueBusCount`) and on an active cue.
    fn aux_sends(&self, a: &AuxStrip) -> Vec<SendPaths> {
        let device = a.base.split('/').nth(2).and_then(|d| d.parse().ok()).unwrap_or(self.store.topology().device);
        let active: Vec<String> = self
            .store
            .topology_for_device(device).unwrap_or(self.store.topology())
            .cues
            .iter()
            .filter(|c| c.is_active)
            .map(|c| c.bus())
            .collect();
        a.sends
            .iter()
            .filter(|s| s.is_cue() && s.is_available && active.contains(&s.id))
            .cloned()
            .collect()
    }

    fn io_type(&self, s: &InputStrip) -> String {
        self.str_at(&s.io_type_path()).unwrap_or("Mic").to_owned()
    }

    /// 48V and pad are offered only in Mic mode, and only when the engine enables them.
    fn preamp_enabled(&self, s: &InputStrip, control: &str) -> bool {
        let Some(p) = &s.preamp else { return false };
        match control {
            "48v" => self.io_type(s) == "Mic" && p.phantom_enabled,
            "pad" => self.io_type(s) == "Mic" && p.pad_enabled,
            _ => true,
        }
    }

    fn preamp_path(s: &InputStrip, control: &str) -> Option<String> {
        let p = s.preamp.as_ref()?;
        Some(match control {
            "preamp_gain" => p.gain(),
            "48v" => p.phantom(),
            "pad" => p.pad(),
            "low_cut" => p.low_cut(),
            "phase" => p.phase(),
            _ => return None,
        })
    }

    fn frame(&self, meters: &[MeterPaths]) -> MeterFrame {
        if !self.live_meters || meters.is_empty() || self.panel_offline() {
            return MeterFrame::default();
        }
        if self.panel == PanelMode::Live {
            // The observer owns its peak and clip holds.
            use rack::scales::meter_fraction;
            let l = self.panel_meter(&meters[0]);
            let rr = meters.get(1).map(|p| self.panel_meter(p)).unwrap_or(l);
            return MeterFrame {
                left: meter_fraction(l.level_db as f64),
                right: meter_fraction(rr.level_db as f64),
                peak_left: meter_fraction(l.peak_db as f64),
                peak_right: meter_fraction(rr.peak_db as f64),
                clip_left: l.clip,
                clip_right: rr.clip,
            };
        }
        let keys: Vec<&str> = meters.iter().map(|m| m.base.as_str()).collect();
        let r = self.store.meters().readings(&keys);
        let l = r.first().copied().unwrap_or(MeterReading::SILENT);
        let rr = r.get(1).copied().unwrap_or(l);
        // Drawn with the engine's release and peak hold and Console's easing, against the frame
        // clock: the daemon publishes raw levels at its own rate.
        let now = self.frame_time.get().unwrap_or_else(|| self.meter_epoch.elapsed().as_secs_f64());
        let hold = self.str_at("/PeakHold").and_then(Hold::from_label).unwrap_or(Hold::DEFAULT_PEAK);
        let mut cache = self.ballistics.borrow_mut();
        let (tree, bank) = &mut *cache;
        if *tree != self.store.tree_revision() {
            bank.clear();
            *tree = self.store.tree_revision();
        }
        let left = bank.update(&meters[0].base, now, l.level_db as f64, l.peak_db as f64, hold);
        let right = match meters.get(1) {
            Some(m) => bank.update(&m.base, now, rr.level_db as f64, rr.peak_db as f64, hold),
            None => left,
        };
        MeterFrame {
            left: left.level,
            right: right.level,
            peak_left: left.peak,
            peak_right: right.peak,
            clip_left: l.clip,
            clip_right: rr.clip,
        }
    }

    /// The meter of the send at `base` (`…/sends/N`): its `meters/0` and, on a stereo strip, `meters/1`.
    pub(crate) fn send_frame(&self, base: &str) -> MeterFrame {
        let legs: Vec<MeterPaths> = (0..2).map(|k| MeterPaths::new(format!("{base}/meters/{k}"))).collect();
        self.frame(&legs)
    }

    fn slot_state(&self, slot: &InsertPaths) -> InsertState {
        match self.str_at(&slot.effect_name()) {
            Some(name) if !name.is_empty() => InsertState::Loaded {
                name: name.to_owned(),
                power: self.slot_power(slot),
            },
            _ => InsertState::Empty,
        }
    }

    /// A loaded slot draws bypassed only when its `Power` is false and no load is in flight
    /// ([`Store::insert_loading`](ua_engine::Store::insert_loading)).
    pub(crate) fn slot_power(&self, slot: &InsertPaths) -> bool {
        self.bool_at(&slot.power()) != Some(false) || self.slot_loading(slot)
    }

    pub(crate) fn slot_loading(&self, slot: &InsertPaths) -> bool {
        self.store.insert_loading(slot)
    }

    /// Commits the negation of a bool property (`default` when it has no value).
    fn toggle(&mut self, path: &str, default: bool) {
        let v = !self.bool_at(path).unwrap_or(default);
        self.store.commit(path, v);
    }
}

/// Console's fader readout ([`tapers::format_db`]): `-∞` at the bottom, the sign of the
/// unrounded value otherwise ("-0.0" just below unity, "+0.0" just above, "0.0" at it).
pub fn fader_readout(db: f64) -> String {
    tapers::format_db(db)
}

fn strip_id(base: &str) -> Arc<str> {
    Arc::from(base)
}

impl MixerModel for EngineMixer {
    fn correction_image(&self,device:usize,slot:&str)->Option<&str> {
        self.correction_svg(device,slot)
    }
    fn pump(&mut self) -> bool {
        EngineMixer::pump(self)
    }

    fn as_any(&self) -> Option<&dyn std::any::Any> {
        Some(self)
    }

    fn as_any_mut(&mut self) -> Option<&mut dyn std::any::Any> {
        Some(self)
    }

    fn session_name(&self) -> String {
        if self.panel == PanelMode::EngineChanged {
            return "Engine changed · Read-only · Settings → WRITES".into();
        }
        if self.store.tree().panel_restricted(0) {
            if self.panel_offline() {
                return "Read-only panel · Offline".into();
            }
            let mode = self.local_panel_status().unwrap_or("Read-only panel");
            if let Some(path) = self.panel_headphone_level(1) {
                let label = self.panel_number(path).map_or_else(|| "—".into(), tapers::format_headphone_db);
                return format!("{mode} · HP {label} · Mix unavailable");
            }
            return format!("{mode} · Mix unavailable");
        }
        // Console's name for the `/Session` value (`- New Session -` when never saved).
        let name = match self.str_at("/Session") {
            Some(v) => ua_engine::session::display_name(v),
            None => "Session".to_owned(),
        };
        let dirty = self.bool_at("/Dirty").unwrap_or(false);
        format!("{name}{}", if dirty { "*" } else { "" })
    }

    fn session(&self) -> rack::SessionInfo {
        self.session_info()
    }

    fn snapshots(&self) -> rack::surfaces::SnapshotInfo {
        self.snapshot_info()
    }

    fn inputs(&self) -> Vec<StripInfo> {
        self.store
            .topology()
            .inputs
            .iter()
            .map(|s| StripInfo {
                id: strip_id(&s.base),
                title: s.default_name.as_deref().unwrap_or(&s.name).to_uppercase(),
                kind: StripKind::Input,
                stereo: s.is_stereo(),
                preamp_layout: s.preamp.as_ref().map(|_| PREAMP_LAYOUT.to_owned()),
                shows_sr_convert: s.kind == InputKind::Spdif,
                console_model: self.input_console_model(s),
            })
            .collect()
    }

    fn inputs_for_view(&self, show_offline: bool) -> Vec<StripInfo> {
        self.inputs().into_iter().filter(|s| {
            let device = s.id.split('/').nth(2).and_then(|d| d.parse::<usize>().ok());
            show_offline || device.and_then(|d| self.bool_at(&format!("/devices/{d}/DeviceOnline"))).unwrap_or(true)
        }).collect()
    }

    fn auxes(&self) -> Vec<StripInfo> {
        self.store
            .topology()
            .auxes
            .iter()
            .filter(|a| a.is_active)
            .map(|a| StripInfo {
                id: strip_id(&a.base),
                title: a.name.to_uppercase(),
                kind: StripKind::Aux,
                stereo: true,
                preamp_layout: None,
                shows_sr_convert: false,
                console_model: self.aux_console_model(a),
            })
            .collect()
    }

    fn channel_presets(&self) -> Vec<rack::PresetNode> {
        // Every strip carries the same `Preset` tree (Channel Strip presets); take the first
        // shown input's, else the first aux's.
        let t = self.store.topology();
        let path = t.inputs.first().map(|s| format!("{}/Preset", s.base)).or_else(|| t.auxes.first().map(|a| format!("{}/Preset", a.base)));
        path.map(|p| self.preset_tree_at(&p)).unwrap_or_default()
    }

    fn plugin_presets(&self, s: &StripInfo, slot: u8) -> Vec<rack::PresetNode> {
        self.surface_plugin_presets(s, slot)
    }

    fn preset_name(&self, s: &StripInfo, scope: rack::presets::PresetScope) -> Option<String> {
        self.surface_preset_name(s, scope)
    }

    fn can_paste_plugin_settings(&self, s: &StripInfo, slot: u8) -> bool {
        self.surface_can_paste_plugin_settings(s, slot)
    }

    fn plugin_footer(&self, effect_name: &str) -> Option<rack::model::PluginFooter> {
        self.surface_plugin_footer(effect_name)
    }

    fn talkback(&self) -> Option<StripInfo> {
        let s = self.store.topology().talkback.strip.as_ref()?;
        Some(StripInfo {
            id: strip_id(&s.base),
            title: "TALKBACK".into(),
            kind: StripKind::Talkback,
            stereo: false,
            preamp_layout: None,
            shows_sr_convert: false,
            console_model: None,
        })
    }

    fn main(&self, strip: &StripInfo) -> MainState {
        if let Some(s) = self.input(&strip.id) {
            let fader = self.f64_at(&s.fader()).unwrap_or(0.0);
            let db = self
                .f64_at(&s.fader_db())
                .unwrap_or_else(|| tapers::fader::db_from_tapered(fader));
            return MainState {
                name: self
                    .str_at(&s.display_name_path())
                    .unwrap_or(&s.name)
                    .to_owned(),
                fader,
                pan_l: tapers::pan::knob_from_pan(self.f64_at(&s.pan()).unwrap_or(0.0)),
                pan_r: tapers::pan::knob_from_pan(self.f64_at(&s.pan2()).unwrap_or(0.0)),
                solo: self.bool_at(&s.solo()).unwrap_or(false),
                mute: self.bool_at(&s.mute()).unwrap_or(false),
                pre: false,
                mono: false,
                readout: fader_readout(db),
            };
        }
        if let Some(a) = self.aux(&strip.id) {
            let fader = self.f64_at(&a.fader()).unwrap_or(0.0);
            let db = self
                .f64_at(&a.fader_db())
                .unwrap_or_else(|| tapers::fader::db_from_tapered(fader));
            return MainState {
                name: self.str_at(&a.name_path()).unwrap_or(&a.name).to_owned(),
                fader,
                mute: self.bool_at(&a.mute()).unwrap_or(false),
                pre: !self.bool_at(&a.send_post_fader()).unwrap_or(true),
                mono: self.bool_at(&a.mono()).unwrap_or(false),
                readout: fader_readout(db),
                ..MainState::default()
            };
        }
        MainState {
            name: strip.title.clone(),
            ..MainState::default()
        }
    }

    fn preamp(&self, strip: &StripInfo) -> Option<PreampState> {
        if self.panel_offline() {
            return None;
        }
        let s = self.input(&strip.id)?;
        let p = s.preamp.as_ref()?;
        if self.store.tree().panel_restricted(0) {
            return self.panel_preamp(s);
        }
        let io = self.io_type(s);
        let gain_text = match self.str_at(&p.custom_display_text()).and_then(custom_gain_text) {
            Some(custom) => custom.to_owned(),
            _ => format!(
                "{} dB",
                self.f64_at(&p.gain_db()).unwrap_or(10.0).round() as i64
            ),
        };
        // The front Hi-Z jack (`preamps/0/HiZ`, sensed by the unit) overrides MIC / LINE: Console
        // shows HI-Z on the source button (`Input-HiZ-Big`) and a ticked, disabled Hi-Z in its
        // menu.
        let hi_z = p.has_hi_z && self.bool_at(&p.hi_z()) == Some(true);
        let source = match surfaces::source_label(&io).as_str() {
            _ if hi_z => "HI-Z",
            "LINE" => "LINE",
            "HI-Z" => "HI-Z",
            _ => "MIC",
        };
        let input_led = match &s.preamp_meter {
            Some(key) if self.live_meters => preamp_led(self.store.meters().reading(key).level_db),
            _ => 0.0,
        };
        Some(PreampState {
            gain: self.f64_at(&p.gain()).unwrap_or(0.0),
            gain_text,
            source: source.to_owned(),
            phantom: self.bool_at(&p.phantom()).unwrap_or(false),
            pad: self.bool_at(&p.pad()).unwrap_or(false),
            low_cut: self.bool_at(&p.low_cut()).unwrap_or(false),
            phase: self.bool_at(&p.phase()).unwrap_or(false),
            phantom_enabled: self.preamp_enabled(s, "48v"),
            pad_enabled: self.preamp_enabled(s, "pad"),
            input_led,
        })
    }

    fn inserts(&self, strip: &StripInfo) -> Vec<InsertState> {
        // UAD-2 (4710) and native (helper, 4720) merged; see `EngineMixer::slots` for labels and
        // the native flag.
        self.slots(strip).into_iter().map(|s| s.state).collect()
    }

    fn insert_labels(&self, strip: &StripInfo) -> Vec<Option<InsertLabel>> {
        self.slots(strip)
            .into_iter()
            .map(SlotInfo::insert_label)
            .collect()
    }

    fn unison_label(&self, strip: &StripInfo) -> Option<InsertLabel> {
        self.unison_slot(strip).insert_label()
    }

    fn unison(&self, strip: &StripInfo) -> InsertState {
        match self.input(&strip.id).and_then(|s| s.preamp.as_ref()) {
            Some(p) => self.slot_state(&p.unison),
            None => InsertState::Empty,
        }
    }

    fn sends(&self, strip: &StripInfo) -> Vec<SendState> {
        let Some(a) = self.aux(&strip.id) else {
            return Vec::new();
        };
        self.aux_sends(a)
            .iter()
            .map(|s| SendState {
                name: s.name.to_uppercase(),
                level: self.f64_at(&s.gain()).unwrap_or(0.0),
                muted: self.bool_at(&s.bypass()).unwrap_or(false),
                pan: 0.5,
                meter: self.send_frame(&s.base),
            })
            .collect()
    }

    /// Console reserves a row for every cue send the engine lists on an aux (p2: CUE 1–4), shown or not.
    fn send_rows(&self, strip: &StripInfo) -> usize {
        match self.aux(&strip.id) {
            Some(a) => a.sends.iter().filter(|s| s.is_cue()).count(),
            None => self.input_sends(strip).len(),
        }
    }

    fn records_pre_effects(&self, strip: &StripInfo) -> bool {
        self.input(&strip.id)
            .and_then(|s| self.bool_at(&s.record_pre_effects()))
            .unwrap_or(false)
    }

    fn meters(&self, strip: &StripInfo) -> MeterFrame {
        match self.input(&strip.id) {
            Some(s) => self.frame(&s.meters),
            None => self
                .aux(&strip.id)
                .map(|a| self.frame(&a.meters))
                .unwrap_or_default(),
        }
    }

    fn monitor(&self) -> MonitorState {
        if self.panel_offline() {
            return MonitorState { level: 0.0, readout: "OFFLINE".into(), mono: false, mute: false };
        }
        let Some(m) = &self.store.topology().monitor else {
            return MonitorState {
                level: 0.0,
                readout: String::new(),
                mono: false,
                mute: false,
            };
        };
        let db = self
            .f64_at(&m.level_db())
            .unwrap_or(tapers::monitor::MIN_DB);
        MonitorState {
            level: self.f64_at(&m.level()).unwrap_or(0.0),
            // Console prints -INF below −95.9 (CRMonitorLevel floor −96).
            readout: tapers::format_monitor_db(db),
            mono: self.bool_at(&m.mono()).unwrap_or(false),
            mute: self.bool_at(&m.mute()).unwrap_or(false),
        }
    }

    fn monitor_meters(&self) -> MeterFrame {
        match &self.store.topology().monitor {
            Some(m) => self.frame(&m.meters.clone()),
            None => MeterFrame::default(),
        }
    }

    fn send_meter(&self, node: &str) -> MeterFrame {
        self.send_frame(node)
    }

    fn input_sends(&self, strip: &StripInfo) -> Vec<SendState> {
        self.surface_input_sends(strip)
    }

    fn send_pre(&self, strip: &StripInfo, k: usize) -> Option<bool> {
        self.surface_send_pre(strip, k)
    }

    fn isolated(&self, strip: &StripInfo) -> bool {
        self.input(&strip.id)
            .and_then(|s| self.bool_at(&s.isolate()))
            .unwrap_or(false)
    }

    fn input_sources(&self, strip: &StripInfo) -> Vec<String> {
        self.surface_input_sources(strip)
    }

    fn plugin_is_unison(&self, name: &str) -> Option<bool> {
        self.surface_plugin_is_unison(name)
    }
    fn plugin_catalog(&self) -> Vec<PluginEntry> {
        self.surface_catalog()
    }

    fn plugin_hosting_banner(&self) -> Vec<String> {
        let reason = (self.bool_at("/NativePluginHosting") == Some(false))
            .then(|| self.str_at("/NativePluginHostingReason"))
            .flatten();
        [reason, self.str_at("/NativePluginHostingStatus"), self.str_at("/NativePluginMapsStatus")]
            .into_iter()
            .flatten()
            .filter(|s| !s.is_empty())
            .map(str::to_owned)
            .collect()
    }

    fn plugin_notice(&self) -> Option<&str> {
        self.native_load_notice.as_ref().map(|(s, _)| s.as_str())
            .or_else(|| self.store.last_error())
            .or_else(|| (!self.pending_inserts.is_empty()).then_some("Waiting for insert confirmation…"))
    }

    fn insert_binding(&self, mut id: ControlId) -> ControlId {
        if let Control::Insert(k) = id.control
            && let Some(slot) = self.insert_slot(&id)
            && self.guarded_insert(&slot)
        {
            // An unavailable target stays bound to a refusal, even if a grant appears later.
            let key = self.insert_grant(&slot).map(|g| g.key).unwrap_or_default();
            id.control = Control::BoundInsert(k, key.into());
        }
        id
    }

    fn insert_refusal(&self, slot: &ControlId, name: &str) -> Option<String> {
        if let Control::BoundInsert(k, _) = slot.control
            && self.insert_binding(ControlId { strip: slot.strip.clone(), control: Control::Insert(k) }) != *slot
        {
            return Some("Insert changed. Select the slot again.".into());
        }
        self.native_assignment_refusal(&self.insert_slot(slot)?, name)
    }

    fn plugin_scenes(&self) -> Vec<String> {
        self.surface_scenes()
    }

    fn status(&self) -> StatusInfo {
        let mut s = self.surface_status();
        // The engine is authoritative; the helper fills the rate when the engine has none.
        if s.sample_rate.is_none() {
            s.sample_rate = self
                .helper_info()
                .and_then(|i| i.sample_rate)
                .map(|r| r as u32);
        }
        s
    }

    fn os_defaults(&self) -> rack::model::OsDefaults {
        // The graph is global, and identifies only the single card behind
        // device zero. Never attribute a saved or ambiguous route to a unit.
        let store = &self.store;
        if store.status() != &ua_engine::Status::Live
            || !store.connection().is_some_and(|c| c.status() == ua_engine::ConnectionState::Ready)
            || !matches!(store.topologies(), [unit] if unit.device == 0 && unit.device_online)
            || !matches!(store.value("/devices/0/DeviceOnline"), Some(Value::Bool(true)))
            || (self.panel_locked() && !self.panel_live())
            || (self.uses_panel() && self.surface_device() != Some(0))
        {
            return Default::default();
        }
        let available = "/openapollo/pipewire/Available";
        if store.tree().has_property(available) && !matches!(store.value(available), Some(Value::Bool(true))) {
            return Default::default();
        }
        // Only the engine verifies the graph. Never display raw node names.
        let confirmed = |path| self.str_at(path).and_then(|s| s.strip_prefix("apollo_"))
            .is_some_and(|bus| !bus.trim().is_empty() && !bus.contains(char::is_control));
        rack::model::OsDefaults {
            input: confirmed("/openapollo/pipewire/DefaultSource"),
            output: confirmed("/openapollo/pipewire/DefaultSink"),
        }
    }

    fn engine_settings(&self) -> EngineSettings {
        let mut s = self.surface_settings();
        if let Some(info) = self.helper_info() {
            if s.sample_rate.is_none() {
                s.sample_rate = info.sample_rate.map(|r| r as u32);
            }
            if s.sample_rates.is_empty() {
                s.sample_rates = info.sample_rates.iter().map(|r| *r as u32).collect();
            }
        }
        s
    }

    fn monitor_options(&self) -> MonitorOptions {
        if self.panel_offline() { return MonitorOptions::default(); }
        if self.store.tree().panel_restricted(0) { return self.panel_monitor_options(); }
        self.surface_monitor_options()
    }

    fn input_monitor_mix(&self, strip: &StripInfo) -> Option<rack::model::InputMonitorMix> {
        self.local_panel.as_ref()?;
        let input = self.input(&strip.id)?;
        if input.device != 0 || !self.panel_reports(&format!("{}/DirectMonitor", input.base)) {
            return None;
        }
        self.surface_input_mix(input.index)
    }

    fn headphone_level(&self) -> Option<rack::model::HeadphoneLevel> {
        let peer = self.local_panel.as_ref()?;
        let kind = PanelControl::Headphones(1);
        let db = self.panel_number(self.panel_headphone_level(1)?)?;
        let binding = self.bound_encoder(kind);
        if binding.is_none() && !peer.output_profile(&self.store) {
            return None;
        }
        Some(rack::model::HeadphoneLevel {
            level: kind.ring_position(db),
            readout: tapers::format_headphone_db(db),
            binding,
        })
    }

    fn knob_binding(&self, id: ControlId) -> Option<rack::model::KnobBinding> {
        if self.local_panel.is_some() {
            let kind = match &id.control {
                Control::MonitorLevel => PanelControl::Level,
                Control::Preamp(name) if &**name == "preamp_gain" => PanelControl::Gain(self.input(&id.strip)?.index),
                _ => return None,
            };
            return self.bound_encoder(kind);
        }
        (!self.panel_locked()).then_some(rack::model::KnobBinding::Continuous(id))
    }

    fn switch_binding(&self, id: ControlId) -> rack::model::SwitchBinding {
        if id.control == Control::RecMon && let Some(s) = self.input(&id.strip)
            && self.has_hosted_tap(s)
        {
            return self.record_tap_key(s, s.index)
                .map(|(_, key)| ControlId { control: Control::BoundRecMon(key.into()), ..id }.into())
                .unwrap_or_default();
        }
        if self.local_panel.is_some() {
            let kind = match &id.control {
                Control::MonitorMute => PanelControl::Mute,
                Control::MonitorDim => PanelControl::Dim,
                Control::MonitorMono => PanelControl::Mono,
                Control::Menu(rack::menu::MenuCmd::Link) => {
                    let Some(input) = self.input(&id.strip) else { return Default::default() };
                    PanelControl::Link(input.index & !1)
                }
                Control::InputSource(_) => {
                    let Some(input) = self.input(&id.strip) else { return Default::default() };
                    let binding = self.surface_switch(PanelControl::MicLine(input.index));
                    // The picker keeps the current source ticked. Bind
                    // only the choice matching this offer's absolute target.
                    return if binding.id.as_ref().is_some_and(|hit| hit.control == id.control) {
                        binding
                    } else { Default::default() };
                }
                Control::Preamp(name) => {
                    let Some(input) = self.input(&id.strip) else { return Default::default() };
                    match name.as_ref() {
                        "low_cut" => PanelControl::LowCut(input.index),
                        "phase" => PanelControl::Phase(input.index),
                        "pad" => PanelControl::MicPad(input.index),
                        "input_source" => {
                            // Opening the picker takes a real strip ID. Each
                            // menu choice above carries its own measured grant.
                            if input.io_type_selectable && self.store.tree().panel_reports(&input.io_type_path()) {
                                return id.into();
                            }
                            return Default::default();
                        }
                        _ => return Default::default(),
                    }
                }
                _ => return Default::default(),
            };
            return self.surface_switch(kind);
        }
        if self.panel_locked() { Default::default() } else { id.into() }
    }

    fn cue_outputs(&self) -> Vec<CueOutput> {
        self.surface_cues()
    }

    fn headphone_outputs(&self) -> Vec<HeadphoneOutput> {
        self.surface_headphones()
    }

    fn set_text(&mut self, id: &ControlId, text: &str) {
        if self.panel_locked() {
            return;
        }
        if let Control::SettingEdit(k) = &id.control {
            return self.apply_setting(k, &rack::settings::SettingOp::Text(text.to_string()));
        }
        if self.session_set_text(id, text) {
            return;
        }
        if self.preset_set_text(id, text) {
            return;
        }
        self.surface_set_text(id, text);
    }

    fn properties(&self) -> Option<&dyn rack::settings::PropertySource> {
        Some(self)
    }

    fn last_refusal(&self) -> Option<(String, std::time::Instant)> {
        self.store.refusals().last().map(|r| (r.message.clone(), r.at))
            .into_iter().chain(self.native_load_notice.clone()).max_by_key(|(_, at)| *at)
    }

    /// The writes the engine refused (`Store::refusals`), newest first.
    fn notifications(&self) -> Vec<String> {
        let mut n: Vec<String> = self.store.refusals().map(|r| format!("{}: {}", r.path, r.message)).collect();
        n.reverse();
        n
    }

    fn apply_setting_writes(&mut self, writes: Vec<rack::settings::Write>) {
        if !self.panel_locked() {
            self.write_settings(writes);
        }
    }

    fn strip_menu_state(&self, s: &StripInfo) -> rack::menu::StripMenuState {
        self.surface_strip_menu_state(s)
    }

    fn menu_state(&self) -> rack::menu::MenuModelState {
        self.surface_menu_state()
    }

    fn devices(&self) -> Vec<rack::model::DeviceInfo> {
        self.store.topologies().iter()
            .map(|t| rack::model::DeviceInfo {
                index: t.device,
                name: t.device_name.clone().unwrap_or_default(),
                online: t.device_online && self.panel != PanelMode::Offline,
            })
            .collect()
    }

    /// View > Show/Hide Channels: every real input of the shown device, hidden ones included
    /// (`ChannelHidden`), in mixer order; not the talkback mic.
    fn channel_list(&self) -> Vec<rack::model::ChannelEntry> {
        use ua_engine::topology::InputKind;
        self.store
            .topology()
            .all_inputs
            .iter()
            .filter(|s| s.is_active && s.enabled_by_user && s.kind != InputKind::None && s.kind != InputKind::Talkback)
            .map(|s| rack::model::ChannelEntry { id: s.base.clone(), name: s.name.clone(), hidden: s.is_hidden })
            .collect()
    }

    fn set_background(&mut self, background: bool) {
        if !self.panel_only {
            self.store.set_sleep(background);
            if self.meters_asleep && !background && !self.panel_locked()
                && let Some(device) = self.panel_device
            {
                self.store.refresh_device_meters(device);
            }
            self.meters_asleep = background;
        }
    }

    /// Console posts `SaveLastUsedSession` when it quits; through the session command path, so
    /// a read-only run sends nothing.
    fn quit(&mut self) {
        self.end_surface_turn();
        if !self.panel_locked() {
            self.session_command(&ua_engine::SessionCommand::SaveLastUsed);
        }
    }

    fn apply(&mut self, action: &Action) {
        if self.local_panel.is_some() {
            self.apply_local(action);
            return;
        }
        if action.id().strip.starts_with("surface/") {
            self.apply_surface_control(action);
            return;
        }
        if self.panel_only {
            if let Action::Tap(ControlId { control: Control::Desktop(name), strip }) = action {
                if name.starts_with("input-fx ") {
                    self.pump();
                    if !self.panel_live() { return; }
                }
                if let Some(session) = &self.desktop && **strip == session.id() {
                    session.request(name);
                }
            } else if self.update_turn(action) {
                // Fold in the latest position before a receipt can release
                // the next write. pump() also checks the session and grant.
                self.pump();
            } else {
                // A different gesture ending during readback is a local preview.
                // Do not let a receipt arriving in pump() turn it into a write.
                if matches!(action, Action::GestureEnd(_)) && self.panel_change_pending() {
                    self.cancel_panel_preview();
                    return;
                }
                // Invalidate stale tokens and desktop phases before accepting
                // a tap or committing the final value of a drag.
                if matches!(action, Action::Tap(_) | Action::GestureEnd(_)) {
                    self.pump();
                }
                self.apply_monitor(action);
            }
            return;
        }
        // A queued observer gesture must never turn into an engine edit.
        // In particular MonitorLevel normally addresses the primary monitor
        // regardless of the strip in the id.
        let id = action.id();
        if id.strip.starts_with("panel-") || id.strip.starts_with("desktop-")
            || matches!(id.control, Control::Desktop(_) | Control::DirectMonitor(_))
        {
            return;
        }
        // A read-only probe has no mix to edit. Avoid a local echo of
        // changes that would leave the panel showing a fictitious state.
        if self.panel_locked() {
            if self.panel == PanelMode::EngineChanged
                && self.store.status() == &ua_engine::Status::Live
                && !self.store.tree().panel_restricted(0)
                && matches!(action, Action::Toggle(id) if id.control == Control::WritesEnabled)
            {
                self.store.set_engine_writes(true);
                self.panel = PanelMode::Normal;
                self.refresh_panel_surface();
            }
            return;
        }
        // A double-click reset: the same control → path mapping as a drag, written as Console's
        // `set <prop>/value "default"` (MAP.md: CMxNtwk_Server::setObjectValue).
        if let Action::Reset(id, v) = action {
            self.store.set_default_writes(true);
            self.apply(&Action::Set(id.clone(), *v));
            self.store.set_default_writes(false);
            return;
        }
        if let Action::Set(ControlId { control: Control::SettingSet(k), .. }, v) = action {
            return self.apply_setting(k, &rack::settings::SettingOp::Value(*v));
        }
        if let Action::Tap(id) | Action::Toggle(id) = action {
            match &id.control {
                Control::SettingChoose(k, i) => return self.apply_setting(k, &rack::settings::SettingOp::Choose(*i as usize)),
                Control::SettingPress(k) => return self.apply_setting(k, &rack::settings::SettingOp::Press),
                _ => {}
            }
        }
        if self.apply_session(action) || self.apply_snapshot(action) {
            return;
        }
        if self.apply_presets(action) {
            return;
        }
        if self.apply_surface(action) {
            return;
        }
        match action {
            Action::GestureBegin(_) => self.store.begin_gesture(),
            Action::GestureEnd(_) => self.store.end_gesture(),
            Action::Reset(..) => {} // mapped to a default-writing Set above
            Action::Tap(id) => self.taps.push(id.clone()),
            Action::Set(id, v) => {
                let v = *v;
                if id.control == Control::MonitorLevel {
                    if let Some(m) = self.store.topology().monitor.as_ref().map(|m| m.level()) {
                        self.store.set(&m, v);
                    }
                    return;
                }
                let path = if let Some(s) = self.input(&id.strip) {
                    match &id.control {
                        Control::Fader => Some((s.fader(), v)),
                        Control::PanL => Some((s.pan(), tapers::pan::pan_from_knob(v))),
                        Control::PanR => Some((s.pan2(), tapers::pan::pan_from_knob(v))),
                        Control::Preamp(c) if &**c == "preamp_gain" => {
                            EngineMixer::preamp_path(s, c).map(|p| (p, v))
                        }
                        _ => None,
                    }
                } else if let Some(a) = self.aux(&id.strip) {
                    match &id.control {
                        Control::Fader => Some((a.fader(), v)),
                        Control::SendLevel(k) => {
                            self.aux_sends(a).get(*k as usize).map(|s| (s.gain(), v))
                        }
                        _ => None,
                    }
                } else {
                    None
                };
                if let Some((p, v)) = path {
                    self.store.set(&p, v);
                }
            }
            Action::Toggle(id) => {
                let monitor = self.store.topology().monitor.clone();
                let target: Option<(String, bool)> = match &id.control {
                    Control::MonitorMono => monitor.map(|m| (m.mono(), false)),
                    Control::MonitorMute => monitor.map(|m| (m.mute(), false)),
                    c => {
                        if let Some(s) = self.input(&id.strip) {
                            match c {
                                Control::Solo => Some((s.solo(), false)),
                                Control::Mute => Some((s.mute(), false)),
                                Control::RecMon => Some((s.record_pre_effects(), false)),
                                Control::Preamp(name) if self.preamp_enabled(s, name) => {
                                    EngineMixer::preamp_path(s, name)
                                        .filter(|_| &**name != "preamp_gain")
                                        .map(|p| (p, false))
                                }
                                _ => None,
                            }
                        } else if let Some(a) = self.aux(&id.strip) {
                            match c {
                                Control::Mute => Some((a.mute(), false)),
                                Control::Mono => Some((a.mono(), false)),
                                Control::PrePost => Some((a.send_post_fader(), true)),
                                Control::SendMute(k) => self
                                    .aux_sends(a)
                                    .get(*k as usize)
                                    .map(|s| (s.bypass(), false)),
                                _ => None,
                            }
                        } else {
                            None
                        }
                    }
                };
                if let Some((p, default)) = target {
                    self.toggle(&p, default);
                }
            }
        }
    }
}

/// A gain display override contains a digit. Map placeholders such as "---" fall back to gain.
fn custom_gain_text(text: &str) -> Option<&str> {
    text.chars().any(|c| c.is_ascii_digit()).then_some(text)
}

/// The four frames of the preamp signal indicator.
fn preamp_led(db: f32) -> f64 {
    if db > -1.0 { 1.0 }
    else if db > -12.0 { 0.67 }
    else if db > -40.0 { 0.34 }
    else { 0.0 }
}

/// The engine runs on this computer (`127.0.0.1`, `localhost`, `::1`).
fn is_loopback(host: &str) -> bool {
    let h = host.trim_matches(|c| c == '[' || c == ']');
    h.eq_ignore_ascii_case("localhost") || h.parse::<std::net::IpAddr>().is_ok_and(|ip| ip.is_loopback())
}

/// Where UA Mixer Engine (and the open-apollo daemon) keep sessions: `~/Documents/Universal
/// Audio/Sessions` of the user. A sandboxed host's `HOME` (`…/Library/Containers/<id>/Data`) is
/// mapped back to the user's home.
pub fn default_sessions_dir() -> Option<String> {
    let home = std::env::var("HOME").ok().filter(|h| !h.is_empty())?;
    let home = match home.find("/Library/Containers/") {
        Some(i) => home[..i].to_owned(),
        None => home,
    };
    Some(format!("{}/Documents/Universal Audio/Sessions", home.trim_end_matches('/')))
}

impl EngineMixer {
    /// The engine's Sessions folder as a local path (Show In Finder); `None` when the engine's
    /// files aren't on this computer. Connecting to a loopback engine sets the default.
    pub fn set_local_sessions_dir(&mut self, dir: Option<String>) {
        self.local_sessions_dir = dir;
    }
}
