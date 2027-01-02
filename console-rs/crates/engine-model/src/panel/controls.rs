//! Translate ordinary physical-panel hits back into the existing rack actions.
//! The displayed hit names a particular mixer, connection, tree, device and
//! reading. Only the freshly resolved rack target reaches MixerModel::apply.

use super::{EngineMixer, InputStrip, PanelControl, Source, tapers};
use rack::{Action, Control, ControlId, MixerModel, menu::MenuCmd};
use std::collections::VecDeque;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant};
use ua_engine::{ConnectionState, Store, Value, tapers::monitor};

use PanelControl::*;

const NOTICE_TIME: Duration = Duration::from_secs(2);

#[derive(Default)]
pub(crate) struct SurfaceEdits {
    selection: u64,
    turn: Option<Turn>,
    // A normal release closes the undo group immediately. Retain only the
    // last linked turn so echoes cannot invalidate a quick re-grab.
    released: Option<Turn>,
    feedback: Feedback,
}

// Paint only. A refusal may arrive after release or during a different
// gesture. Keep no hit IDs or values, at most one entry per recent path.
#[derive(Default)]
struct Feedback {
    owner: (u64, u64),
    submitted: VecDeque<(Instant, String)>,
    notice: Option<(Instant, &'static str)>,
}

impl Feedback {
    fn record(&mut self, turn: &Turn) {
        self.owner = (turn.tree, turn.generation);
        self.submitted.retain(|(_, path)| *path != turn.path);
        // Match the store's bounded refusal history.
        if self.submitted.len() == 16 { self.submitted.pop_front(); }
        self.submitted.push_back((Instant::now(), turn.path.clone()));
    }
}

struct Turn {
    kind: PanelControl,
    // Preserve the initial hit for wheel and key repeat across our local
    // echoes. An unrelated change to the same property ends the turn.
    initial: ControlId,
    expected: ControlId,
    generation: u64,
    tree: u64,
    started: Instant,
    edited: bool,
    path: String,
    peer: Option<[Echo; 2]>,
}

struct Binding {
    hit: ControlId,
    target: ControlId,
    path: String,
    peer: Option<[Echo; 2]>,
}

impl PanelControl {
    pub fn is_peer_hit(id: &ControlId) -> bool {
        id.strip.strip_prefix("surface/").and_then(|part| part.split_once('/'))
            .is_some_and(|(_, source)| source.starts_with("peer/"))
    }

    /// Keyboard identity is independent of the current authorization.
    pub fn from_surface_id(id: &ControlId) -> Option<Self> {
        let Some(suffix) = id.strip.strip_prefix("surface/") else { return Self::from_id(id) };
        let index = suffix.split_once('/')?.0.parse().ok()?;
        Some(match &id.control {
            Control::MonitorLevel if index != 0 && Self::is_peer_hit(id) => Headphones(index),
            Control::MonitorLevel => Level,
            Control::MonitorMute => Mute,
            Control::MonitorDim => Dim,
            Control::MonitorMono => Mono,
            Control::DirectMonitor(_) if Self::is_peer_hit(id) => InputMonitoring(index),
            Control::Mute => InputMute(index),
            Control::Menu(MenuCmd::Link) => Link(index),
            Control::InputSource(_) => MicLine(index),
            Control::Preamp(name) => match &**name {
                "preamp_gain" => Gain(index),
                "pad" => MicPad(index),
                "link" => Link(index),
                "low_cut" => LowCut(index),
                "phase" => Phase(index),
                _ => return None,
            },
            _ => return None,
        })
    }

    pub fn replaced_surface_turn(previous: &ControlId, next: &ControlId) -> bool {
        if !previous.strip.starts_with("surface/") && !next.strip.starts_with("surface/") {
            return Self::replaced_turn(previous, next);
        }
        previous != next && Self::from_surface_id(previous)
            .is_some_and(|kind| matches!(kind, Level | Headphones(_) | Gain(_)) && Self::from_surface_id(next) == Some(kind))
    }
}

/// The daemon mirrors linked GainTapered and Gain independently. Each
/// stream may lag or skip intermediate positions, but must follow our Sets.
struct Echo {
    path: String,
    initial: u64,
    seen: u64,
    pending: VecDeque<(Instant, f64)>,
}

impl Echo {
    fn new(store: &Store, path: String) -> Self {
        let initial = store.path_revision(&path);
        Self { path, initial, seen: initial, pending: VecDeque::new() }
    }

