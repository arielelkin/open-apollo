//! Physical observations shared by Console and the optional panel view.
use super::{EngineMixer, preamp_led, surfaces::source_label};
use rack::model::PreampState;
use ua_engine::{InputStrip, MeterPaths, MeterReading, Store, Value};

impl EngineMixer {
    pub fn panel_reports(&self, path: &str) -> bool {
        self.store.tree().panel_reports(path)
    }

    // Readiness runs before panel_live() can be true. Never substitute
    // device map defaults for a missing reading.
    fn panel_field(&self, path: &str) -> Option<&Value> {
        if !self.panel_reports(path) {
            return None;
        }
        self.store.value(path).filter(|v| !matches!(v, Value::Null))
    }

    pub fn panel_value(&self, path: &str) -> Option<&Value> {
        if !self.panel_live() {
            return None;
        }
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

    /// Hi-Z overrides the stored MIC/LINE choice. A jack sensor that has
    /// stopped reporting cannot be assumed to be unplugged.
    pub fn panel_source(&self, strip: &InputStrip) -> Option<String> {
        if let Some(p) = strip.preamp.as_ref().filter(|p| p.has_hi_z)
            && self.panel_flag(&p.hi_z())?
        {
            return Some("HI-Z".into());
        }
        let io = self.panel_value(&strip.io_type_path())?.as_str()?;
        (!io.is_empty()).then(|| source_label(io))
    }

    /// The per-input send is independent of MON mute and preamp focus.
    /// Missing and transitional receipts cannot establish a switch state.
    pub fn panel_input_monitoring(&self, strip: &InputStrip) -> Option<bool> {
        match self.panel_value(&format!("{}/DirectMonitor", strip.base))?.as_str()? {
            "on" => Some(true),
            "off" => Some(false),
            _ => None,
        }
    }

    // The rack needs a complete PreampState. In the front-panel view each
    // switch can be drawn independently as unavailable.
    pub(super) fn panel_preamp(&self, strip: &InputStrip) -> Option<PreampState> {
        let p = strip.preamp.as_ref()?;
        let gain = self.panel_number(&p.gain())?;
        if !(0.0..=1.0).contains(&gain) {
            return None;
        }
        Some(PreampState {
            gain,
            gain_text: format!("{:.0} dB", self.panel_number(&p.gain_db())?),
            source: self.panel_source(strip)?,
            phantom: self.panel_flag(&p.phantom())?,
            pad: self.panel_flag(&p.pad())?,
            low_cut: self.panel_flag(&p.low_cut())?,
            phase: self.panel_flag(&p.phase())?,
            input_led: strip.meters.first().map_or(0.0, |lane| preamp_led(self.panel_meter(lane).level_db)),
            ..PreampState::default()
        })
    }

    /// The two presentations share the physical sample. Drawing scales
    /// and near-floor smoothing belong to the presentation.
    pub fn panel_meter(&self, path: &MeterPaths) -> MeterReading {
        if !self.live_meters || !self.panel_live() {
            return MeterReading::SILENT;
        }
        reported_meter(&self.store, path)
    }

    pub fn panel_headphone_db(&self) -> Option<f64> {
        self.store.topology().headphones.iter().find_map(|hp| {
            self.panel_number(&format!("{}/CRMonitorLevel", hp.base)).filter(|db| (-96.0..=0.0).contains(db))
        })
    }

    pub(super) fn panel_ready(&self) -> bool {
        self.store.topology_for_device(0).and_then(|t| t.monitor.as_ref()).is_some_and(|m| {
            matches!(self.panel_field(&m.level_db()), Some(Value::Number(db)) if (-96.0..=0.0).contains(db))
                && matches!(self.panel_field(&m.level()), Some(Value::Number(v)) if (0.0..=1.0).contains(v))
                && [m.mute(), m.mono(), m.dim()].iter().all(|p| matches!(self.panel_field(p), Some(Value::Bool(_))))
        })
    }
}

fn reported_meter(store: &Store, path: &MeterPaths) -> MeterReading {
    let tree = store.tree();
    if !tree.panel_reports(&path.level()) {
        return MeterReading::SILENT;
    }
    let mut reading = store.meter(&path.base);
    if !tree.panel_reports(&path.peak()) {
        reading.peak_db = MeterReading::FLOOR;
    }
    if !tree.panel_reports(&path.clip()) {
        reading.clip = false;
    }
    reading
}
