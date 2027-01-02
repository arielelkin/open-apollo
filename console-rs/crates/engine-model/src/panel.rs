//! Shared physical layout and strict observer reads. An ordinary engine
//! can opt into this layout through EngineMixer::select_panel_device.
//! Engine metadata is never evidence of a reported hardware value.

mod surface;
mod catalog;
pub use catalog::SurfacePlugin;
mod controls;
pub(crate) use controls::SurfaceEdits;
pub use surface::SurfaceInsert;
use surface::Source;

use super::{EngineMixer, preamp_led, surfaces::source_label};
use ua_engine::tapers::{self, monitor};
use rack::model::{MonitorOptions, PreampState};
use ua_engine::{InputStrip, MeterPaths, MeterReading, ReportedOutput, Store, Value};

/// A control on the panel. Availability and the wire representation are
/// supplied by the device backend, independently of display order.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PanelControl {
    Level,
    Mute,
    Direct(usize),
    InputMonitoring(usize),
    InputMute(usize),
    /// Physical output number from HeadphoneOutput, starting at one.
    Headphones(usize),
    Dim,
    Mono,
    Gain(usize),
    LowCut(usize),
    Phase(usize),
    MicLine(usize),
    MicPad(usize),
    Phantom(usize),
    /// Physical index of the pair leader.
    Link(usize),
}

pub(crate) const GAIN_STEPS: u16 = (tapers::preamp::MAX_DB - tapers::preamp::MIN_DB) as u16;

impl PanelControl {
    /// Physical ring travel uses the mixer taper, independently of the
    /// exact half-dB ticks used for relative gestures and command targets.
    pub fn ring_position(self, db: f64) -> f64 {
        match self {
            Self::Gain(_) => tapers::preamp::tapered_from_db(db),
            _ => monitor::tapered_from_db(db),
        }
    }

    /// Inverse of the physical encoder. Output values are hardware
    /// detents. Inputs have a readback-only position below minimum.
    pub(crate) fn encoder_target(self, current: u8, position: f64) -> Option<u8> {
        if !(0.0..=1.0).contains(&position) { return None; }
        use PanelControl::*;
        match self {
            Level | Headphones(_) if current <= monitor::MAX_HW => Some((position * f64::from(monitor::MAX_HW)).round() as u8),
            // GainC 0 is a possible LINE reading below the first writable
            // gain. Keep it as a no-op until the gesture moves up one step.
            Gain(_) if current == 0 => {
                let step = (position * f64::from(GAIN_STEPS + 1)).round() as u8;
                Some(if step == 0 { 0 } else { tapers::preamp::MIN_DB as u8 + step - 1 })
            }
            Gain(_) => Some(tapers::preamp::db_from_tapered(position) as u8),
            _ => None,
        }
    }

    /// Normalized gesture position and number of intervals between its
    /// endpoints. The sampled mixer taper cannot round-trip every MON code.
    pub fn encoder(self, db: f64) -> (f64, u16) {
        if matches!(self, Self::Gain(_)) {
            (tapers::preamp::tapered_from_db(db), GAIN_STEPS + u16::from(db == 0.0))
        } else {
            let position = (db - monitor::MIN_DB) / (monitor::MAX_DB - monitor::MIN_DB);
            (position.clamp(0.0, 1.0), u16::from(monitor::MAX_HW))
        }
    }
}

#[derive(Default)]
pub struct PanelSurface {
    revisions: (u64, u64, u64),
    source: Source,
    pub name: Option<String>,
    pub inputs: Vec<InputStrip>,
    pub outputs: Vec<PanelOutput>,
    pub headphones: usize,
    pub talkback: bool,
    pub alt: bool,
}

pub struct PanelOutput {
    pub report: ReportedOutput,
    pub knob: Option<PanelControl>,
}

