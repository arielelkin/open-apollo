//! Typed capabilities of the local monitor owner. The observer remains
//! read-only. Recheck the token, readback and mode on release, and send
//! at most one explicit target per gesture.
use super::{Action, Control, ControlId, EngineMixer, Offer};
use ua_engine::{Value, tapers};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PanelControl {
    Level,
    Mute,
    Direct(usize),
    Headphones,
    Dim,
    Mono,
    Gain(usize),
    LowCut(usize),
    Phase(usize),
}

use PanelControl::*;

const KEYS: &[(&str, PanelControl)] = &[
    ("level", Level), ("mute", Mute), ("direct1", Direct(0)), ("direct2", Direct(1)),
    ("hp", Headphones), ("dim", Dim), ("mono", Mono),
    ("gain1", Gain(0)), ("gain2", Gain(1)),
    ("hpf1", LowCut(0)), ("hpf2", LowCut(1)), ("phase1", Phase(0)), ("phase2", Phase(1)),
];

fn capability(text: &str, wanted: PanelControl, desktop: bool) -> Option<(&str, &'static str)> {
    let (token, names) = text.split_once(' ')?;
    if token.len() != 32 || !token.bytes().all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c)) {
        return None;
    }
    let mut matched = None;
    let mut seen = 0u16;
    for name in names.split(' ') {
        let i = KEYS.iter().position(|(key, _)| *key == name)?;
        let (key, kind) = KEYS[i];
        if seen & (1 << i) != 0 || (desktop && !matches!(kind, Level | Mute | Direct(_) | Dim | Mono)) {
            return None;
        }
        seen |= 1 << i;
        if kind == wanted {
            matched = Some((token, key));
        }
    }
    matched
}

pub(super) fn raw(db: f64) -> Option<u8> {
    let raw = 192.0 + 2.0 * db;
    (raw.fract() == 0.0 && (0.0..=192.0).contains(&raw)).then_some(raw as u8)
}

// The owner also checks the last level heard with both effects off.
fn live_effect_allowed((raw, muted): (u8, bool), active: u8, current: u8) -> bool {
    let live = (1..=136).contains(&raw);
    if current == 0 {
        active == 0 && !muted && live
    } else {
        (raw == 0 && muted) || (active == 1 && live)
    }
}

struct RuntimeControl {
    id: ControlId,
    current: u8,
    attenuate_only: bool,
}

impl PanelControl {
    fn value(self, mixer: &EngineMixer) -> Option<u8> {
        let topology = mixer.store.topology();
        let preamp = |index| topology.all_inputs.iter().find(|s| s.index == index)?.preamp.as_ref();
        let boolean = |path: String| match mixer.panel_value(&path)? {
            Value::Bool(v) => Some(u8::from(*v)),
            _ => None,
        };
        match self {
            Level => Some(mixer.panel_mon()?.0),
            Mute => Some(u8::from(mixer.panel_mon()?.1)),
            Direct(index) => match mixer.panel_input_monitor(index)? {
                "off" => Some(0),
                "on" => Some(1),
                _ => None,
            },
            Headphones => {
                let hp = topology.headphones.first()?;
                let Value::Number(db) = mixer.panel_value(&format!("{}/CRMonitorLevel", hp.base))? else { return None };
                raw(*db)
            }
            Dim => boolean(topology.monitor.as_ref()?.dim()),
            Mono => boolean(topology.monitor.as_ref()?.mono()),
            Gain(i) => {
                let Value::Number(db) = mixer.panel_value(&preamp(i)?.gain_db())? else { return None };
                (db.fract() == 0.0 && (10.0..=47.0).contains(db)).then_some(*db as u8)
            }
            LowCut(i) => boolean(preamp(i)?.low_cut()),
            Phase(i) => boolean(preamp(i)?.phase()),
        }
    }