    fn expect(&mut self, value: f64) {
        // At most a full gain sweep per stream, each value eligible for
        // the duration of the ordinary writer's default echo hold.
        if self.pending.len() > usize::from(super::GAIN_STEPS) { self.pending.pop_front(); }
        self.pending.push_back((Instant::now(), value));
    }

    fn accepts(&mut self, store: &Store) -> bool {
        while self.pending.front().is_some_and(|(at, _)| at.elapsed() >= Duration::from_millis(350)) {
            self.pending.pop_front();
        }
        let revision = store.path_revision(&self.path);
        if revision == self.seen { return true; }
        let Some(Value::Number(value)) = store.value(&self.path) else { return false };
        let Some(i) = self.pending.iter().position(|(_, v)| (v - value).abs() <= 1e-6) else { return false };
        self.pending.drain(..=i);
        self.seen = revision;
        true
    }
}

struct Encoder {
    position: f64,
    db: f64,
    monitor: Option<&'static monitor::Taper>,
}

impl Encoder {
    /// Drag, key repeat and wheel use the exact dB steps of the panel.
    /// Only convert to the engine's tapered coordinate for the actual SET.
    fn target(&self, value: f64) -> Option<f64> {
        if let Some(taper) = self.monitor {
            let code = (value * f64::from(monitor::MAX_HW)).round() as u8;
            if monitor::db_from_hw(code) == self.db { return None; }
            return taper.command_from_hw(code);
        }
        let db = tapers::preamp::db_from_tapered(value);
        (db != self.db).then(|| tapers::preamp::tapered_from_db(db))
    }
}

impl EngineMixer {
    pub fn surface_input_mix(&self, index: usize) -> Option<rack::model::InputMonitorMix> {
        let (monitoring, muted) = self.panel_input_mix(index)?;
        Some(rack::model::InputMonitorMix {
            effective: self.panel_input_monitor(index),
            monitoring,
            muted,
            monitor: self.surface_switch(InputMonitoring(index)),
            mute: self.surface_switch(InputMute(index)),
        })
    }

    /// For an ordinary mixer this is the strip mute, including the linked
    /// leader's mute on the right card. It says nothing about a direct send.
    pub fn surface_input_mute(&self, index: usize) -> Option<bool> {
        if self.panel_surface.source == Source::Observer { return Some(self.panel_input_mix(index)?.1); }
        let strip = self.physical_preamps(self.surface_device()?).find(|p| p.index == index)?.strip;
        self.surface_flag(&strip.mute())
    }

    fn stock_encoder(&self, kind: PanelControl) -> Option<Encoder> {
        let device = self.surface_device()?;
        let topology = self.store.topology_for_device(device)?;
        let (path, db, monitor) = match kind {
            Level => {
                let mon = topology.monitor.as_ref()?;
                let model = self.str_at(&format!("/devices/{device}/DeviceTypeID"))?;
                let taper = monitor::for_model(model)?;
                (mon.level(), mon.level_db(), Some(taper))
            }
            Gain(index) => {
                let p = topology.input(index)?.preamp.as_ref()?;
                (p.gain(), p.gain_db(), None)
            }
            _ => return None,
        };
        let position = self.surface_number(&path)?;
        let db = self.surface_number(&db)?;
        (0.0..=1.0).contains(&position).then_some(Encoder { position, db, monitor })
    }

    /// Use the same coordinates for hit testing, wheel ticks and updates.
    /// No hit should be emitted when the control has no current binding.
    pub fn surface_encoder(&self, kind: PanelControl, db: f64) -> (f64, u16) {
        if let Some(peer) = &self.local_panel {
            return kind.encoder(peer.encoder_db(kind).unwrap_or(db));
        }
        if self.panel_surface.source == Source::Observer { return self.panel_encoder(kind, db); }
        self.stock_encoder(kind).map_or((0.0, 0), |e| kind.encoder(e.db))
    }

    pub fn surface_ring_position(&self, kind: PanelControl, db: f64) -> f64 {
        if self.panel_surface.source != Source::Observer
            && let Some(e) = self.stock_encoder(kind)
        { return e.position; }
        // Display-only outputs can report dB without a writable encoder.
        if let Source::Engine(device) = self.panel_surface.source
            && matches!(kind, Level | Headphones(_))
            && let Some(model) = self.str_at(&format!("/devices/{device}/DeviceTypeID"))
            && let Some(taper) = monitor::for_model(model)
        { return taper.tapered_from_db(db); }
        kind.ring_position(db)
    }