impl PanelSurface {
    fn observe(&mut self, store: &Store) {
        let tree = store.tree();
        let Some(t) = store.topology_for_device(0) else { return };
        self.name = t.device_name.clone();
        self.talkback = tree.panel_reports(&t.talkback.on());
        self.alt = tree.panel_reports("/devices/0/AltMonSelection");
        let reported = |base: &str, keys: &[&str]| {
            keys.iter().any(|key| tree.panel_reports(&format!("{base}/{key}")))
        };
        self.inputs = t.all_inputs.iter().filter(|s| {
            s.preamp.as_ref().is_some_and(|p| {
                reported(&p.base, &["Gain", "48V", "Pad", "LowCut", "Phase", "HiZ"])
            }) || reported(&s.base, &["IOType", "Stereo", "DirectMonitor"])
                || !s.meters.is_empty()
        }).cloned().collect();

        for report in &t.reported_outputs {
            let knob = if t.monitor.as_ref().is_some_and(|m| m.base == report.base) {
                Some(PanelControl::Level)
            } else {
                t.headphones.iter().find(|hp| hp.base == report.base).map(|hp| PanelControl::Headphones(hp.number))
            };
            if matches!(knob, Some(PanelControl::Headphones(_))) { self.headphones += 1; }
            self.outputs.push(PanelOutput { report: report.clone(), knob });
        }
        self.outputs.sort_by_key(|out| match out.knob {
            Some(PanelControl::Level) => 0,
            Some(PanelControl::Headphones(_)) => 1,
            _ => 2,
        });
    }
}

impl EngineMixer {
    pub fn panel_reports(&self, path: &str) -> bool {
        self.store.tree().panel_reports(path)
    }

    // Readiness runs before panel_live() can be true. Never substitute
    // device map defaults for a missing reading.
    fn panel_field(&self, path: &str) -> Option<&Value> {
        if !self.panel_reports(path) { return None; }
        self.store.value(path).filter(|v| !matches!(v, Value::Null))
    }

    pub fn panel_value(&self, path: &str) -> Option<&Value> {
        if !self.panel_live() { return None; }
        self.panel_field(path)
    }

    /// Unlike ordinary engine values, observer flags and numbers have
    /// distinct wire types. Both the display and the controls depend on it.
    pub fn panel_flag(&self, path: &str) -> Option<bool> {
        let Value::Bool(v) = self.panel_value(path)? else { return None };
        Some(*v)
    }

    pub fn panel_number(&self, path: &str) -> Option<f64> {
        let Value::Number(v) = self.panel_value(path)? else { return None };
        v.is_finite().then_some(*v)
    }

    /// The physical send. A user's monitoring and mute choices are separate
    /// session values (see `panel_input_mix`).
    pub fn panel_input_monitor(&self, index: usize) -> Option<bool> {
        let path = format!("/devices/0/inputs/{index}/DirectMonitor");
        direct_send(self.panel_value(&path)?.as_str()?)
    }

    pub fn panel_surface(&self) -> &PanelSurface {
        &self.panel_surface
    }

    pub(super) fn panel_headphone_level(&self, number: usize) -> Option<&str> {
        let t = self.store.topology_for_device(0)?;
        let hp = t.headphones.iter().find(|hp| hp.number == number)?;
        t.reported_outputs.iter().find(|out| out.base == hp.base)?.level.as_deref()
    }

    /// Hi-Z overrides the stored MIC/LINE choice. A jack sensor that has
    /// stopped reporting cannot be assumed to be unplugged.
    pub fn panel_source(&self, strip: &InputStrip) -> Option<String> {
        if let Some(p) = strip.preamp.as_ref().filter(|p| p.has_hi_z)
            && self.panel_flag(&p.hi_z())?
        { return Some("HI-Z".into()); }
        let io = self.panel_value(&strip.io_type_path())?.as_str()?;
        (!io.is_empty()).then(|| source_label(io))
    }

    // A missing switch has no binding and stays dim on the rack. Never
    // infer a false value for an advertised but unreadable hardware switch.
    pub(super) fn panel_preamp(&self, strip: &InputStrip) -> Option<PreampState> {
        let p = strip.preamp.as_ref()?;
        let switch = |path: &str| {
            if self.store.tree().panel_reports(path) { self.panel_flag(path) } else { Some(false) }
        };
        let gain = self.panel_number(&p.gain())?;
        if !(0.0..=1.0).contains(&gain) { return None; }
        let source = self.panel_source(strip)?;
        Some(PreampState {
            gain,
            gain_text: format!("{:.0} dB", self.panel_number(&p.gain_db())?),
            pad_enabled: self.local_panel.is_some() && source == "MIC"
                && self.surface_switch(PanelControl::MicPad(strip.index)).available,
            source,
            phantom: switch(&p.phantom())?,
            pad: switch(&p.pad())?,
            low_cut: switch(&p.low_cut())?,
            phase: switch(&p.phase())?,
            input_led: strip.meters.first().map_or(0.0, |lane| preamp_led(self.panel_meter(lane).level_db)),
            ..PreampState::default()
        })
    }

