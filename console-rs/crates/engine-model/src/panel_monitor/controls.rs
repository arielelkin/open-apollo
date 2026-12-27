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
    MicLine(usize),
    MicPad(usize),
    Link,
}

use PanelControl::*;

const KEYS: &[(&str, PanelControl)] = &[
    ("level", Level), ("mute", Mute), ("direct1", Direct(0)), ("direct2", Direct(1)),
    ("hp", Headphones), ("dim", Dim), ("mono", Mono),
    ("gain1", Gain(0)), ("gain2", Gain(1)),
    ("hpf1", LowCut(0)), ("hpf2", LowCut(1)), ("phase1", Phase(0)), ("phase2", Phase(1)),
    ("micline1", MicLine(0)), ("micline2", MicLine(1)),
    ("micpad1", MicPad(0)), ("micpad2", MicPad(1)), ("link", Link),
];

#[derive(Debug, PartialEq, Eq)]
struct Grant<'a> {
    token: &'a str,
    key: &'static str,
    bench: bool,
    hp_max: Option<u8>,
    line_max: Option<[u8; 2]>,
}

impl Grant<'_> {
    fn ceiling(&self, kind: PanelControl) -> Option<u8> {
        match kind {
            Gain(i) => self.line_max?.get(i).copied(),
            Headphones => self.hp_max,
            _ => None,
        }
    }
}

fn capability(text: &str, wanted: PanelControl, desktop: bool) -> Option<Grant<'_>> {
    let (token, names) = text.split_once(' ')?;
    if token.len() != 32 || !token.bytes().all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c)) {
        return None;
    }
    let mut matched = None;
    let mut seen = 0u32;
    let mut bench_inputs = false;
    let mut line_inputs = false;
    let mut effects = false;
    let mut hp = false;
    let mut hp_max = None;
    let mut limits = [None; 2];
    for name in names.split(' ') {
        if let Some(s) = name.strip_prefix("line") {
            let (channel, db) = s.split_once("max")?;
            let i = match channel { "1" => 0, "2" => 1, _ => return None };
            if limits[i].is_some() || db.len() != 2 { return None; }
            limits[i] = Some(db.parse::<u8>().ok().filter(|n| (10..=47).contains(n))?);
            continue;
        }
        if let Some(s) = name.strip_prefix("hpmax") {
            if hp_max.is_some() || !matches!(s.as_bytes().first(), Some(b'1'..=b'9')) {
                return None;
            }
            hp_max = Some(s.parse::<u8>().ok().filter(|n| *n <= 148)?);
            continue;
        }
        let i = KEYS.iter().position(|(key, _)| *key == name)?;
        let (key, kind) = KEYS[i];
        match kind {
            Level | Mute | Direct(_) => (),
            Headphones => hp = true,
            Dim | Mono => effects = true,
            Gain(_) | LowCut(_) | Phase(_) => line_inputs = true,
            MicLine(_) | MicPad(_) | Link => bench_inputs = true,
        }
        if seen & (1 << i) != 0 { return None; }
        seen |= 1 << i;
        if kind == wanted {
            matched = Some(key);
        }
    }
    if hp_max.is_some() && !hp { return None; }
    // Both ceilings identify a desktop LINE grant, even for a standalone
    // client. Bare input keys retain their original bench semantics.
    let line_max = match limits {
        [None, None] => None,
        [Some(a), Some(b)] if line_inputs && !bench_inputs && !effects && !hp => Some([a, b]),
        _ => return None,
    };
    let bench = bench_inputs || (line_inputs && line_max.is_none());
    if desktop && bench { return None; }
    Some(Grant { token, key: matched?, bench, hp_max, line_max })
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

#[derive(Clone, Copy, PartialEq, Eq)]
struct Input {
    line: bool,
    linked: bool,
    gain: u8,
    pad: bool,
    low_cut: bool,
    phase: bool,
}