    fn id(self, token: &str, key: &str, current: u8) -> ControlId {
        let control = match self {
            Level | Headphones => Control::MonitorLevel,
            Mute => Control::MonitorMute,
            Direct(_) => Control::DirectMonitor(current == 0),
            Dim => Control::MonitorDim,
            Mono => Control::MonitorMono,
            Gain(_) => Control::Preamp("preamp_gain".into()),
            LowCut(_) => Control::Preamp("low_cut".into()),
            Phase(_) => Control::Preamp("phase".into()),
        };
        ControlId { strip: format!("panel-{token}-{key}").into(), control }
    }

    /// Normalized encoder position and number of intervals between its
    /// endpoints. The sampled mixer taper cannot round-trip every MON code.
    pub fn encoder(self, db: f64) -> (f64, u16) {
        if matches!(self, Gain(_)) {
            let steps = tapers::preamp::MAX_DB - tapers::preamp::MIN_DB;
            (tapers::preamp::tapered_from_db(db), steps as u16)
        } else {
            (((192.0 + 2.0 * db) / 192.0).clamp(0.0, 1.0), 192)
        }
    }

    fn drag(self, current: u8, value: f64) -> Option<u8> {
        if !(0.0..=1.0).contains(&value) { return None; }
        let level = (value * 192.0).round() as u8;
        match self {
            Level if current <= 148 => Some(level.min(148).min(current + 12)),
            Headphones => {
                Some(if level < current { level.min(148) } else { current })
            }
            Gain(_) if (10..=47).contains(&current) => Some((tapers::preamp::db_from_tapered(value) as u8)
                .clamp((current - 1).max(10), (current + 1).min(47))),
            _ => None,
        }
    }
}

impl EngineMixer {
    pub(super) fn runtime_property(&self) -> Option<&str> {
        let property = self.store.property("/devices/0/PanelControls")?;
        if property.extra.get("panel_control")?.as_bool() != Some(true) { return None; }
        property.value.as_ref()?.as_str()
    }

    fn runtime_control(&self, kind: PanelControl) -> Option<RuntimeControl> {
        let client = self.monitor_client.as_ref()?;
        if client.pending.is_some() || client.failed || client.ended
            || self.desktop.as_ref().is_some_and(|s| {
                client.desktop_session.is_none() || s.control_session() != client.desktop_session
            })
            || client.generation != Some(self.store.connection()?.generation())
            || self.panel_value("/devices/0/FrontPanelFocus")?.as_str()? != "monitor"
        {
            return None;
        }
        let grants = self.runtime_property()?;
        let (token, key) = capability(grants, kind, self.desktop.is_some())?;
        if client.declined_token.as_deref() == Some(token) { return None; }
        // A standalone client can use a desktop socket. Low cut is specific
        // to the parked bench, while DIM and MONO are shared.
        let bench = self.desktop.is_none() && grants.split(' ').any(|name| name == "hpf1");
        let (raw, muted) = self.panel_mon()?;
        if raw > 148 { return None; }
        let parked = raw == 0 && muted;
        let active = Dim.value(self)? + Mono.value(self)?;
        let current = kind.value(self)?;
        let attenuate_only = kind == Level && (active != 0 || (muted && !bench));
        let allowed = match kind {
            Level => raw != 0 || !attenuate_only,
            Mute => active == 0 || !muted,
            Direct(_) => parked && active == 0,
            _ if Direct(0).value(self)? != 0 || Direct(1).value(self)? != 0 => false,
            Dim | Mono if !bench => live_effect_allowed((raw, muted), active, current),
            _ => parked && (kind != Headphones || current != 0),
        };
        allowed.then(|| RuntimeControl { id: kind.id(token, key, current), current, attenuate_only })
    }

    pub fn panel_control(&self, kind: PanelControl) -> Option<ControlId> {
        self.runtime_control(kind).map(|control| control.id)
    }

    pub(super) fn has_runtime_control(&self) -> bool {
        KEYS.iter().any(|(_, kind)| self.panel_control(*kind).is_some())
    }