    /// Path of the physical control under the front-panel encoder. Some
    /// observers only provide per-strip selection flags.
    pub fn panel_selection(&self) -> Option<&str> {
        if !self.panel_live() { return None; }
        let panel = self.panel_surface();
        let path = "/devices/0/FrontPanelFocus";
        let focus = if self.panel_reports(path) { Some(self.panel_value(path)?.as_str()?) } else { None };
        let selected = |base: &str| self.panel_flag(&format!("{base}/SelectedOnFront")) == Some(true);
        for strip in &panel.inputs {
            let active = match focus {
                Some(f) => f == format!("input{}", strip.index.saturating_add(1)),
                None => selected(&strip.base),
            };
            if active { return Some(&strip.base); }
        }
        panel.outputs.iter().find(|out| match (focus, out.knob) {
            (Some("monitor"), Some(PanelControl::Level)) => true,
            (Some("headphone"), Some(PanelControl::Headphones(_))) => panel.headphones == 1 || selected(&out.report.base),
            (Some(f), Some(PanelControl::Headphones(n))) => f == format!("headphone{n}"),
            (None, _) => selected(&out.report.base),
            _ => false,
        }).map(|out| out.report.base.as_str())
    }

    pub fn panel_alt_selection(&self) -> Option<u8> {
        let n = self.panel_number("/devices/0/AltMonSelection")?;
        (n.fract() == 0.0 && (0.0..=255.0).contains(&n)).then_some(n as u8)
    }

    pub(super) fn panel_monitor_options(&self) -> MonitorOptions {
        let Some(m) = self.store.topology().monitor.as_ref() else { return MonitorOptions::default() };
        MonitorOptions {
            dim: self.panel_flag(&m.dim()),
            talkback: self.panel_flag(&self.store.topology().talkback.on()),
            alt_selection: self.panel_alt_selection().unwrap_or_default(),
            knob_focus: self.panel_selection() == Some(m.base.as_str()),
            ..MonitorOptions::default()
        }
    }

    /// The two presentations share the physical sample. Drawing scales
    /// and near-floor smoothing belong to the presentation.
    pub fn panel_meter(&self, path: &MeterPaths) -> MeterReading {
        self.panel_meter_if_available(path).unwrap_or_default()
    }

    fn panel_meter_if_available(&self, path: &MeterPaths) -> Option<MeterReading> {
        if !self.live_meters || !self.panel_live() {
            return None;
        }
        reported_meter(&self.store, path)
    }

    pub(super) fn panel_ready(&self) -> bool {
        // Never loosen the monitor contract of an existing owner. The
        // standalone panel can also show read-only observers without a MON.
        if self.is_twin() || !self.panel_only {
            return self.store.topology_for_device(0).and_then(|t| t.monitor.as_ref()).is_some_and(|m| {
                matches!(self.panel_field(&m.level_db()), Some(Value::Number(db)) if (-96.0..=0.0).contains(db))
                    && matches!(self.panel_field(&m.level()), Some(Value::Number(v)) if (0.0..=1.0).contains(v))
                    && [m.mute(), m.mono(), m.dim()].iter()
                        .all(|p| matches!(self.panel_field(p), Some(Value::Bool(_))))
            });
        }
        let panel = self.panel_surface();
        !panel.inputs.is_empty() || !panel.outputs.is_empty() || panel.talkback || panel.alt
    }
}

pub(super) fn direct_send(state: &str) -> Option<bool> {
    match state {
        "on" => Some(true),
        "off" => Some(false),
        _ => None,
    }
}

fn reported_meter(store: &Store, path: &MeterPaths) -> Option<MeterReading> {
    let tree = store.tree();
    if !tree.panel_reports(&path.level()) {
        return None;
    }
    let mut reading = store.meters().reading_if_available(&path.base)?;
    if !tree.panel_reports(&path.peak()) {
        reading.peak_db = MeterReading::FLOOR;
    }
    if !tree.panel_reports(&path.clip()) {
        reading.clip = false;
    }
    Some(reading)
}

#[cfg(test)]
mod tests {
    use super::*;
    use ua_engine::{Property, Snapshot, Tree};

    fn reported(tree: &mut Tree, path: &str, value: Value) {
        let mut p = Property::with_value(value);
        p.extra.insert("panel_readback".into(), true.into());
        tree.set_property(path, p);
    }

    fn panel(tree: Tree) -> EngineMixer {
        let mut mixer = EngineMixer::new(Store::from_snapshot(Snapshot::new(tree, Default::default())));
        mixer.panel_only = true;
        mixer
    }