    pub fn surface_switch(&self, kind: PanelControl) -> rack::model::SwitchBinding {
        let id = self.surface_control(kind);
        rack::model::SwitchBinding { available: id.is_some() || self.panel_was_enabled(kind), id }
    }

    pub fn surface_control(&self, kind: PanelControl) -> Option<ControlId> {
        if self.local_panel.is_some() { return self.local_control(kind); }
        if self.panel_surface.source == Source::Observer { return self.panel_control(kind); }
        let binding = self.stock_binding(kind)?;
        if let Some(turn) = &self.surface_edits.turn && turn.expected == binding.hit {
            return Some(turn.initial.clone());
        }
        Some(binding.hit)
    }

    fn stock_binding(&self, kind: PanelControl) -> Option<Binding> {
        let Source::Engine(device) = self.panel_surface.source else { return None };
        let store = &self.store;
        let conn = store.connection()?;
        if !self.surface_live() || !store.writer().writes_enabled || !conn.allows_writes()
            || conn.status() != ConnectionState::Ready || self.panel_only || self.panel_locked()
        { return None; }
        let unit = format!("/devices/{device}");
        let online = format!("{unit}/DeviceOnline");
        let model = format!("{unit}/DeviceTypeID");
        if !self.surface_flag(&online)? || !monitor::known_model(self.str_at(&model)?) { return None; }
        let held_peer = self.surface_edits.turn.as_ref().or(self.surface_edits.released.as_ref())
            .filter(|t| t.kind == kind)
            .and_then(|t| t.peer.as_ref());
        let mut peer = None;
        let mut linked = false;
        let mut revision = 0;
        let mut conflict = false;
        let mut watch = |path: &str| {
            conflict |= store.held_conflict(path);
            // Expected peer changes are checked separately at each pump.
            let echo = held_peer.and_then(|pair| pair.iter().find(|e| e.path == path));
            revision = revision.max(echo.map_or_else(|| store.path_revision(path), |e| e.initial));
        };
        watch(&online);
        watch(&model);
        watch(&format!("{unit}/DeviceHwID"));
        let (index, strip, control, path) = match kind {
            Level | Mute | Dim | Mono => {
                // All four stock actions address the primary monitor, even
                // when the rack id carries a secondary device's path.
                let mon = store.topology().monitor.as_ref().filter(|m| m.device == device)?;
                let role = format!("{}/IOType", mon.base);
                if store.tree().has_property(&role) && self.str_at(&role)? != "Monitor" { return None; }
                watch(&role);
                if matches!(kind, Mute | Mono) {
                    // Both switches share a single hardware register.
                    let sibling = if kind == Mute { mon.mono() } else { mon.mute() };
                    self.surface_flag(&sibling)?;
                    watch(&sibling);
                }
                let (control, path) = match kind {
                    Level => {
                        watch(&mon.level_db());
                        (Control::MonitorLevel, mon.level())
                    }
                    Mute => (Control::MonitorMute, mon.mute()),
                    Dim => (Control::MonitorDim, mon.dim()),
                    _ => (Control::MonitorMono, mon.mono()),
                };
                (mon.index, mon.base.as_str(), control, path)
            }
            InputMute(i) | Link(i) | Gain(i) | LowCut(i) | Phase(i) | MicPad(i) | MicLine(i) => {
                let input = self.physical_preamps(device).find(|p| p.index == i)?;
                let s = input.strip;
                if !s.is_active || !s.enabled_by_user { return None; }
                linked = s.right_index.is_some();
                watch(&s.stereo());
                watch(&s.io_type_path());
                watch(&format!("{}/Active", s.base));
                watch(&format!("{}/EnabledByUser", s.base));
                if kind == InputMute(i) {
                    (i, s.base.as_str(), Control::Mute, s.mute())
                } else if kind == Link(i) {
                    // Both cards name the even leader. Resolve the actual next
                    // physical input, never the next visible row. When folded,
                    // its mixer strip is the leader even if its own Active is
                    // false or its Stereo echo hasn't arrived.
                    if i % 2 != 0 || s.index != i || !s.stereo_linkable { return None; }
                    let right = self.physical_preamps(device).find(|p| p.index == i + 1)?;
                    if !right.strip.is_active || !right.strip.enabled_by_user { return None; }
                    for key in ["Stereo", "IOType", "Active", "EnabledByUser"] {
                        watch(&format!("{}/{key}", right.base));
                    }
                    // The stock mixer copies the leader's preamp to its
                    // partner on link. Never turn this button into a hidden
                    // phantom, source or Unison change. Unlink copies nothing.
                    if !linked {
                        if !matches!(input.source.as_deref(), Some("MIC" | "LINE"))
                            || right.source != input.source
                            || self.surface_flag(&right.strip.stereo())? { return None; }
                        for leg in [&input, &right] {
                            let p = leg.strip.preamp.as_ref()?;
                            if leg.phantom != Some(false) { return None; }
                            let unison = p.unison.effect_name();
                            if store.tree().has_property(&unison) && !self.str_at(&unison)?.is_empty() {
                                return None;
                            }
                            for path in [p.phantom(), p.hi_z(), p.gain_db(), p.gain(), p.pad(),
                                         p.low_cut(), p.phase(), unison] {
                                watch(&path);
                            }
                        }
                    }
                    (i, s.base.as_str(), Control::Menu(MenuCmd::Link), s.stereo())
                } else {
                    // There is no separate right-hand preamp action in rack.
                    // A leader action can affect both legs, so check both.
                    if i != s.index { return None; }
                    let (control, path) = self.stock_preamp(s, kind, false, &mut watch)?;
                    if let Some(right_index) = s.right_index {
                        let right = self.panel_surface.inputs.iter().find(|row| row.index == right_index)?;
                        if self.surface_source(right)? != input.source? { return None; }
                        watch(&right.stereo());
                        let mirroring = held_peer.is_some_and(|pair| pair.iter().any(|e| !e.pending.is_empty()));
                        let (_, path) = self.stock_preamp(right, kind, mirroring, &mut watch)?;
                        watch(&path);
                        if matches!(kind, Gain(_)) {
                            let db = right.preamp.as_ref()?.gain_db();
                            peer = Some([Echo::new(store, path), Echo::new(store, db)]);
                        }
                    }
                    (i, s.base.as_str(), control, path)
                }
            }
            // No stock send, headphone level or phantom.
            _ => return None,
        };
        let meta = store.meta(&path)?;
        if meta.readonly || meta.enabled == Some(false) { return None; }
        match kind {
            Gain(_) | Level => {
                let encoder = self.stock_encoder(kind)?;
                if let Some(taper) = encoder.monitor {
                    // Both a forward SET and an interpolated hardware
                    // readback are legitimate, but never mix their halves.
                    monitor::hw_from_db_exact(encoder.db)?;
                    if taper.db_from_tapered(encoder.position) != encoder.db
                        && (taper.tapered_from_db(encoder.db) - encoder.position).abs() > 1e-6
                    { return None; }
                }
                if meta.min != Some(0.0) || meta.max != Some(1.0) || meta.is_integral() { return None; }
            }
            MicLine(_) => (),
            _ => { self.surface_flag(&path)?; }
        }
        watch(&path);
        if conflict { return None; }
        let hit = format!("surface/{index}/{}/{}/{}/{linked}/{revision}{path}",
            self.surface_edits.selection, conn.generation(), store.tree_revision());
        Some(Binding {
            hit: ControlId { strip: hit.into(), control: control.clone() },
            target: ControlId { strip: strip.into(), control },
            path, peer,
        })
    }