impl Input {
    fn read(mixer: &EngineMixer, index: usize) -> Option<Self> {
        let strip = mixer.store.topology().all_inputs.iter().find(|s| s.index == index)?;
        let p = strip.preamp.as_ref()?;
        let flag = |path: String| match mixer.panel_value(&path)? {
            Value::Bool(v) => Some(*v),
            _ => None,
        };
        // The Twin has a single front jack, on input 1.
        if flag(p.phantom())? || (index == 0 && flag(p.hi_z())?) { return None; }
        let line = match mixer.panel_value(&strip.io_type_path())?.as_str()? {
            "Line" => true,
            "Mic" => false,
            _ => return None,
        };
        let Value::Number(db) = mixer.panel_value(&p.gain_db())? else { return None };
        if *db != 0.0 && !(db.fract() == 0.0 && (10.0..=47.0).contains(db)) { return None; }
        Some(Self { line, gain: *db as u8, linked: flag(strip.stereo())?,
            pad: flag(p.pad())?, low_cut: flag(p.low_cut())?, phase: flag(p.phase())? })
    }
}

fn inputs_allow([a, b]: [Input; 2], kind: PanelControl) -> bool {
    if a.linked != b.linked { return false; }
    let gains = a.gain >= 10 && b.gain >= 10;
    if kind == Link {
        return gains && a.line && a == b;
    }
    if a.linked { return false; }
    match kind {
        MicLine(i @ 0..=1) => gains && [b, a][i].line,
        MicPad(i @ 0..=1) => gains && ![a, b][i].line && [b, a][i].line,
        MicLine(_) | MicPad(_) => false,
        _ => a.line && b.line,
    }
}

struct RuntimeControl<'a> {
    grant: Grant<'a>,
    id: ControlId,
    current: u8,
    attenuate_only: bool,
}

impl PanelControl {
    /// Identify a control across owner token rotations. A match does not
    /// authorize an action. Dispatch still compares the entire current id.
    pub fn from_id(id: &ControlId) -> Option<Self> {
        let (_, name) = id.strip.strip_prefix("panel-")?.split_once('-')?;
        KEYS.iter().find_map(|&(key, kind)| (key == name).then_some(kind))
    }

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
            MicLine(i) => Some(u8::from(Input::read(mixer, i)?.line)),
            MicPad(i) => {
                let input = Input::read(mixer, i)?;
                (!input.line).then_some(u8::from(input.pad))
            }
            Link => {
                let a = Input::read(mixer, 0)?;
                let b = Input::read(mixer, 1)?;
                inputs_allow([a, b], Link).then_some(u8::from(a.linked))
            }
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
            MicLine(_) => Control::Preamp("micline".into()),
            MicPad(_) => Control::Preamp("micpad".into()),
            Link => Control::Preamp("link".into()),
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

    fn drag(self, current: u8, value: f64, ceiling: Option<u8>) -> Option<u8> {
        if !(0.0..=1.0).contains(&value) { return None; }
        let level = (value * 192.0).round() as u8;
        match self {
            Level if current <= 148 => Some(level.min(148).min(current + 12)),
            Headphones => {
                // A gesture at or above the current position may never
                // reduce an existing level above the grant ceiling.
                Some(if level < current { level.min(148) }
                     else { level.min(hp_limit(current, ceiling)) })
            }
            Gain(_) => {
                let max = ceiling.unwrap_or(47).min(47);
                if !(10..=max).contains(&current) { return None; }
                Some((tapers::preamp::db_from_tapered(value) as u8)
                    .clamp((current - 1).max(10), (current + 1).min(max)))
            }
            _ => None,
        }
    }
}

fn hp_limit(current: u8, hp_max: Option<u8>) -> u8 {
    current.max(hp_max.unwrap_or(0).min(148).min(current.saturating_add(12)))
}

// A standalone client can connect to either owner. The bench can
// advertise HP alongside MON without granting any input controls.
fn hp_position(focus: &str, desktop: bool, bench_grants: bool, mon: (u8, bool)) -> bool {
    match focus {
        "headphone" => !bench_grants && matches!(mon, (0, true) | (1..=136, false)),
        "monitor" => !desktop && matches!(mon, (0, true) | (136, false)),
        _ => false,
    }
}