    #[test]
    fn a_replacement_with_the_same_channel_paths_can_drop_capabilities() {
        let mut tree = Tree::new();
        tree.set_value("/devices/0/PanelReadOnly", true.into());
        let path = "/devices/0/inputs/0/preamps/0/Gain";
        reported(&mut tree, path, 40.0.into());
        let mut mixer = panel(tree.clone());
        assert_eq!(mixer.panel_surface().inputs.len(), 1);
        tree.set_property(path, Property::with_value(40.0.into()));
        mixer.store_mut().load(Snapshot::new(tree, Default::default()));
        mixer.pump();
        assert!(mixer.panel_surface().inputs.is_empty());
        assert!(!mixer.panel_ready());
    }

    #[test]
    fn only_measured_strips_on_the_observed_device_are_present() {
        let mut tree = Tree::new();
        tree.set_value("/devices/0/PanelReadOnly", true.into());
        tree.set_value("/devices/0/inputs/0/preamps/0/Gain", 60.0.into());
        tree.set_value("/devices/0/inputs/1/IOType", "Virtual".into());
        reported(&mut tree, "/devices/1/inputs/3/preamps/0/Gain", 55.0.into());
        for i in [2, 3, 5, 6] {
            let base = format!("/devices/0/inputs/{i}");
            reported(&mut tree, &format!("{base}/preamps/0/Gain"), Value::Null);
            reported(&mut tree, &format!("{base}/Stereo"), true.into());
        }
        reported(&mut tree, "/devices/0/inputs/8/meters/0/MeterLevel", (-33.0).into());
        let mixer = panel(tree);
        let surface = mixer.panel_surface();
        assert_eq!(surface.inputs.iter().map(|s| s.index).collect::<Vec<_>>(), [2, 3, 5, 6, 8]);
        assert!(surface.inputs.last().unwrap().preamp.is_none());
        assert!(surface.outputs.is_empty());
        assert!(mixer.panel_ready());
        assert!(mixer.panel_reports("/devices/0/inputs/2/preamps/0/Gain"));
        assert!(!mixer.panel_reports("/devices/0/inputs/0/preamps/0/Gain"));
    }

    #[test]
    fn null_level_hides_held_peak_and_clip_until_measurement_resumes() {
        let meter = MeterPaths::new("/devices/0/inputs/0/meters/0");
        let mut tree = Tree::new();
        tree.set_value("/devices/0/PanelReadOnly", true.into());
        reported(&mut tree, &meter.level(), (-2.0).into());
        reported(&mut tree, &meter.peak(), 0.0.into());
        reported(&mut tree, &meter.clip(), true.into());
        let mixer = panel(tree);
        let store = mixer.store();
        assert!(reported_meter(store, &meter).unwrap().clip);
        store.meters().ingest(&meter.level(), &Value::Null);
        assert_eq!(reported_meter(store, &meter), None);
        store.meters().ingest(&meter.peak(), &Value::Null);
        store.meters().ingest(&meter.clip(), &Value::Null);
        store.meters().ingest(&meter.level(), &(-77.0).into());
        assert_eq!(reported_meter(store, &meter), Some(MeterReading {
            updates: 4, ..MeterReading::SILENT
        }));
    }

    #[test]
    fn a_reused_meter_path_cannot_inherit_unreported_peaks_or_clips() {
        let meter = MeterPaths::new("/devices/0/outputs/4/meters/1");
        let mut tree = Tree::new();
        tree.set_value("/devices/0/PanelReadOnly", true.into());
        reported(&mut tree, &meter.level(), (-26.0).into());
        reported(&mut tree, &meter.peak(), (-3.0).into());
        reported(&mut tree, &meter.clip(), true.into());
        let mut mixer = panel(tree.clone());
        assert!(reported_meter(mixer.store(), &meter).unwrap().clip);

        tree.set_property(&meter.peak(), Property::with_value((-3.0).into()));
        tree.set_property(&meter.clip(), Property::with_value(true.into()));
        mixer.store_mut().load(Snapshot::new(tree.clone(), Default::default()));
        assert_eq!(reported_meter(mixer.store(), &meter),
                   Some(MeterReading { level_db: -26.0, ..MeterReading::SILENT }));
        tree.set_property(&meter.level(), Property::with_value(0.0.into()));
        mixer.store_mut().load(Snapshot::new(tree, Default::default()));
        assert_eq!(reported_meter(mixer.store(), &meter), None);
    }