    fn stock_preamp(&self, strip: &InputStrip, kind: PanelControl, mirrored: bool, watch: &mut impl FnMut(&str))
        -> Option<(Control, String)>
    {
        let p = strip.preamp.as_ref()?;
        let source = self.surface_source(strip)?;
        if !matches!(source.as_str(), "MIC" | "LINE") { return None; }
        let io = strip.io_type_path();
        watch(&io);
        watch(&p.hi_z());
        watch(&p.unison.effect_name());
        if self.store.tree().has_property(&p.unison.effect_name())
            && !self.str_at(&p.unison.effect_name())?.is_empty()
        { return None; }
        let name = match kind {
            Gain(_) => {
                // Only the standard 10..65 dB taper is defined by rack.
                let db = self.surface_number(&p.gain_db())?;
                let tapered = self.surface_number(&p.gain())?;
                if !(tapers::preamp::MIN_DB..=tapers::preamp::MAX_DB).contains(&db)
                    || (!mirrored && (db - tapers::preamp::db_from_tapered(tapered)).abs() > 1.0)
                    || self.str_at(&p.custom_display_text()).and_then(crate::custom_gain_text).is_some()
                { return None; }
                watch(&p.gain_db());
                watch(&p.knob_steps());
                watch(&p.custom_display_text());
                "preamp_gain"
            }
            LowCut(_) => "low_cut",
            Phase(_) => "phase",
            MicPad(_) if source == "MIC" => "pad",
            MicLine(_) if strip.right_index.is_none() && strip.io_type_selectable => {
                // Switching sources must not activate a stored 48V setting.
                if self.surface_flag(&p.phantom())? { return None; }
                watch(&p.phantom());
                let opposite = if source == "MIC" { "Line" } else { "Mic" };
                let n = strip.io_type_choices.iter().position(|v| v == opposite)?;
                let values = self.store.meta(&io)?.values.as_ref()?.as_array()?;
                let option = values.get(n)?;
                if option.get("value").unwrap_or(option).as_str()? != opposite
                    || option.get("enabled").is_some_and(|v| v.as_bool() != Some(true))
                    || option.get("locked").is_some_and(|v| v.as_bool() != Some(false))
                { return None; }
                return Some((Control::InputSource(n.try_into().ok()?), io));
            }
            _ => return None,
        };
        let path = Self::preamp_path(strip, name)?;
        let meta = self.store.meta(&path)?;
        if !self.preamp_enabled(strip, name) || meta.readonly || meta.enabled == Some(false) { return None; }
        if matches!(kind, Gain(_)) {
            if meta.min != Some(0.0) || meta.max != Some(1.0) || meta.is_integral()
                || !(0.0..=1.0).contains(&self.surface_number(&path)?)
            { return None; }
        } else {
            self.surface_flag(&path)?;
        }
        Some((Control::Preamp(name.into()), path))
    }