    pub(super) fn current_drag(&self, id: &ControlId) -> bool {
        [Level, Headphones, Gain(0), Gain(1)].into_iter().any(|kind| self.panel_control(kind).as_ref() == Some(id))
    }

    pub fn cancel_panel_drag(&mut self) {
        if let Some(client) = &mut self.monitor_client { client.drag = None; }
    }

    /// The proposed target in dB. Never substitute this for the live reading.
    pub fn panel_preview(&self, kind: PanelControl) -> Option<f64> {
        let (id, value) = self.monitor_client.as_ref()?.drag.as_ref()?;
        if self.panel_control(kind)? != *id { return None; }
        Some(if matches!(kind, Gain(_)) { *value as f64 } else { (*value as f64 - 192.0) / 2.0 })
    }

    pub(super) fn runtime_confirmed(&self, offer: &Offer) -> bool {
        offer.runtime.is_none_or(|(kind, target)| kind.value(self) == Some(target))
    }

    pub(super) fn runtime_offer(&mut self, action: &Action) -> Option<Offer> {
        let id = action.id();
        let (_, name) = id.strip.rsplit_once('-')?;
        let (_, kind) = *KEYS.iter().find(|(key, _)| *key == name)?;
        let RuntimeControl { id: current_id, current, attenuate_only } = self.runtime_control(kind)?;
        if current_id != *id { return None; }
        let (token, key) = capability(self.runtime_property()?, kind, self.desktop.is_some())?;
        let command = format!("{token} {key}");
        let mut target = self.panel_mon()?;
        let client = self.monitor_client.as_mut()?;
        let knob = matches!(kind, Level | Headphones | Gain(_));
        let value = match action {
            Action::GestureBegin(_) if knob => {
                client.drag = Some((id.clone(), current));
                return None;
            }
            Action::Set(_, value) if knob => {
                let (_, preview) = client.drag.as_mut().filter(|(active, _)| active == id)?;
                let next = kind.drag(current, *value)?;
                *preview = if attenuate_only { next.min(current) } else { next };
                return None;
            }
            Action::GestureEnd(_) if knob => client.drag.take().filter(|(active, _)| active == id)?.1,
            Action::Tap(_) if !knob && client.drag.is_none() => 1 - current,
            _ => return None,
        };
        if value == current || (attenuate_only && value > current) { return None; }
        match kind {
            Level => target.0 = value,
            Mute => target.1 = value != 0,
            _ => (),
        }
        Some(Offer {
            message: format!("{command} {value}"),
            id: current_id,
            target,
            label: "",
            input: None,
            runtime: Some((kind, value)),
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_explicit_controls_in_the_right_mode() {
        let nonce = "0123456789abcdef0123456789abcdef";
        let grants = format!("{nonce} level mute direct1");
        assert_eq!(capability(&grants, Direct(0), true), Some((nonce, "direct1")));
        assert!(capability(&grants, Direct(1), true).is_none());
        for malformed in [" level", "level\n", "level level", "level madeup", "level "] {
            assert!(capability(&format!("{nonce} {malformed}"), Level, false).is_none());
        }
        assert!(capability(&grants[1..], Level, false).is_none());
        assert!(capability(&format!("{grants} hp"), Level, true).is_none());
        assert!(capability(&format!("{grants} hp"), Headphones, false).is_some());
        let effects = format!("{nonce} level mute dim mono");
        assert_eq!(capability(&effects, Dim, true), Some((nonce, "dim")));
        assert_eq!(capability(&effects, Mono, true), Some((nonce, "mono")));
        assert!(capability(&format!("{effects} hpf1"), Dim, true).is_none());
        assert!(capability(&format!("{effects} hp"), Mono, true).is_none());
    }

    #[test]
    fn stale_pad_grants_invalidate_the_entire_panel_offer() {
        let nonce = "0123456789abcdef0123456789abcdef";
        let bench = format!("{nonce} level mute dim mono hpf1 hpf2 phase1 phase2");
        assert_eq!(capability(&bench, LowCut(0), false), Some((nonce, "hpf1")));
        for pad in ["pad1", "pad2"] {
            assert!(capability(&format!("{bench} {pad}"), LowCut(0), false).is_none());
            assert!(capability(&format!("{nonce} level {pad}"), Level, true).is_none());
        }
    }

    #[test]
    fn live_effects_are_exclusive_and_bounded() {
        for raw in [1, 136] {
            assert!(live_effect_allowed((raw, false), 0, 0));
            assert!(!live_effect_allowed((raw, true), 0, 0));
            assert!(!live_effect_allowed((raw, false), 1, 0));
            assert!(live_effect_allowed((raw, false), 1, 1));
            assert!(live_effect_allowed((raw, true), 1, 1));
            assert!(!live_effect_allowed((raw, true), 2, 1));
        }
        assert!(!live_effect_allowed((0, false), 0, 0));
        assert!(!live_effect_allowed((0, false), 1, 1));
        assert!(!live_effect_allowed((137, false), 0, 0));
        assert!(!live_effect_allowed((137, false), 1, 1));
        assert!(!live_effect_allowed((0, false), 2, 1));
        assert!(live_effect_allowed((0, true), 2, 1));
    }

    #[test]
    fn panel_drag_never_inverts_direction_or_changes_a_stationary_level() {
        for kind in [Level, Headphones, Gain(0), Gain(1)] {
            let range = match kind { Level => 0..=148, Headphones => 0..=192, _ => 10..=47 };
            for current in range {
                let db = if matches!(kind, Gain(_)) { current as f64 } else { (current as f64 - 192.0) / 2.0 };
                let (position, steps) = kind.encoder(db);
                assert_eq!(kind.drag(current, position), Some(current));
                if matches!(kind, Gain(_)) {
                    let step = 1.0 / f64::from(steps);
                    assert_eq!(kind.drag(current, (position - step).max(0.0)), Some((current - 1).max(10)));
                    assert_eq!(kind.drag(current, position + step), Some((current + 1).min(47)));
                }
                for delta in [1.0 / 3000.0, 1.0 / 300.0, 1.0 / f64::from(steps), 0.1, 1.0] {
                    let down = kind.drag(current, (position - delta).max(0.0)).unwrap();
                    let up = kind.drag(current, (position + delta).min(1.0)).unwrap();
                    assert!(down <= current && current <= up, "{kind:?} at {current}");
                    if kind == Headphones { assert_eq!(up, current); }
                }
            }
        }
        let (position, _) = Level.encoder(-80.0);
        assert_eq!(Level.drag(32, position - 1.0 / 300.0), Some(31));
        assert_eq!(Level.drag(32, position - 1.0 / 3000.0), Some(32));
        assert_eq!(Headphones.drag(192, 191.0 / 192.0), Some(148));
    }

    #[test]
    fn knob_targets_are_bounded_per_release() {
        assert_eq!(Level.drag(0, 1.0), Some(12));
        assert_eq!(Level.drag(140, 1.0), Some(148));
        assert_eq!(Level.drag(148, 0.0), Some(0));
        assert_eq!(Level.drag(149, 0.0), None);
        assert_eq!(Level.drag(148, f64::NAN), None);
        assert_eq!(Headphones.drag(130, 1.0), Some(130));
        assert_eq!(Headphones.drag(130, 0.0), Some(0));
        // The shared preamp taper already rounds to the nearest dB.
        for db in [38.99, 39.01] {
            assert_eq!(Gain(0).drag(39, tapers::preamp::tapered_from_db(db)), Some(39));
        }
        assert_eq!(Gain(0).drag(20, 1.0), Some(21));
        assert_eq!(Gain(1).drag(10, 0.0), Some(10));
        assert_eq!(Gain(0).drag(47, 1.0), Some(47));
        assert_eq!(Gain(0).drag(48, 0.0), None);
    }
}