impl EngineMixer {
    pub(super) fn runtime_property(&self) -> Option<&str> {
        let property = self.store.property("/devices/0/PanelControls")?;
        if property.extra.get("panel_control")?.as_bool() != Some(true) { return None; }
        property.value.as_ref()?.as_str()
    }

    fn runtime_control(&self, kind: PanelControl) -> Option<RuntimeControl<'_>> {
        let client = self.monitor_client.as_ref()?;
        if client.pending.is_some() || client.failed || client.ended
            || self.desktop.as_ref().is_some_and(|s| {
                client.desktop_session.is_none() || s.control_session() != client.desktop_session
            })
            || client.generation != Some(self.store.connection()?.generation())
            || !matches!(self.panel_value("/TalkbackOn")?, Value::Bool(false))
            || !matches!(self.panel_value("/devices/0/AltMonSelection")?, Value::Number(0.0))
        {
            return None;
        }
        let grant = capability(self.runtime_property()?, kind, self.desktop.is_some())?;
        if client.declined_token.as_deref() == Some(grant.token) { return None; }
        let focus = self.panel_value("/devices/0/FrontPanelFocus")?.as_str()?;
        if kind != Headphones && focus != "monitor" { return None; }
        let inputs = [Input::read(self, 0)?, Input::read(self, 1)?];
        if !inputs_allow(inputs, kind) { return None; }
        let (raw, muted) = self.panel_mon()?;
        if raw > 148 { return None; }
        let parked = raw == 0 && muted;
        let active = Dim.value(self)? + Mono.value(self)?;
        let current = kind.value(self)?;
        let attenuate_only = kind == Level && (active != 0 || (muted && !grant.bench));
        let allowed = match kind {
            Level => raw != 0 || !attenuate_only,
            Mute => active == 0 || !muted,
            Direct(_) => parked && active == 0,
            _ if Direct(0).value(self)? != 0 || Direct(1).value(self)? != 0 => false,
            Dim | Mono if !grant.bench => live_effect_allowed((raw, muted), active, current),
            Headphones => active == 0 && hp_limit(current, grant.hp_max) != 0
                && hp_position(focus, self.desktop.is_some(), grant.bench, (raw, muted)),
            Gain(_) | LowCut(_) | Phase(_) if !grant.bench => {
                let limits = grant.line_max?;
                parked && active == 0 && Headphones.value(self)? == 0
                    && inputs.iter().zip(limits).all(|(input, max)| (10..=max).contains(&input.gain))
                    && !matches!(kind, Gain(i) if limits[i] == 10)
            }
            MicLine(_) | MicPad(_) | Link => parked && active == 0 && grant.bench
                && Headphones.value(self)? == 0,
            _ => parked,
        };
        allowed.then(|| RuntimeControl {
            id: kind.id(grant.token, grant.key, current), current, attenuate_only, grant,
        })
    }

    pub fn panel_monitor_lower_only(&self) -> bool {
        self.runtime_control(Level).is_some_and(|c| {
            c.attenuate_only || Level.drag(c.current, 1.0, None) == Some(c.current)
        })
    }

    /// Highest attainable level for the next adjustment, including the
    /// 6 dB step limit. The physical limit may be higher.
    pub fn panel_hp_raise_limit_db(&self) -> Option<f64> {
        let c = self.runtime_control(Headphones)?;
        let limit = hp_limit(c.current, c.grant.hp_max);
        (limit > c.current).then_some((f64::from(limit) - 192.0) / 2.0)
    }

    pub fn panel_gain_limit(&self, index: usize) -> Option<u8> {
        self.runtime_control(Gain(index))?.grant.ceiling(Gain(index))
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
        let kind = PanelControl::from_id(id)?;
        let RuntimeControl { id: current_id, current, attenuate_only, grant } = self.runtime_control(kind)?;
        if current_id != *id { return None; }
        let command = format!("{} {}", grant.token, grant.key);
        let ceiling = grant.ceiling(kind);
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
                let next = kind.drag(current, *value, ceiling)?;
                *preview = if attenuate_only { next.min(current) } else { next };
                return None;
            }
            Action::GestureEnd(_) if knob => client.drag.take().filter(|(active, _)| active == id)?.1,
            Action::Tap(_) if !knob && client.drag.is_none() => 1 - current,
            _ => return None,
        };
        if value == current || (attenuate_only && value > current) { return None; }
        if kind == Headphones && (value > 148 || value > hp_limit(current, ceiling)) { return None; }
        if let (Gain(_), Some(max)) = (kind, ceiling) {
            if value.abs_diff(current) != 1 || !(10..=max).contains(&value) { return None; }
        }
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
        assert_eq!(capability(&grants, Direct(0), true).unwrap().key, "direct1");
        assert!(capability(&grants, Direct(1), true).is_none());
        for malformed in [" level", "level\n", "level level", "level madeup", "level "] {
            assert!(capability(&format!("{nonce} {malformed}"), Level, false).is_none());
        }
        assert!(capability(&grants[1..], Level, false).is_none());
        assert!(capability(&format!("{grants} hp"), Level, true).is_some());
        assert!(capability(&format!("{grants} hp"), Headphones, false).is_some());
        let effects = format!("{nonce} level mute dim mono");
        assert_eq!(capability(&effects, Dim, true).unwrap().key, "dim");
        assert_eq!(capability(&effects, Mono, true).unwrap().key, "mono");
        assert!(capability(&format!("{effects} hpf1"), Dim, true).is_none());
        assert!(capability(&format!("{effects} hp"), Mono, true).is_some());
    }

    #[test]
    fn headphone_limit_is_metadata_for_an_explicit_grant() {
        let token = "0123456789abcdef0123456789abcdef";
        for desktop in [false, true] {
            for n in 1..=148 {
                let text = format!("{token} hp hpmax{n}");
                assert_eq!(capability(&text, Headphones, desktop),
                    Some(Grant { token, key: "hp", bench: false, hp_max: Some(n), line_max: None }));
            }
            for bad in ["hpmax1", "hp hpmax", "hp hpmax0", "hp hpmax01", "hp hpmax+2",
                        "hp hpmax149", "hp hpmax256", "hp hpmax2 hpmax2", "hpmax1 hp hpmax2",
                        "hp hpmax2.0", "hp hpmax2\n", "hp hpmax3 hp", "hp hpmax3 bad"] {
                assert!(capability(&format!("{token} mute {bad}"), Mute, desktop).is_none());
            }
        }
    }

    #[test]
    fn unmarked_input_grants_are_bench_only_and_never_aliased() {
        let token = "0123456789abcdef0123456789abcdef";
        for (name, kind) in [("gain1", Gain(0)), ("gain2", Gain(1)),
                             ("hpf1", LowCut(0)), ("hpf2", LowCut(1)),
                             ("phase1", Phase(0)), ("phase2", Phase(1)),
                             ("micline1", MicLine(0)), ("micline2", MicLine(1)),
                             ("micpad1", MicPad(0)), ("micpad2", MicPad(1)), ("link", Link)] {
            let grants = format!("{token} level {name}");
            assert_eq!(capability(&grants, kind, false),
                Some(Grant { token, key: name, bench: true, hp_max: None, line_max: None }));
            assert!(capability(&grants, Level, true).is_none());
            assert!(capability(&format!("{grants} {name}"), Level, false).is_none());
        }
    }

    #[test]
    fn line_ceilings_never_grant_implicit_controls_or_bench_privileges() {
        let token = "0123456789abcdef0123456789abcdef";
        for desktop in [false, true] {
            for (key, kind) in [("gain1", Gain(0)), ("gain2", Gain(1)), ("hpf1", LowCut(0)),
                                ("hpf2", LowCut(1)), ("phase1", Phase(0)), ("phase2", Phase(1))] {
                let text = format!("{token} line2max47 level mute direct1 {key} direct2 line1max10");
                let grant = capability(&text, kind, desktop).unwrap();
                assert_eq!(grant, Grant { token, key, bench: false, hp_max: None, line_max: Some([10, 47]) });
                assert_eq!(grant.ceiling(kind), match kind {
                    Gain(0) => Some(10), Gain(1) => Some(47), _ => None,
                });
                for other in [Level, Mute, Direct(0), Direct(1)] {
                    assert!(!capability(&text, other, desktop).unwrap().bench);
                }
                for other in [Gain(0), Gain(1), LowCut(0), LowCut(1), Phase(0), Phase(1), MicLine(0), Link] {
                    if other != kind { assert!(capability(&text, other, desktop).is_none()); }
                }
            }
        }
    }

    #[test]
    fn malformed_line_metadata_invalidates_even_ordinary_keys() {
        let token = "0123456789abcdef0123456789abcdef";
        for desktop in [false, true] {
            for bad in ["line1max11", "line2max34", "line1max11 line2max34 line1max39",
                        "line1max11 line2max34 line2max34", "line1max11 line3max34",
                        "line1max11 line02max34", "line1max11 line2max", "line1max11 line2max09",
                        "line1max9 line2max34", "line1max48 line2max34", "line1max11 line2max034",
                        "line1max+10 line2max34", "line1max11.0 line2max34", "line1max11 line2max34\n"] {
                assert!(capability(&format!("{token} mute gain1 {bad}"), Mute, desktop).is_none(), "{bad}");
            }
            let text = format!("{token} mute direct2 line1max39 line2max41");
            assert!(capability(&text, Mute, desktop).is_none());
            for bad in ["hp", "hpmax10", "hp hpmax10", "dim", "mono", "micline1", "micline2",
                        "micpad1", "micpad2", "link", "phase2"] {
                assert!(capability(&format!("{text} phase2 {bad}"), Mute, desktop).is_none(), "{bad}");
            }
        }
    }

    #[test]
    fn one_mic_at_a_time_or_one_matched_pair() {
        let line = Input { line: true, linked: false, gain: 39, pad: false, low_cut: false, phase: false };
        let mic = Input { line: false, ..line };
        let linked = Input { linked: true, ..line };
        let zero = Input { gain: 0, ..line };
        for &(_, kind) in KEYS {
            assert_eq!(inputs_allow([mic, line], kind), matches!(kind, MicLine(0) | MicPad(0)));
            assert_eq!(inputs_allow([line, mic], kind), matches!(kind, MicLine(1) | MicPad(1)));
            assert_eq!(inputs_allow([linked, linked], kind), kind == Link);
            assert!(!inputs_allow([linked, line], kind));
            assert!(!inputs_allow([mic, mic], kind));
        }
        for i in [0, 1] {
            assert!(inputs_allow([line, line], MicLine(i)));
            assert!(!inputs_allow([line, line], MicPad(i)));
            assert!(!inputs_allow([line, zero], MicLine(i)));
        }
        assert!(inputs_allow([line, line], Link));
        assert!(!inputs_allow([zero, zero], Link));
        for other in [Input { gain: 40, ..line }, Input { pad: true, ..line },
                      Input { low_cut: true, ..line }, Input { phase: true, ..line }] {
            assert!(!inputs_allow([line, other], Link));
            assert!(!inputs_allow([linked, Input { linked: true, ..other }], Link));
        }
    }

    #[test]
    fn headphone_grants_still_require_the_right_focus_and_monitor_state() {
        for raw in 0..=192 {
            for muted in [true, false] {
                let mon = (raw, muted);
                let parked = mon == (0, true);
                let headphone = parked || (!muted && raw > 0 && raw <= 136);
                assert_eq!(hp_position("headphone", true, false, mon), headphone);
                assert_eq!(hp_position("headphone", false, false, mon), headphone);
                assert!(!hp_position("headphone", false, true, mon));
                assert!(!hp_position("monitor", true, false, mon));
                assert!(!hp_position("input1", false, true, mon));
                for bench in [true, false] {
                    assert_eq!(hp_position("monitor", false, bench, mon), parked || mon == (136, false));
                }
            }
        }
    }

    #[test]
    fn headphone_raises_are_bounded_by_both_limits() {
        for current in 0..=192 {
            for max in 1..=148 {
                let top = Headphones.drag(current, 1.0, Some(max)).unwrap();
                assert_eq!(top, current.max(max.min(current + 12)));
                assert_eq!(Headphones.drag(current, current as f64 / 192.0, Some(max)), Some(current));
                assert_eq!(Headphones.drag(current, 0.0, Some(max)), Some(0));
            }
        }
        assert_eq!(Headphones.drag(142, 1.0, Some(192)), Some(148));
    }

    #[test]
    fn stale_pad_grants_invalidate_the_entire_panel_offer() {
        let nonce = "0123456789abcdef0123456789abcdef";
        let bench = format!("{nonce} level mute dim mono hpf1 hpf2 phase1 phase2");
        assert_eq!(capability(&bench, LowCut(0), false).unwrap().key, "hpf1");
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
                assert_eq!(kind.drag(current, position, None), Some(current));
                if matches!(kind, Gain(_)) {
                    let step = 1.0 / f64::from(steps);
                    assert_eq!(kind.drag(current, (position - step).max(0.0), None), Some((current - 1).max(10)));
                    assert_eq!(kind.drag(current, position + step, None), Some((current + 1).min(47)));
                }
                for delta in [1.0 / 3000.0, 1.0 / 300.0, 1.0 / f64::from(steps), 0.1, 1.0] {
                    let down = kind.drag(current, (position - delta).max(0.0), None).unwrap();
                    let up = kind.drag(current, (position + delta).min(1.0), None).unwrap();
                    assert!(down <= current && current <= up, "{kind:?} at {current}");
                    if kind == Headphones { assert_eq!(up, current); }
                }
            }
        }
        let (position, _) = Level.encoder(-80.0);
        assert_eq!(Level.drag(32, position - 1.0 / 300.0, None), Some(31));
        assert_eq!(Level.drag(32, position - 1.0 / 3000.0, None), Some(32));
        assert_eq!(Headphones.drag(192, 191.0 / 192.0, None), Some(148));
    }

    #[test]
    fn line_gain_steps_stop_at_the_advertised_ceiling() {
        for kind in [Gain(0), Gain(1)] {
            for max in 10..=47 {
                for current in 10..=max {
                    let (position, steps) = kind.encoder(f64::from(current));
                    let step = 1.0 / f64::from(steps);
                    let drag = |v| kind.drag(current, v, Some(max));
                    assert_eq!(drag(position), Some(current));
                    assert_eq!(drag(position + step), Some((current + 1).min(max)));
                    assert_eq!(drag((position - step).max(0.0)), Some((current - 1).max(10)));
                    assert_eq!(drag(1.0), Some((current + 1).min(max)));
                    assert_eq!(drag(0.0), Some((current - 1).max(10)));
                }
                assert_eq!(kind.drag(max + 1, 0.0, Some(max)), None);
            }
        }
    }

    #[test]
    fn knob_targets_are_bounded_per_release() {
        assert_eq!(Level.drag(0, 1.0, None), Some(12));
        assert_eq!(Level.drag(140, 1.0, None), Some(148));
        assert_eq!(Level.drag(148, 0.0, None), Some(0));
        assert_eq!(Level.drag(149, 0.0, None), None);
        assert_eq!(Level.drag(148, f64::NAN, None), None);
        assert_eq!(Headphones.drag(130, 1.0, None), Some(130));
        assert_eq!(Headphones.drag(130, 0.0, None), Some(0));
        // The shared preamp taper already rounds to the nearest dB.
        for db in [38.99, 39.01] {
            assert_eq!(Gain(0).drag(39, tapers::preamp::tapered_from_db(db), None), Some(39));
        }
        assert_eq!(Gain(0).drag(20, 1.0, None), Some(21));
        assert_eq!(Gain(1).drag(10, 0.0, None), Some(10));
        assert_eq!(Gain(0).drag(47, 1.0, None), Some(47));
        assert_eq!(Gain(0).drag(48, 0.0, None), None);
    }
}