    pub(crate) fn stock_turning(&self, kind: PanelControl) -> bool {
        self.surface_edits.turn.as_ref().is_some_and(|t| t.kind == kind && t.edited)
    }

    // The writer already updates the tapered value and its dB companion
    // together. Tint that reading during the edit without caching a goal.
    pub(crate) fn stock_preview(&self, kind: PanelControl) -> Option<f64> {
        if !self.stock_turning(kind) { return None; }
        Some(self.stock_encoder(kind)?.db)
    }

    fn feedback_owner(&self) -> Option<(u64, u64)> {
        let Source::Engine(_) = self.panel_surface.source else { return None };
        let conn = self.store.connection()?;
        (self.surface_live() && conn.status() == ConnectionState::Ready)
            .then(|| (self.store.tree_revision(), conn.generation()))
    }

    pub(crate) fn stock_notice(&self) -> Option<&'static str> {
        let feedback = &self.surface_edits.feedback;
        let (at, message) = feedback.notice?;
        (at.elapsed() < NOTICE_TIME && self.feedback_owner() == Some(feedback.owner)).then_some(message)
    }

    fn poll_stock_feedback(&mut self) -> bool {
        let feedback = &self.surface_edits.feedback;
        if feedback.submitted.is_empty() && feedback.notice.is_none() { return false; }
        if self.feedback_owner() != Some(feedback.owner) {
            let changed = feedback.notice.is_some();
            self.surface_edits.feedback = Feedback::default();
            return changed;
        }
        let feedback = &mut self.surface_edits.feedback;
        let expired = feedback.notice.take_if(|(at, _)| at.elapsed() >= NOTICE_TIME).is_some();
        let mut refused = false;
        feedback.submitted.retain(|(at, path)| {
            if at.elapsed() >= NOTICE_TIME { return false; }
            if self.store.refusals().any(|r| r.at >= *at && r.path == *path) {
                refused = true;
                return false;
            }
            true
        });
        if refused { feedback.notice = Some((Instant::now(), "Change refused")); }
        refused || expired
    }