    #[test]
    fn both_views_find_reported_lanes_after_unused_slots() {
        let mut tree = Tree::new();
        let input = "/devices/0/inputs/0";
        let output = "/devices/0/outputs/4";
        reported(&mut tree, &format!("{output}/CRMonitorLevel"), (-34.0).into());
        reported(&mut tree, &format!("{output}/Mute"), true.into());
        tree.set_value(&format!("{output}/CRMonitorLevelTapered"), 0.5.into());
        for base in [input, output] {
            for i in [0, 1] {
                tree.set_value(&format!("{base}/meters/{i}/MeterLevel"), 0.0.into());
            }
            reported(&mut tree, &format!("{base}/meters/3/MeterLevel"), Value::Null);
        }
        reported(&mut tree, &format!("{output}/meters/5/MeterLevel"), (-24.0).into());
        let normal = ua_engine::Topology::from_tree(&tree);
        assert_eq!(normal.input(0).unwrap().meters[0].base, format!("{input}/meters/0"));
        assert_eq!(normal.monitor.unwrap().meters[1].base, format!("{output}/meters/1"));

        tree.set_value("/devices/0/PanelReadOnly", true.into());
        let mut mixer = panel(tree.clone());
        let view = mixer.panel_surface();
        let topology = mixer.store().topology();
        assert_eq!(view.inputs.len(), 1);
        assert_eq!(view.inputs[0].meters[0].base, format!("{input}/meters/3"));
        let meters = &topology.monitor.as_ref().unwrap().meters;
        assert_eq!(*meters, view.outputs[0].report.meters);
        assert_eq!(meters[0].base, format!("{output}/meters/3"));
        assert_eq!(meters[1].base, format!("{output}/meters/5"));

        // A numeric marker cannot enable observer layout or engine writes.
        mixer.store_mut().apply([("/devices/0/PanelReadOnly".into(), 1.0.into())]);
        mixer.pump();
        assert!(mixer.store().tree().panel_restricted(0));
        assert!(mixer.panel_surface().outputs.is_empty());
        assert_eq!(mixer.store().topology().input(0).unwrap().meters[0].base, format!("{input}/meters/0"));
        mixer.store_mut().apply([("/devices/0/PanelReadOnly".into(), true.into())]);
        mixer.pump();
        assert_eq!(mixer.panel_surface().outputs.len(), 1);

        // A regular engine can replace an observer at the same endpoint.
        // Its own mixer keeps the normal lanes, the panel drops all strips.
        tree.set_value("/devices/0/PanelReadOnly", false.into());
        mixer.store_mut().load(Snapshot::new(tree, Default::default()));
        mixer.pump();
        assert_eq!(mixer.store().topology().input(0).unwrap().meters[0].base, format!("{input}/meters/0"));
        assert!(mixer.panel_surface().inputs.is_empty());
        assert!(mixer.panel_surface().outputs.is_empty());
    }

    #[test]
    fn outputs_follow_reported_roles_including_multiple_headphones_and_meter_only_rows() {
        let mut tree = Tree::new();
        tree.set_value("/devices/0/PanelReadOnly", true.into());
        tree.set_value("/devices/0/outputs/0/CRMonitorLevel", (-16.0).into());
        reported(&mut tree, "/devices/0/outputs/2/SelectedOnFront", true.into());
        reported(&mut tree, "/devices/0/outputs/3/meters/0/MeterLevel", Value::Null);
        for n in [7, 11] {
            let base = format!("/devices/0/outputs/{n}");
            tree.set_value(&format!("{base}/IOType"), "Headphone".into());
            reported(&mut tree, &format!("{base}/CRMonitorLevel"), (-40.0).into());
        }
        reported(&mut tree, "/devices/0/outputs/21/CRMonitorLevel", (-48.0).into());
        reported(&mut tree, "/devices/0/outputs/21/Mute", true.into());
        let mixer = panel(tree);
        let surface = mixer.panel_surface();
        let outputs = &surface.outputs;
        assert_eq!(outputs.iter().map(|o| o.knob).collect::<Vec<_>>(),
            [Some(PanelControl::Level), Some(PanelControl::Headphones(1)),
             Some(PanelControl::Headphones(2)), None]);
        assert!(outputs[0].report.has_switches() && !outputs[1].report.has_switches());
        assert_eq!(outputs[2].report.base, "/devices/0/outputs/11");
        assert_eq!(outputs[3].report.meters[0].base, "/devices/0/outputs/3/meters/0");
        assert!(surface.inputs.is_empty() && !surface.talkback && !surface.alt);
    }
}