    pub(crate) fn apply_surface_control(&mut self, action: &Action) {
        if self.panel_only || !matches!(self.panel_surface.source, Source::Engine(_)) { return; }
        // Re-read queued changes before accepting an old hit, including a
        // change of owner with identical device paths.
        self.pump();
        let id = action.id();
        let Some(kind) = PanelControl::from_surface_id(id) else { return };
        let Some(binding) = self.stock_binding(kind) else { return };
        let knob = matches!(kind, Gain(_) | Level);
        match action {
            Action::Tap(_) | Action::Toggle(_) if !knob && *id == binding.hit => {
                self.end_surface_turn();
                self.apply(&Action::Toggle(binding.target));
            }
            Action::GestureBegin(_) if knob && *id == binding.hit => {
                // A fresh hit still has to match the previous owner, tree,
                // target paths and watched revisions (including Stereo).
                let peer = self.surface_edits.released.take().filter(|t| t.expected == binding.hit)
                    .and_then(|t| t.peer).or(binding.peer);
                self.end_surface_turn();
                let Some(conn) = self.store.connection() else { return };
                self.surface_edits.turn = Some(Turn {
                    kind, initial: id.clone(), expected: binding.hit,
                    generation: conn.generation(), tree: self.store.tree_revision(),
                    started: Instant::now(), edited: false, path: binding.path, peer,
                });
                self.apply(&Action::GestureBegin(binding.target));
            }
            Action::Set(_, value) if knob && (0.0..=1.0).contains(value) => {
                let Some(turn) = &self.surface_edits.turn else { return };
                if turn.initial != *id || turn.expected != binding.hit { return; }
                let Some(current) = self.stock_encoder(kind) else { return };
                let Some(position) = current.target(*value) else { return };
                self.apply(&Action::Set(binding.target, position));
                // No panel value may remain queued for a replacement owner.
                self.store.flush();
                if let Some(turn) = &self.surface_edits.turn {
                    self.surface_edits.feedback.record(turn);
                }
                if let Some(next) = self.stock_binding(kind) {
                    if let Some(turn) = &mut self.surface_edits.turn {
                        turn.edited = true;
                        turn.expected = next.hit;
                        if let Some([gain, db]) = &mut turn.peer {
                            gain.expect(position);
                            db.expect(tapers::preamp::db_from_tapered(position));
                        }
                    }
                } else {
                    self.end_surface_turn();
                }
            }
            Action::GestureEnd(_) if self.surface_edits.turn.as_ref().is_some_and(|t| t.initial == *id) => {
                self.close_surface_turn(true);
            }
            _ => (),
        }
    }

    pub(crate) fn reset_surface_edits(&mut self) {
        static NEXT: AtomicU64 = AtomicU64::new(1);
        self.end_surface_turn();
        self.surface_edits.feedback = Feedback::default();
        self.surface_edits.selection = NEXT.fetch_add(1, Ordering::Relaxed);
    }

    pub(crate) fn invalidate_surface_turn(&mut self) -> bool {
        let changed = self.poll_stock_feedback();
        let edits = &mut self.surface_edits;
        let linked_conflict = edits.turn.as_mut().or(edits.released.as_mut())
            .and_then(|t| t.peer.as_mut())
            .is_some_and(|peer| !peer.iter_mut().all(|echo| echo.accepts(&self.store)));
        let Some(turn) = self.surface_edits.turn.as_ref().or(self.surface_edits.released.as_ref())
            else { return changed };
        let refused = self.store.refusals().any(|r| r.at >= turn.started && r.path == turn.path);
        if refused || linked_conflict || self.stock_binding(turn.kind).is_none_or(|b| b.hit != turn.expected) {
            if self.surface_edits.turn.is_some() && turn.edited
                && self.feedback_owner() == Some((turn.tree, turn.generation))
            {
                let message = if refused { "Change refused" } else { "Adjustment interrupted" };
                self.surface_edits.feedback.notice.get_or_insert((Instant::now(), message));
            }
            return self.end_surface_turn() || changed;
        }
        changed
    }

    pub fn cancel_surface_drag(&mut self) -> bool {
        if self.panel_only { return self.cancel_panel_drag(); }
        self.end_surface_turn()
    }

    pub(crate) fn end_surface_turn(&mut self) -> bool {
        if let Some(peer) = &mut self.local_panel { return peer.cancel(); }
        self.close_surface_turn(false)
    }

    fn close_surface_turn(&mut self, released: bool) -> bool {
        self.surface_edits.released = None;
        let Some(turn) = self.surface_edits.turn.take() else { return false };
        // Always balance the local undo depth. An old undo close cannot
        // be sent on the next transport or on an observer.
        let same = self.store.tree_revision() == turn.tree && !self.panel_locked()
            && self.store.connection().is_some_and(|c| c.generation() == turn.generation
                && c.status() == ConnectionState::Ready && c.allows_writes());
        let enabled = self.store.writer().writes_enabled;
        if !same { self.store.set_writes_enabled(false); }
        self.store.end_gesture();
        if !same { self.store.set_writes_enabled(enabled); }
        // The last matching echo can land between drawing a knob and the
        // next press. Keep its hit stable. Any later unexpected peer change
        // still invalidates it through Echo::accepts on the next pump.
        if released && same && turn.peer.is_some() {
            self.surface_edits.released = Some(turn);
        }
        true
    }
}
