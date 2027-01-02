//! Twin MkII local control protocol. The same guard protects the live
//! session and the older single-operation supervisor. No other observer
//! inherits these operation names, encoder limits or physical interlocks.
use super::{Action, Control, ControlId, EngineMixer, OFFER, Offer, PREVIEW_WINDOW, PanelControl};
use ua_engine::tapers::{self, monitor};
use PanelControl::*;

mod outputs;
use outputs::{OutputState, OUTPUT_BACKEND};
pub(super) use outputs::{OutputRequest, boot_ns};
#[cfg(all(feature = "panel-compat", target_os = "linux"))]
pub(super) use outputs::{fresh_dispatch, output_receipt};
mod turn;
pub(super) use turn::Turn;

pub(super) const CONTROLS: &str = "/devices/0/PanelControls";
const HP: PanelControl = Headphones(1);
use crate::panel::GAIN_STEPS;

pub(super) fn parse(message: &str, current: (u8, bool)) -> Option<Offer> {
    let (nonce, values) = message.split_once(' ')?;
    if nonce.len() != 32 || !nonce.bytes().all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c)) {
        return None;
    }
    // The local supervisor offers one exact change. Switching direct
    // monitoring never changes MON and requires mute at minimum.
    let parked = (0, true);
    let (old, target, control, label, input) = match values {
        "direct 1 on" => (parked, parked, Control::DirectMonitor(true), "Input 1 monitor", Some(0)),
        "direct 2 on" => (parked, parked, Control::DirectMonitor(true), "Input 2 monitor", Some(1)),
        "direct 1 off" => (parked, parked, Control::DirectMonitor(false), "Input 1 monitor", Some(0)),
        "direct 2 off" => (parked, parked, Control::DirectMonitor(false), "Input 2 monitor", Some(1)),
        "148 0 136 0" => ((148, false), (136, false), Control::MonitorLevel, "Set MON to −28 dB", None),
        "136 0 136 1" => ((136, false), (136, true), Control::MonitorMute, "Mute MON", None),
        "136 1 136 0" => ((136, true), (136, false), Control::MonitorMute, "Unmute MON", None),
        "136 0 148 0" => ((136, false), (148, false), Control::MonitorLevel, "Restore MON to −22 dB", None),
        _ => return None,
    };
    (current == old).then(|| Offer {
        message: message.to_owned(),
        id: ControlId { strip: format!("panel-{nonce}").into(), control },
        target,
        label,
        input,
        runtime: None,
        preview_from: None,
        desktop3: false,
        outputs: None,
        parked_pad: false,
        phantom_peer: None,
    })
}

const KEYS: &[(&str, PanelControl)] = &[
    ("level", Level), ("mute", Mute), ("direct1", Direct(0)), ("direct2", Direct(1)),
    ("monitor1", InputMonitoring(0)), ("monitor2", InputMonitoring(1)),
    ("imute1", InputMute(0)), ("imute2", InputMute(1)),
    ("hp", HP), ("dim", Dim), ("mono", Mono),
    ("gain1", Gain(0)), ("gain2", Gain(1)),
    ("hpf1", LowCut(0)), ("hpf2", LowCut(1)), ("phase1", Phase(0)), ("phase2", Phase(1)),
    ("micline1", MicLine(0)), ("micline2", MicLine(1)),
    ("phantom1", Phantom(0)), ("phantom2", Phantom(1)),
    ("micpad1", MicPad(0)), ("micpad2", MicPad(1)), ("link", Link),
];

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Policy {
    Desktop,
    Outputs(OutputState),
    Bench,
    Legacy,
}

impl Policy {
    fn continuous(self) -> bool {
        matches!(self, Self::Desktop | Self::Outputs(_))
    }
}

#[derive(Debug, PartialEq, Eq)]
struct Grant<'a> {
    token: &'a str,
    key: &'static str,
    policy: Policy,
    mic_edit: bool,
    parked_pad: bool,
    parked_pair: bool,
    hp_max: Option<u8>,
    line_max: Option<[u8; 2]>,
}

impl Grant<'_> {
    fn target(&self, kind: PanelControl, current: u8, position: f64) -> Option<u8> {
        if !self.policy.continuous() {
            return kind.drag(current, position, self.ceiling(kind));
        }
        Self::desktop_target(kind, current, position)
    }

    fn desktop_target(kind: PanelControl, current: u8, position: f64) -> Option<u8> {
        if !(0.0..=1.0).contains(&position) { return None; }
        match kind {
            Level | HP if current <= monitor::MAX_HW => Some((position * f64::from(monitor::MAX_HW)).round() as u8),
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

    fn ceiling(&self, kind: PanelControl) -> Option<u8> {
        match kind {
            Gain(i) => self.line_max?.get(i).copied(),
            Headphones(_) => self.hp_max,
            _ => None,
        }
    }

    fn allows_inputs(&self, inputs: [Input; 2], kind: PanelControl) -> bool {
        if let Phantom(i) = kind {
            return self.parked_pair && inputs.iter().all(|p| !p.linked && (10..=65).contains(&p.gain))
                && inputs.get(i).is_some_and(|p| !p.line);
        }
        if self.parked_pair && matches!(kind, MicLine(_) | MicPad(_)) {
            if !inputs.iter().all(|i| !i.linked && (10..=47).contains(&i.gain)) { return false; }
            return match kind {
                MicLine(0..=1) => true,
                MicPad(i @ 0..=1) => self.parked_pad && !inputs[i].line,
                _ => false,
            };
        }
        // MIC gain has the same source, gain range and link checks as MIC pad.
        inputs_allow(inputs, match kind {
            Gain(i) if self.mic_edit => MicPad(i),
            _ => kind,
        })
    }

    fn line_position(&self, inputs: [Input; 2], kind: PanelControl, mon: (u8, bool), hp: u8) -> bool {
        let Some(limits) = self.line_max else { return false };
        mon == (0, true) && hp == 0
            && inputs.iter().zip(limits).all(|(input, max)| (10..=max).contains(&input.gain))
            && !matches!(kind, Gain(i) if limits[i] == 10)
    }

    // Called only with MON muted at minimum and both effects off. Clearing
    // a send is always possible here. With a send active the bench drops
    // input keys, but only the bench offers MON level in this position.
    fn direct_allowed(&self, text: &str, desktop: bool, focus: &str, current: u8, hp: Option<u8>) -> bool {
        current == 1 || hp == Some(0) || (!desktop && focus == "monitor" && self.line_max.is_none()
            && capability(text, Level, false).is_some())
    }
}

// A dedicated MIC gain permission and a normal gain share an operation.
// Count them in the same slot so a contradictory offer fails in full.
fn gain_alias(name: &str) -> Option<(&'static str, &'static str, usize)> {
    match name {
        "micgain1" => Some(("micgain1", "gain1", 0)),
        "micgain2" => Some(("micgain2", "gain2", 1)),
        _ => None,
    }
}

fn capability(text: &str, wanted: PanelControl, desktop: bool) -> Option<Grant<'_>> {
    let (token, names) = text.split_once(' ')?;
    if token.len() != 32 || !token.bytes().all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c)) {
        return None;
    }
    // The full-range desktop protocol is explicit. Never infer it from
    // individual control names that an older or supervised owner also uses.
    let (normal, names) = names.strip_prefix("desktop3 ").map_or((false, names), |n| (true, n));
    let (parked_pair, names) = match names.strip_prefix("parked_pair ") {
        Some(rest) if normal => (true, rest),
        _ => (false, names),
    };
    let mut matched = None;
    let mut seen = 0u32;
    let mut link = false;
    let mut mic_line = None;
    let mut mic_pad = None;
    let mut phantom = [false; 2];
    let mut mic_gain = [false; 2];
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
        let alias = gain_alias(name);
        if let Some((_, _, channel)) = alias {
            if !normal { return None; }
            mic_gain[channel] = true;
        }
        let i = KEYS.iter().position(|(key, _)| *key == alias.map_or(name, |a| a.1))?;
        let (key, kind) = KEYS[i];
        match kind {
            Level | Mute | Direct(_) | InputMonitoring(_) | InputMute(_) => (),
            Headphones(_) => hp = true,
            Dim | Mono => effects = true,
            Gain(_) | LowCut(_) | Phase(_) => line_inputs = true,
            MicLine(i) => mic_line = Some(i),
            MicPad(i) => mic_pad = Some(i),
            Phantom(i) if parked_pair => phantom[i] = true,
            Phantom(_) => return None,
            Link => link = true,
        }
        if seen & (1 << i) != 0 { return None; }
        seen |= 1 << i;
        if kind == wanted {
            matched = Some(alias.map_or(key, |a| a.0));
        }
    }
    if hp_max.is_some() && !hp { return None; }
    let bench_inputs = link || mic_line.is_some() || mic_pad.is_some();
    if normal {
        if hp_max.is_some() || limits != [None; 2] { return None; }
        // Dedicated MIC gain keeps its key as the parked relays come and go.
        // With shared gain, PAD still identifies the older full MIC group.
        let mut mic_edit = false;
        let mut parked_pad = false;
        if mic_pad.is_some() || mic_gain.contains(&true) || phantom.contains(&true) {
            if link { return None; }
            let has = |op| KEYS.iter().enumerate().any(|(n, &(_, k))| k == op && seen & (1 << n) != 0);
            for (i, dedicated) in mic_gain.into_iter().enumerate() {
                let edits = [Gain(i), LowCut(i), Phase(i)];
                // Phantom can stand alone, including while ON. A plain gain
                // would bind the same channel to LINE under this protocol.
                if phantom[i] && !dedicated && edits.into_iter().any(has) { return None; }
                if has(MicPad(i)) {
                    if !edits.into_iter().all(has) { return None; }
                    // A physical insert can reserve MIC/LINE alone. Both
                    // generations of guarded PAD require parked outputs.
                    let peer = 1 - i;
                    if parked_pair && !dedicated { return None; }
                    if dedicated && !parked_pair && (has(MicLine(peer)) || mic_gain[peer] || has(MicPad(peer))) {
                        return None;
                    }
                    parked_pad |= dedicated && wanted == MicPad(i);
                } else if dedicated {
                    if has(LowCut(i)) != has(Phase(i)) { return None; }
                } else {
                    continue;
                }
                mic_edit |= wanted == MicPad(i) || edits.contains(&wanted);
            }
        }
        return Some(Grant { token, key: matched?, policy: Policy::Desktop, mic_edit, parked_pad, parked_pair, hp_max, line_max: None });
    }
    // Both ceilings identify a desktop LINE grant, even for a standalone
    // client. Bare input keys retain their original bench semantics.
    let line_max = match limits {
        [None, None] => None,
        // LINE controls require HP at minimum. At that position the owner
        // may also grant a bounded HP raise of at most 12 half-dB steps.
        [Some(a), Some(b)] if line_inputs && !bench_inputs && !effects
            && (!hp || matches!(hp_max, Some(1..=12))) => Some([a, b]),
        _ => return None,
    };
    let bench = bench_inputs || (line_inputs && line_max.is_none());
    if desktop && bench { return None; }
    // Only the three matching keys identify the single-MIC bench mode.
    // A bare bench gain key by itself still requires two LINE inputs.
    let mic_edit = seen.count_ones() == 3 && matches!(wanted,
        Gain(i) if mic_line == Some(i) && mic_pad == Some(i));
    let policy = if bench { Policy::Bench } else { Policy::Legacy };
    Some(Grant { token, key: matched?, policy, mic_edit, parked_pad: false, parked_pair: false, hp_max, line_max })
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

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct Input {
    line: bool,
    linked: bool,
    gain: u8,
    pad: bool,
    low_cut: bool,
    phase: bool,
}

impl Input {
    fn gain(db: f64, max_gain: u8) -> Option<u8> {
        (db == 0.0 || (db.fract() == 0.0 && (10.0..=f64::from(max_gain)).contains(&db))).then_some(db as u8)
    }

    fn read(mixer: &EngineMixer, index: usize, max_gain: u8) -> Option<Self> {
        Self::read_pair_input(mixer, index, max_gain, false)
    }

    fn read_pair_input(mixer: &EngineMixer, index: usize, max_gain: u8, allow_powered: bool) -> Option<Self> {
        let strip = mixer.store.topology().all_inputs.iter().find(|s| s.index == index)?;
        let p = strip.preamp.as_ref()?;
        let flag = |path: String| mixer.panel_flag(&path);
        // The Twin has a single front jack, on input 1.
        if (flag(p.phantom())? && !allow_powered) || (index == 0 && flag(p.hi_z())?) { return None; }
        let line = match mixer.panel_value(&strip.io_type_path())?.as_str()? {
            "Line" => true,
            "Mic" => false,
            _ => return None,
        };
        let gain = Self::gain(mixer.panel_number(&p.gain_db())?, max_gain)?;
        Some(Self { line, gain, linked: flag(strip.stereo())?,
            pad: flag(p.pad())?, low_cut: flag(p.low_cut())?, phase: flag(p.phase())? })
    }
}

fn inputs_allow([a, b]: [Input; 2], kind: PanelControl) -> bool {
    if a.linked != b.linked { return false; }
    let gains = a.gain >= 10 && b.gain >= 10;
    if kind == Link {
        return gains && a.gain <= 65 && a.line && a == b;
    }
    if a.linked { return false; }
    match kind {
        MicLine(i @ 0..=1) => gains && [b, a][i].line,
        MicPad(i @ 0..=1) => gains && ![a, b][i].line && [b, a][i].line,
        MicLine(_) | MicPad(_) | Phantom(_) => false,
        _ => a.line && b.line,
    }
}

// A physical turn after unlink can make the gains independent and
// withdraw Link. Accept a fresh desktop grant without enabling a new edit.
fn desktop_link_confirmed(inputs: [Input; 2], target: u8, used: &str, text: &str) -> bool {
    if !inputs.iter().all(|i| i.line && (10..=65).contains(&i.gain) && u8::from(i.linked) == target) {
        return false;
    }
    let grant = if target == 0 {
        KEYS.iter().find_map(|&(_, kind)| capability(text, kind, true))
    } else {
        if !inputs_allow(inputs, Link) { return false; }
        capability(text, Link, true)
    };
    grant.is_some_and(|g| g.policy == Policy::Desktop && g.token != used)
}

fn phantom_confirmed(offer: &Offer, text: &str, values: [Option<u8>; 2]) -> bool {
    let Some((kind @ Phantom(i @ 0..=1), target)) = offer.runtime else { return false };
    let Some(peer) = offer.phantom_peer else { return false };
    let Some((used, _)) = offer.message.split_once(' ') else { return false };
    values[i] == Some(target) && values[1 - i] == Some(peer)
        && capability(text, kind, true).is_some_and(|g| g.token != used)
}

struct RuntimeControl<'a> {
    grant: Grant<'a>,
    id: ControlId,
    current: u8,
    attenuate_only: bool,
}

impl RuntimeControl<'_> {
    fn offer(self, kind: PanelControl, value: u8, target: (u8, bool)) -> Offer {
        self.offer_at(kind, value, target, None)
    }

    fn offer_at(self, kind: PanelControl, value: u8, mut target: (u8, bool), deadline: Option<i64>) -> Offer {
        match kind {
            Level => target.0 = value,
            Mute => target.1 = value != 0,
            _ => (),
        }
        let token = self.grant.token;
        let key = self.grant.key;
        let (message, outputs) = if let Policy::Outputs(state) = self.grant.policy {
            let deadline = deadline.unwrap_or_else(outputs::deadline);
            let request = OutputRequest::new(state, kind, value, deadline);
            (format!("{token} {key} {} {value} {deadline}", self.current), Some(request))
        } else {
            (format!("{token} {key} {value}"), None)
        };
        Offer {
            message,
            outputs,
            id: self.id,
            target,
            label: "",
            input: None,
            runtime: Some((kind, value)),
            preview_from: kind.knob().then_some(self.current),
            desktop3: self.grant.policy == Policy::Desktop,
            parked_pad: self.grant.parked_pad,
            phantom_peer: None,
        }
    }
}

impl PanelControl {
    fn knob(self) -> bool {
        matches!(self, Level | HP | Gain(_))
    }

    /// Identify a control across owner token rotations. A match does not
    /// authorize an action. Dispatch still compares the entire current id.
    pub fn from_id(id: &ControlId) -> Option<Self> {
        let (_, name) = id.strip.strip_prefix("panel-")?.split_once('-')?;
        if let Some((_, _, channel)) = gain_alias(name) { return Some(Gain(channel)); }
        KEYS.iter().find_map(|&(key, kind)| (key == name).then_some(kind))
    }

    /// An accepted turn keeps its original hit through readbacks. An
    /// unexpected replacement on the same knob ends the active gesture.
    /// A preview made while another knob was busy was never a live edit.
    pub fn replaced_turn(previous: &ControlId, next: &ControlId) -> bool {
        previous != next && !previous.strip.starts_with("panel-~")
            && Self::from_id(previous).is_some_and(|k| k.knob() && Self::from_id(next) == Some(k))
    }

    fn value(self, mixer: &EngineMixer) -> Option<u8> {
        let topology = mixer.store.topology();
        let preamp = |index| topology.all_inputs.iter().find(|s| s.index == index)?.preamp.as_ref();
        let boolean = |path: String| mixer.panel_flag(&path).map(u8::from);
        match self {
            Level => Some(mixer.panel_mon()?.0),
            Mute => Some(u8::from(mixer.panel_mon()?.1)),
            Direct(index) => mixer.panel_input_monitor(index).map(u8::from),
            InputMonitoring(i) | InputMute(i) => {
                let (monitor, muted) = mixer.panel_input_mix(i)?;
                if Direct(i).value(mixer)? != u8::from(monitor && !muted) { return None; }
                Some(u8::from(if self == InputMute(i) { muted } else { monitor }))
            }
            Headphones(number) => {
                monitor::hw_from_db_exact(mixer.panel_number(mixer.panel_headphone_level(number)?)?)
            }
            Dim => boolean(topology.monitor.as_ref()?.dim()),
            Mono => boolean(topology.monitor.as_ref()?.mono()),
            Gain(i) => Input::gain(mixer.panel_number(&preamp(i)?.gain_db())?, 65),
            LowCut(i) => boolean(preamp(i)?.low_cut()),
            Phase(i) => boolean(preamp(i)?.phase()),
            MicLine(i) => Some(u8::from(Input::read(mixer, i, 47)?.line)),
            MicPad(i) => boolean(preamp(i)?.pad()),
            Phantom(i) => boolean(preamp(i)?.phantom()),
            Link => {
                let a = Input::read(mixer, 0, 65)?;
                let b = Input::read(mixer, 1, 65)?;
                inputs_allow([a, b], Link).then_some(u8::from(a.linked))
            }
        }
    }

    fn id(self, grant: &Grant<'_>, focus: &str, current: u8) -> ControlId {
        let control = match self {
            Level | Headphones(_) => Control::MonitorLevel,
            Mute => Control::MonitorMute,
            Direct(_) | InputMonitoring(_) => Control::DirectMonitor(current == 0),
            InputMute(_) => Control::Mute,
            Dim => Control::MonitorDim,
            Mono => Control::MonitorMono,
            Gain(_) => Control::Preamp("preamp_gain".into()),
            LowCut(_) => Control::Preamp("low_cut".into()),
            Phase(_) => Control::Preamp("phase".into()),
            MicLine(_) => Control::Preamp("micline".into()),
            MicPad(_) => Control::Preamp("micpad".into()),
            Phantom(_) => Control::Preamp("phantom".into()),
            Link => Control::Preamp("link".into()),
        };
        // Readbacks and the rotated token can arrive on separate subscriptions.
        // A new physical selection or reading cancels even an in-flight drag
        // whose control is still available under the same token.
        let source = if matches!(grant.policy, Policy::Outputs(_)) { ".outputs" }
            else if grant.mic_edit { ".mic" } else { "" };
        let strip = format!("panel-{}.{focus}.{current}{source}-{}", grant.token, grant.key);
        ControlId { strip: strip.into(), control }
    }

    fn drag(self, current: u8, value: f64, ceiling: Option<u8>) -> Option<u8> {
        if !(0.0..=1.0).contains(&value) { return None; }
        let level = (value * f64::from(monitor::MAX_HW)).round() as u8;
        match self {
            Level if current <= 148 => Some(level.min(148).min(current + 12)),
            Level if current <= monitor::MAX_HW => Some(if level < current { level.min(148) } else { current }),
            HP => {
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

fn valid_focus(focus: &str, policy: Policy, relay: bool) -> bool {
    // The observer resolves preamp selection to one of the two input names.
    match focus {
        "monitor" => true,
        "input1" | "input2" => policy == Policy::Desktop || (!relay && policy == Policy::Legacy),
        "headphone" => !relay && policy != Policy::Bench,
        _ => false,
    }
}

fn hp_position(bench: bool, mon: (u8, bool)) -> bool {
    matches!(mon, (0, true) | (136, false)) || (!bench && matches!(mon, (1..=135, false)))
}

// A Twin owner addresses two encoders by role. Extra levels, conflicting
// labels or a second MON must not silently target the first output.
fn twin_outputs(t: &ua_engine::Topology) -> bool {
    let (Some(mon), [hp]) = (&t.monitor, t.headphones.as_slice()) else { return false };
    let levels = t.reported_outputs.iter().filter(|o| o.level.is_some());
    let matches = |base: &str, mute: bool, role: &str| levels.clone().any(|o|
        o.base == base && o.mute.is_some() == mute && o.io_type.as_deref().is_none_or(|io| io == role)
    );
    levels.clone().count() == 2 && matches(&mon.base, true, "Monitor") && matches(&hp.base, false, "Headphone")
}

impl EngineMixer {
    pub(crate) fn is_twin(&self) -> bool {
        self.str_at("/devices/0/DeviceTypeID") == Some("Apollo Twin MkII")
    }

    pub(super) fn twin_grant(&self, path: &str) -> Option<&str> {
        let property = self.store.property(path)?;
        if property.extra.get("panel_control")?.as_bool() != Some(true) { return None; }
        // A session has exactly one owner, either runtime or supervised.
        if self.store.property(CONTROLS).is_some() && self.store.property(OFFER).is_some() {
            return None;
        }
        // Older owners do not tag the protocol. Require the exact device
        // type and physical topology even for a tagged grant. An unknown
        // tag must never fall back to the legacy protocol.
        let text = property.value.as_ref()?.as_str()?;
        match property.extra.get("panel_backend") {
            Some(id) if id == OUTPUT_BACKEND => {
                if path != CONTROLS || self.desktop.is_some() || !self.panel_only
                    || property.extra.contains_key("panel_mute_only")
                    || !property.meta.readonly || property.meta.ty.as_deref() != Some("string")
                    || (!text.is_empty() && outputs::token(text).is_none())
                {
                    return None;
                }
            }
            Some(id) if id != "twin-mkii-v1" => return None,
            _ => (),
        }
        if !self.store.tree().is_panel(0)
            || !self.is_twin() || self.store.topologies().len() != 1
        {
            return None;
        }
        let t = self.store.topology_for_device(0)?;
        if !twin_outputs(t)
            || !t.all_inputs.iter().filter(|s| s.preamp.is_some()).map(|s| s.index).eq([0, 1])
        {
            return None;
        }
        Some(text)
    }

    pub(super) fn runtime_property(&self) -> Option<&str> {
        self.twin_grant(CONTROLS)
    }

    /// With a local read-only connection, a lit mute is status, not an
    /// invitation to unmute. Preserve the label during a turn's short echo.
    pub fn panel_mute_status_only(&self, available: bool) -> bool {
        if self.local_panel.is_some() || self.output_backend() {
            return !available;
        }
        self.tagged_runtime().is_some() && self.store.property(CONTROLS)
            .and_then(|p| p.extra.get("panel_mute_only")?.as_bool()) == Some(true)
    }

    fn tagged_runtime(&self) -> Option<&str> {
        if self.store.property(CONTROLS)?.extra.get("panel_backend")? != "twin-mkii-v1" { return None; }
        self.runtime_property()
    }

    fn runtime_control(&self, kind: PanelControl) -> Option<RuntimeControl<'_>> {
        let client = self.monitor_client.as_ref()?;
        if client.failed || client.ended
            || self.desktop.as_ref().is_some_and(|s| {
                client.desktop_session.is_none() || s.control_session() != client.desktop_session
            })
            || client.generation != Some(self.store.connection()?.generation())
        {
            return None;
        }
        let mut text = self.runtime_property()?;
        if self.output_backend() {
            if client.pending.is_some() { return None; }
            let control = self.output_control(kind, text)?;
            if client.consumed.as_ref().is_some_and(|(token, _)| token == control.grant.token) {
                return None;
            }
            return Some(control);
        }
        if let Some(p) = &client.pending {
            let previous = p.preview_grant.as_deref()?;
            if !kind.knob() || kind == p.offer.runtime?.0 || p.start.elapsed() >= PREVIEW_WINDOW {
                return None;
            }
            if text.is_empty() { text = previous; }
        }
        let grant = capability(text, kind, self.desktop.is_some())?;
        if client.pending.is_some() && grant.policy != Policy::Desktop { return None; }
        if client.consumed.as_ref().is_some_and(|(token, _)| token == grant.token) { return None; }
        let focus = self.panel_value("/devices/0/FrontPanelFocus")?.as_str()?;
        // Desktop relays on PREAMP require an explicit offer from the owner.
        // Keep the parked MON checks below and MON-only bench controls.
        let bench = grant.policy == Policy::Bench;
        let relay = matches!(kind, MicLine(_) | Phantom(_)) || grant.parked_pad;
        if !valid_focus(focus, grant.policy, relay && !grant.parked_pair) { return None; }
        let current = kind.value(self)?;
        let prop = self.store.property(CONTROLS)?;
        if let Some(marker) = prop.extra.get("panel_mute_only") {
            // The native duplex observer only offers a rising MON mute edge.
            // Never interpret that grant as a toggle or an older bench grant.
            if marker.as_bool() != Some(true) || !prop.meta.readonly
                || prop.meta.ty.as_deref() != Some("string") || self.desktop.is_some()
                || kind != Mute || current != 0 || self.tagged_runtime()?.split_once(' ')?.1 != "mute"
                || self.panel_flag("/TalkbackOn")? || self.panel_number("/devices/0/AltMonSelection")? != 0.0
            {
                return None;
            }
            for i in 0..2 {
                if Input::read(self, i, 65)?.linked || self.panel_input_monitor(i)? { return None; }
            }
            return Some(RuntimeControl { id: kind.id(&grant, focus, current), current,
                attenuate_only: false, grant });
        }
        if (grant.policy == Policy::Desktop && !relay) || matches!(kind, InputMonitoring(_) | InputMute(_)) {
            if let Gain(i) | LowCut(i) | Phase(i) | MicPad(i) = kind {
                // Source and grants arrive on different subscriptions. Never
                // apply a gesture for the previous source to the new one.
                let inputs = &self.store.topology().all_inputs;
                let strip = inputs.iter().find(|s| s.index == i)?;
                let pre = strip.preamp.as_ref()?;
                let clear = |path: String| self.panel_flag(&path) == Some(false);
                let source = if grant.mic_edit { "Mic" } else { "Line" };
                if self.panel_value(&strip.io_type_path())?.as_str()? != source
                    || (i == 0 && !clear(pre.hi_z()))
                    || (grant.mic_edit && (!clear(pre.phantom()) || Gain(i).value(self)? < 10))
                    || (0..2).any(|n| !inputs.iter().find(|s| s.index == n).is_some_and(|s| clear(s.stereo())))
                {
                    return None;
                }
            }
            let mut id = kind.id(&grant, focus, current);
            if client.pending.is_some() {
                // This hit is for motion only. It can never equal a wire grant.
                id.strip = id.strip.replacen("panel-", "panel-~", 1).into();
            }
            return (!bench).then_some(RuntimeControl { id, current, attenuate_only: false, grant });
        }
        if matches!(kind, Gain(_)) && !(10..=47).contains(&current) { return None; }
        if self.panel_flag("/TalkbackOn") != Some(false)
            || self.panel_number("/devices/0/AltMonSelection") != Some(0.0)
        {
            return None;
        }
        // A powered MIC must still accept an explicit OFF. Only a tagged
        // owner's phantom grant can bypass the usual two-input OFF guard.
        let phantom = matches!(kind, Phantom(_));
        if phantom { self.tagged_runtime()?; }
        let read = |i| Input::read_pair_input(self, i, if phantom { 65 } else { 47 }, phantom);
        let inputs = [read(0)?, read(1)?];
        if !grant.allows_inputs(inputs, kind) { return None; }
        let (raw, muted) = self.panel_mon()?;
        let parked = raw == 0 && muted;
        let active = Dim.value(self)? + Mono.value(self)?;
        let attenuate_only = kind == Level && (raw > 148 || active != 0 || (muted && !bench));
        let allowed = match kind {
            _ if raw > 148 => !bench && (kind == Level || (kind == Mute && !muted)),
            Level => raw != 0 || !attenuate_only,
            Mute => active == 0 || !muted,
            Direct(_) => parked && active == 0
                && grant.direct_allowed(text, self.desktop.is_some(), focus, current, HP.value(self)),
            _ if Direct(0).value(self)? != 0 || Direct(1).value(self)? != 0 => false,
            Dim | Mono if !bench => live_effect_allowed((raw, muted), active, current),
            HP => active == 0 && hp_limit(current, grant.hp_max) != 0
                && hp_position(bench, (raw, muted))
                && (grant.line_max.is_none() || grant.line_position(inputs, kind, (raw, muted), current)),
            Gain(_) | LowCut(_) | Phase(_) if !bench => {
                active == 0 && grant.line_position(inputs, kind, (raw, muted), HP.value(self)?)
            }
            Phantom(_) => parked && active == 0 && HP.value(self).is_some(),
            Gain(_) if grant.mic_edit => parked && active == 0 && HP.value(self)? == 0,
            MicLine(_) | MicPad(_) | Link => parked && active == 0 && (bench || relay)
                && (HP.value(self)? == 0 || grant.parked_pair),
            _ => parked,
        };
        allowed.then(|| RuntimeControl {
            id: kind.id(&grant, focus, current), current, attenuate_only, grant,
        })
    }

    pub fn panel_control(&self, kind: PanelControl) -> Option<ControlId> {
        // Keep a wheel burst on its original coordinates even as the owner
        // rotates the wire token. Sending always requires runtime_control().
        if let Some(turn) = self.turn_for(kind).filter(|t| !t.released) {
            return Some(turn.id.clone());
        }
        self.runtime_control(kind).map(|control| control.id)
    }

    /// Explain an absent desktop control from confirmed readings only. Meeting
    /// the visible conditions cannot establish driver support or grant a write.
    pub fn panel_preamp_hint(&self, kind: PanelControl) -> Option<String> {
        if let Phantom(_) = kind {
            if self.panel_control(kind).is_some() { return None; }
            if self.tagged_runtime().is_some_and(|text| text.contains(" desktop3 parked_pair ")) {
                return Some("48V · Read only in Console now. Use the front panel or check MIC, muted MON at minimum, sends off and empty input FX.".into());
            }
            return Some("Stored MIC 48V setting · Read only in Console. Check the front panel. Voltage is not measured.".into());
        }
        let control = match kind {
            MicLine(0..=1) => "MIC/LINE",
            MicPad(0..=1) => "PAD",
            Link => "Stereo link",
            _ => return None,
        };
        if self.panel_control(kind).is_some() { return None; }
        let fallback = || format!("{control} unavailable in this session. Check the Apollo front panel.");
        if self.panel_change_pending() { return Some("Waiting for the previous change…".into()); }
        if !self.panel_controls_ready() || !self.runtime_property()?.contains(" desktop3 ") {
            return Some(fallback());
        }
        Some(self.preamp_requirement(kind).map_or_else(fallback, |msg| format!("{control} · {msg}")))
    }

    fn preamp_requirement(&self, kind: PanelControl) -> Option<String> {
        let pair = capability(self.runtime_property()?, Level, true).is_some_and(|g| g.parked_pair);
        let inputs = &self.store.topology().all_inputs;
        let strip = |i| inputs.iter().find(|s| s.index == i);
        if self.panel_flag(&strip(0)?.preamp.as_ref()?.hi_z())? {
            return Some("Hi-Z is active. Use the rear inputs.".into());
        }
        for i in 0..2 {
            let s = strip(i)?;
            if self.panel_flag(&s.preamp.as_ref()?.phantom())? {
                return Some(format!("Input {} has MIC 48V stored as ON. Check the Apollo front panel.", i + 1));
            }
            if kind != Link && self.panel_flag(&s.stereo())? {
                return Some("Unlink the stereo pair first.".into());
            }
            // The owner can rebind a confirmed chain during MIC/LINE.
            // Only LINK unconditionally requires both inputs to be empty.
            if kind == Link && self.desktop()?.input_fx(i).is_some_and(|fx| fx.active.is_some()) {
                return Some(format!("Remove the insert chain on input {} first.", i + 1));
            }
        }
        let [a, b] = [Input::read(self, 0, 65)?, Input::read(self, 1, 65)?];
        if let MicPad(i) = kind && [a, b][i].line {
            return Some(format!("Select MIC on input {} first.", i + 1));
        }
        for (i, input) in [a, b].into_iter().enumerate() {
            let target = kind == MicLine(i) || kind == MicPad(i);
            if !target && !input.line && (!pair || kind == Link) {
                return Some(format!("Input {} is on MIC. Select LINE there first.", i + 1));
            }
            let max = if kind == Link { 65 } else { 47 };
            if !(10..=max).contains(&input.gain) {
                return Some(format!("Input {} gain is {} dB. Set it to 10–{max} dB.", i + 1, input.gain));
            }
        }
        if kind == Link {
            let field = if a.gain != b.gain { "gain" } else if a.pad != b.pad { "PAD" }
                else if a.low_cut != b.low_cut { "Low cut" } else if a.phase != b.phase { "polarity" }
                else { return None };
            return Some(format!("Match {field} on both LINE inputs."));
        }
        if self.panel_mon()? != (0, true) {
            return Some("Mute MON and set it to minimum (−96 dB).".into());
        }
        let hp = HP.value(self)?;
        let focus = self.panel_value("/devices/0/FrontPanelFocus")?.as_str()?;
        if !pair && hp != 0 {
            let select = if focus == "headphone" { " Then select MON on the Apollo." } else { "" };
            return Some(format!("Lower HP from {} dB to minimum (−96 dB).{select}", monitor::db_from_hw(hp)));
        }
        if !pair && focus == "headphone" { return Some("HP is selected. Select MON on the Apollo.".into()); }
        for i in 0..2 {
            if self.panel_input_monitor(i)? {
                return Some(format!("Turn off monitoring on input {} first.", i + 1));
            }
        }
        if Dim.value(self)? != 0 || Mono.value(self)? != 0 { return Some("Turn off DIM and MONO.".into()); }
        if self.panel_number("/devices/0/AltMonSelection")? != 0.0 { return Some("Turn off ALT.".into()); }
        if self.panel_flag("/TalkbackOn")? { return Some("Turn off talkback.".into()); }
        if !pair && focus != "monitor" { return Some("Try selecting MON on the Apollo.".into()); }
        None
    }

    pub(super) fn available_controls(&self) -> Vec<PanelControl> {
        KEYS.iter().filter_map(|&(_, kind)| self.panel_control(kind).map(|_| kind)).collect()
    }

    pub(super) fn has_runtime_control(&self) -> bool {
        KEYS.iter().any(|(_, kind)| self.runtime_control(*kind).is_some())
    }

    pub(super) fn current_drag(&self, id: &ControlId) -> bool {
        PanelControl::from_id(id).is_some_and(|kind| kind.knob() && self.panel_control(kind).as_ref() == Some(id))
    }

    pub(crate) fn cancel_panel_preview(&mut self) {
        if let Some(client) = &mut self.monitor_client { client.drag = None; }
    }

    pub fn cancel_panel_drag(&mut self) -> bool {
        self.monitor_client.as_mut().is_some_and(|client| {
            let dragged = client.drag.take().is_some();
            client.turn.take().is_some() || dragged
        })
    }

    pub(super) fn desktop_turning(&self, kind: PanelControl) -> bool {
        if let Some(turn) = self.turn_for(kind) {
            return !turn.released && turn.goal != turn.origin;
        }
        self.monitor_client.as_ref().and_then(|c| c.drag.as_ref()).is_some_and(|(id, value)| {
            PanelControl::from_id(id) == Some(kind) && Some(*value) != kind.value(self)
        })
    }

    /// Paint a gesture through release until hardware moves. The preview
    /// never becomes the source for hit testing, new commands or receipts.
    pub(super) fn desktop_preview(&self, kind: PanelControl) -> Option<f64> {
        let client = self.monitor_client.as_ref()?;
        let value = if let Some(turn) = self.turn_for(kind) {
            turn.goal
        } else if let Some((id, value)) = client.drag.as_ref().filter(|(id, _)| PanelControl::from_id(id) == Some(kind)) {
            if self.panel_control(kind)? != *id { return None; }
            *value
        } else {
            let offer = &client.pending.as_ref()?.offer;
            let (edited, target) = offer.runtime?;
            if edited != kind || offer.outputs.as_ref().is_some_and(|o| o.conflict) { return None; }
            let live = kind.value(self)?;
            if live != offer.preview_from? && live != target { return None; }
            target
        };
        Some(if matches!(kind, Gain(_)) { f64::from(value) } else { monitor::db_from_hw(value) })
    }

    pub(super) fn runtime_confirmed(&self, offer: &Offer) -> bool {
        let Some((kind, target)) = offer.runtime else { return true };
        if matches!(kind, Phantom(_)) {
            return self.tagged_runtime().is_some_and(|text|
                phantom_confirmed(offer, text, [Phantom(0).value(self), Phantom(1).value(self)]));
        }
        if offer.desktop3 && kind == Link {
            let Some((used, _)) = offer.message.split_once(' ') else { return false };
            let Some(text) = self.runtime_property() else { return false };
            let Some(a) = Input::read(self, 0, 65) else { return false };
            let Some(b) = Input::read(self, 1, 65) else { return false };
            return desktop_link_confirmed([a, b], target, used, text);
        }
        let Some(value) = kind.value(self) else { return false };
        if value == target { return true; }
        // The owner confirms readback before replying. By the time the
        // reply arrives a physical operator may already have moved again.
        // Require a fresh grant and keep showing the actual hardware value.
        if !offer.physical_control() { return false; }
        let Some((used, _)) = offer.message.split_once(' ') else { return false };
        self.runtime_property().and_then(|text| capability(text, kind, true))
            .is_some_and(|grant| grant.policy == Policy::Desktop && grant.token != used)
    }

    pub(super) fn runtime_offer(&mut self, action: &Action) -> Option<Offer> {
        let id = action.id();
        let kind = PanelControl::from_id(id)?;
        if matches!(action, Action::GestureBegin(_)) && kind.knob() {
            // A wheel retarget replaces a held gesture without an End,
            // even if the new hit expired before dispatch. Preserve a
            // released final position while previewing a different knob.
            let client = self.monitor_client.as_mut()?;
            client.turn.take_if(|t| !t.released);
            client.drag = None;
        }
        let drag = if matches!(action, Action::GestureEnd(_)) {
            self.monitor_client.as_mut()?.drag.take()
        } else { None };
        let control = self.runtime_control(kind)?;
        if control.id != *id { return None; }
        let current = control.current;
        let policy = control.grant.policy;
        let client = self.monitor_client.as_ref()?;
        let knob = kind.knob();
        let value = match action {
            Action::GestureBegin(_) if knob && policy.continuous()
                && client.pending.is_none() && client.turn.is_none() => {
                let focus = self.panel_value("/devices/0/FrontPanelFocus")?.as_str()?;
                let turn = Turn::new(kind, control, focus);
                self.monitor_client.as_mut()?.turn = Some(turn);
                return None;
            }
            Action::GestureBegin(_) if knob => {
                self.monitor_client.as_mut()?.drag = Some((id.clone(), current));
                return None;
            }
            Action::Set(_, position) if knob => {
                let next = control.grant.target(kind, current, *position)?;
                let value = if control.attenuate_only { next.min(current) } else { next };
                let (_, preview) = self.monitor_client.as_mut()?.drag.as_mut().filter(|(active, _)| active == id)?;
                *preview = value;
                return None;
            }
            Action::GestureEnd(_) if knob => drag.filter(|(active, _)| active == id)?.1,
            Action::Tap(_) if !knob && client.drag.is_none() => 1 - current,
            _ => return None,
        };
        if client.pending.is_some() || client.turn.is_some() || value == current
            || (control.attenuate_only && value > current) { return None; }
        if !policy.continuous() {
            let ceiling = control.grant.ceiling(kind);
            if kind == HP && (value > 148 || value > hp_limit(current, ceiling)) { return None; }
            if let Gain(_) = kind {
                if value.abs_diff(current) != 1 || !(10..=ceiling.unwrap_or(47)).contains(&value) { return None; }
            }
        }
        let mut offer = control.offer(kind, value, self.panel_mon()?);
        if let Phantom(i) = kind { offer.phantom_peer = Some(Phantom(1 - i).value(self)?); }
        Some(offer)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn normal_panel_uses_only_explicit_desktop_grants() {
        let nonce = "0123456789abcdef0123456789abcdef";
        let names = "level mute hp dim mono direct2 gain1 hpf1 phase1 monitor1 imute1 link";
        let text = format!("{nonce} desktop3 {names}");
        for desktop in [false, true] {
            for &(key, kind) in KEYS {
                let allowed = names.split(' ').any(|name| name == key);
                assert_eq!(capability(&text, kind, desktop).is_some(), allowed, "{kind:?}");
            }
            let sources = format!("{text} micline2 micline1");
            for i in [0, 1] {
                assert_eq!(capability(&sources, MicLine(i), desktop).unwrap().policy, Policy::Desktop);
            }
            assert!(capability(&format!("{sources} micline1"), MicLine(0), desktop).is_none());
            for bad in ["hpmax148", "line1max47 line2max47", "level", "link", "micpad2", "desktop3"] {
                assert!(capability(&format!("{text} {bad}"), Level, desktop).is_none());
            }
            for kind in [Level, HP] {
                let grant = capability(&text, kind, desktop).unwrap();
                for current in [0, 118, 148, 156, 192] {
                    for end in 0..=192 {
                        assert_eq!(grant.target(kind, current, f64::from(end) / 192.0), Some(end));
                    }
                }
                for bad in [f64::NAN, -0.01, 1.01] {
                    assert_eq!(grant.target(kind, 10, bad), None);
                }
            }
            let gain = capability(&text, Gain(0), desktop).unwrap();
            for db in 10..=65 {
                let pos = tapers::preamp::tapered_from_db(f64::from(db));
                assert_eq!(gain.target(Gain(0), 39, pos), Some(db));
            }
        }
    }

    #[test]
    fn desktop_mic_switches_require_the_pair_and_keep_the_source() {
        let token = "0123456789abcdef0123456789abcdef";
        for i in [0, 1] {
            let n = i + 1;
            let other = 2 - i;
            let text = format!("{token} desktop3 phase{n} micgain{n} hpf{n} hpf{other} phase{other}");
            for kind in [Gain(i), LowCut(i), Phase(i)] {
                let grant = capability(&text, kind, true).unwrap();
                assert!(grant.mic_edit);
                assert_eq!(PanelControl::from_id(&kind.id(&grant, "headphone", 0)), Some(kind));
            }
            for kind in [LowCut(1 - i), Phase(1 - i)] {
                assert!(!capability(&text, kind, true).unwrap().mic_edit);
            }
            for kind in [MicPad(i), MicLine(i), Link] {
                assert!(capability(&text, kind, true).is_none());
            }
            for bad in [format!("micpad{other}"), format!("gain{n}"), "link".into()] {
                assert!(capability(&format!("{text} {bad}"), Phase(i), true).is_none());
            }
        }
    }

    #[test]
    fn a_new_grant_cannot_confirm_a_different_guarded_pad_value() {
        for i in [0, 1] {
            let n = i + 1;
            let kind = MicPad(i);
            for (key, parked) in [("micgain", true), ("gain", false)] {
                let text = format!("0123456789abcdef0123456789abcdef desktop3 {key}{n} hpf{n} phase{n} micpad{n} micline{n}");
                let grant = capability(&text, kind, true).unwrap();
                let id = kind.id(&grant, "monitor", 0);
                let control = RuntimeControl { grant, id, current: 0, attenuate_only: false };
                let offer = control.offer(kind, 1, (0, true));
                assert_eq!(offer.physical_control(), !parked);
            }
        }
    }

    #[test]
    fn desktop_mic_gain_keeps_its_wire_key_when_parked_relays_drop() {
        let token = "0123456789abcdef0123456789abcdef";
        for i in [0, 1] {
            let n = i + 1;
            let live = format!("{token} desktop3 micgain{n} hpf{n} phase{n}");
            let parked = format!("{live} micpad{n} micline{n}");
            let pad = capability(&parked, MicPad(i), true).unwrap();
            assert!(pad.mic_edit && pad.parked_pad);
            assert!(capability(&parked, MicLine(i), true).is_some());
            for kind in [MicPad(i), MicLine(i)] {
                assert!(capability(&live, kind, true).is_none());
                let grant = capability(&parked, kind, true).unwrap();
                // A selection change after rendering expires the hit target.
                assert_ne!(kind.id(&grant, "input1", 0), kind.id(&grant, "input2", 0));
                assert_ne!(kind.id(&grant, "input1", 0), kind.id(&grant, "monitor", 0));
            }
            for kind in [Gain(i), LowCut(i), Phase(i)] {
                let grant = capability(&parked, kind, true).unwrap();
                assert!(grant.mic_edit && !grant.parked_pad);
                assert_eq!(grant, capability(&live, kind, true).unwrap());
            }
            let gain = Gain(i);
            for (text, current, next) in [(&parked, 47, 48), (&live, 48, 49)] {
                let grant = capability(text, gain, true).unwrap();
                assert_eq!(grant.key, format!("micgain{n}"));
                assert_eq!(grant.target(gain, current, gain.encoder(f64::from(next)).0), Some(next));
            }
        }
    }

    #[test]
    fn phantom_confirmation_requires_fresh_matching_grant_and_unchanged_peer() {
        let token = "0123456789abcdef0123456789abcdef";
        for i in [0, 1] {
            let kind = Phantom(i);
            let peer = 2 - i;
            let line = format!("gain{peer} hpf{peer} phase{peer}");
            let text = format!("{token} desktop3 parked_pair level phantom{} {line}", i + 1);
            for edit in [Gain(1 - i), LowCut(1 - i), Phase(1 - i)] {
                assert!(!capability(&text, edit, true).unwrap().mic_edit);
            }
            let fresh = text.replace(token, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa");
            for target in [0, 1] {
                let grant = capability(&text, kind, true).unwrap();
                let id = kind.id(&grant, "monitor", 1 - target);
                let control = RuntimeControl { grant, id, current: 1 - target, attenuate_only: false };
                let mut offer = control.offer(kind, target, (0, true));
                offer.phantom_peer = Some(1);
                let mut values = [Some(1); 2];
                values[i] = Some(target);
                assert!(phantom_confirmed(&offer, &fresh, values));
                assert!(!phantom_confirmed(&offer, &text, values));
                assert!(!phantom_confirmed(&offer, &fresh.replace(&format!("phantom{}", i + 1), "mute"), values));
                assert!(!phantom_confirmed(&offer, &fresh.replace("parked_pair ", ""), values));
                for index in 0..2 {
                    let mut changed = values;
                    changed[index] = Some(1 - values[index].unwrap());
                    assert!(!phantom_confirmed(&offer, &fresh, changed));
                    changed[index] = None;
                    assert!(!phantom_confirmed(&offer, &fresh, changed));
                }
            }
        }
    }

    #[test]
    fn phantom_requires_an_explicit_parked_pair_mic_grant() {
        let token = "0123456789abcdef0123456789abcdef";
        let base = format!("{token} desktop3 parked_pair");
        let mic = Input { line: false, linked: false, gain: 65, pad: false, low_cut: false, phase: false };
        let line = Input { line: true, ..mic };
        for i in [0, 1] {
            let n = i + 1;
            let key = format!("phantom{n}");
            let kind = Phantom(i);
            let standalone = format!("{base} {key}");
            let grant = capability(&standalone, kind, true).unwrap();
            assert!(grant.allows_inputs([mic, mic], kind));
            for bad in [line, Input { gain: 0, ..mic }, Input { gain: 66, ..mic }, Input { linked: true, ..mic }] {
                let mut inputs = [mic, mic];
                inputs[i] = bad;
                assert!(!grant.allows_inputs(inputs, kind));
                inputs.swap(0, 1);
                assert_eq!(grant.allows_inputs(inputs, kind), bad == line);
            }
            for other in [Phantom(1-i), MicLine(i), MicPad(i), Gain(i), LowCut(i), Phase(i)] {
                assert!(capability(&standalone, other, true).is_none());
            }
            let full = format!("{standalone} phantom{} micgain{n} hpf{n} phase{n} micpad{n}", 2-i);
            assert!(capability(&full, Phantom(1-i), true).is_some());
            assert!(capability(&full, MicPad(i), true).unwrap().parked_pad);
            for bad in [format!("{token} level {key}"), format!("{token} desktop3 level {key}"),
                        format!("{base} level 48v{n}"), format!("{standalone} level {key}"),
                        format!("{standalone} level gain{n}"), format!("{standalone} level link")] {
                for desktop in [false, true] {
                    assert!(capability(&bad, Level, desktop).is_none(), "{bad}");
                }
            }
            for current in [0, 1] {
                let grant = capability(&standalone, kind, true).unwrap();
                let id = kind.id(&grant, "headphone", current);
                assert_eq!(PanelControl::from_id(&id), Some(kind));
                assert_ne!(id, kind.id(&grant, "headphone", 1-current));
                let fresh = standalone.replace(token, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa");
                assert_ne!(id, kind.id(&capability(&fresh, kind, true).unwrap(), "headphone", current));
                let control = RuntimeControl { grant, id, current, attenuate_only: false };
                let offer = control.offer(kind, 1-current, (0, true));
                assert_eq!(offer.message, format!("{token} {key} {}", 1-current));
                assert!(!offer.physical_control());
                assert!(offer.preview_from.is_none());
            }
        }
    }

    #[test]
    fn desktop_dedicated_mic_pad_keeps_its_guards_when_an_insert_owns_the_source() {
        for i in [0, 1] {
            let n = i + 1;
            let base = format!("0123456789abcdef0123456789abcdef desktop3 mute micgain{n} micpad{n}");
            let pad_only = format!("{base} hpf{n} phase{n}");
            let pad = capability(&pad_only, MicPad(i), true).unwrap();
            assert!(pad.parked_pad && pad.mic_edit);
            assert!(capability(&pad_only, MicLine(i), true).is_none());
            assert!(capability(&pad_only, Mute, true).is_some());
            for kind in [Gain(i), LowCut(i), Phase(i)] {
                let grant = capability(&pad_only, kind, true).unwrap();
                assert!(grant.mic_edit && !grant.parked_pad);
            }
            for extra in [
                format!("micline{n}"), format!("hpf{n} micline{n}"), format!("phase{n} micline{n}"),
                format!("hpf{n} phase{n} micline{}", 2 - i), format!("hpf{n} phase{n} micline{n} link"),
                format!("hpf{n} phase{n} micgain{}", 2 - i),
                format!("hpf{n} phase{n} gain{0} hpf{0} phase{0} micpad{0}", 2 - i),
                format!("hpf{n} phase{n} micline{n} gain{n}"), format!("hpf{n} phase{n} micline{n} micpad{n}"),
            ] {
                assert!(capability(&format!("{base} {extra}"), Mute, true).is_none(), "{extra}");
            }
        }
    }

    #[test]
    fn desktop_gain_only_never_grants_a_relay_or_mixed_source() {
        let token = "0123456789abcdef0123456789abcdef";
        for (i, alias) in ["micgain1", "micgain2"].into_iter().enumerate() {
            let other = 2 - i;
            let msg = format!("{token} desktop3 level {alias} gain{other} hpf{other} phase{other}");
            let mic = capability(&msg, Gain(i), true).unwrap();
            assert!(mic.mic_edit && mic.key == alias);
            let id = Gain(i).id(&mic, "monitor", 38);
            assert_eq!(PanelControl::from_id(&id), Some(Gain(i)));
            assert!(!capability(&msg, Gain(1 - i), true).unwrap().mic_edit);
            for kind in [LowCut(i), Phase(i), MicPad(i), MicLine(i)] {
                assert!(capability(&msg, kind, true).is_none());
            }
            for conflict in ["gain", "hpf", "phase", "micpad", "micgain"] {
                assert!(capability(&format!("{msg} {conflict}{}", i + 1), Level, true).is_none());
            }
            assert!(capability(&format!("{token} level {alias}"), Level, false).is_none());
        }
    }

    #[test]
    #[cfg(all(feature = "panel-compat", target_os = "linux"))]
    fn a_wheel_retarget_drops_a_held_turn_even_if_the_new_hit_has_expired() {
        let mut mixer = EngineMixer::new(ua_engine::Store::new());
        mixer.panel_only = true;
        let mut mixer = mixer.with_monitor_socket(Some("/unused".into()));
        for released in [false, true] {
            let text = "0123456789abcdef0123456789abcdef desktop3 hp level";
            let grant = capability(text, Level, true).unwrap();
            let id = Level.id(&grant, "monitor", 126);
            let control = RuntimeControl { current: 126, attenuate_only: false, grant, id: id.clone() };
            let client = mixer.monitor_client.as_mut().unwrap();
            client.turn = Some(Turn::new(Level, control, "monitor"));
            assert!(mixer.update_turn(&Action::Set(id.clone(), 0.5)));
            if released { assert!(mixer.update_turn(&Action::GestureEnd(id))); }
            let hp = HP.id(&capability(text, HP, true).unwrap(), "monitor", 0);
            assert!(mixer.runtime_offer(&Action::GestureBegin(hp)).is_none());
            mixer.cancel_panel_preview();
            assert_eq!(mixer.turn_for(Level).is_some(), released);
            assert_eq!(mixer.cancel_panel_drag(), released);
        }
    }

    #[test]
    fn desktop_mic_strip_grants_are_complete_and_scoped_to_their_source() {
        let base = "0123456789abcdef0123456789abcdef desktop3 mute gain1 hpf1 phase1 gain2 hpf2 phase2";
        for (marker, mic) in [("", [false, false]), (" micpad1", [true, false]),
                              (" micpad2", [false, true]), (" micpad1 micpad2", [true, true])] {
            let text = format!("{base}{marker}");
            assert!(!capability(&text, Mute, true).unwrap().mic_edit);
            for (i, active) in mic.into_iter().enumerate() {
                assert_eq!(capability(&text, MicPad(i), true).map(|g| g.parked_pad), active.then_some(false));
                for k in [Gain(i), LowCut(i), Phase(i)] {
                    let grant = capability(&text, k, true).unwrap();
                    assert_eq!(grant.mic_edit, active);
                    let line = capability(base, k, true).unwrap();
                    assert_eq!(k.id(&grant, "monitor", 30) != k.id(&line, "monitor", 30), active);
                    if active {
                        let partial = text.replace(&format!(" {}", grant.key), "");
                        assert!(capability(&partial, Mute, true).is_none());
                    }
                }
            }
        }
    }

    #[test]
    fn backend_tag_or_legacy_grant_requires_the_exact_device_and_wiring() {
        use ua_engine::{Json, Property, Snapshot, Store, Tree, Value};
        let mixer = |tree| EngineMixer::new(Store::from_snapshot(Snapshot::new(tree, Default::default())));
        let report = |value| {
            let mut p = Property::with_value(value);
            p.extra.insert("panel_readback".into(), true.into());
            p
        };
        let level = report((-96.0).into());
        let mute = report(true.into());
        let mut tree = Tree::new();
        tree.set_value("/devices/0/PanelReadOnly", true.into());
        tree.set_value("/devices/0/DeviceTypeID", "Apollo Twin MkII".into());
        tree.set_value("/devices/0/DeviceName", "Apollo Twin MkII".into());
        for n in 0..2 {
            tree.set_value(&format!("/devices/0/inputs/{n}/preamps/0/Gain"), 12.0.into());
        }
        tree.set_property("/devices/0/outputs/4/CRMonitorLevel", level.clone());
        tree.set_property("/devices/0/outputs/4/Mute", mute.clone());
        tree.set_property("/devices/0/outputs/5/CRMonitorLevel", level.clone());
        tree.set_value("/devices/0/outputs/5/Name", "HP 1".into());
        // A dormant descriptor and an alias are not extra physical levels.
        tree.set_value("/devices/0/outputs/8/CRMonitorLevel", (-48.0).into());
        tree.set_property("/devices/0/outputs/8/SelectedOnFront", report(true.into()));

        let grant = |tag: Option<Json>| {
            let mut p = Property::with_value("0123456789abcdef0123456789abcdef hp".into());
            p.extra.insert("panel_control".into(), true.into());
            if let Some(tag) = tag { p.extra.insert("panel_backend".into(), tag); }
            p
        };
        for owner in [CONTROLS, OFFER] {
            for tag in [None, Some(Json::from("twin-mkii-v1"))] {
                let mut tree = tree.clone();
                let p = grant(tag);
                tree.set_property(owner, p.clone());
                let allowed = |t| mixer(t).twin_grant(owner).is_some();
                // Older maps can omit IOType. Once present it must agree
                // with the observed controls, even after an in-place update.
                let mut live = mixer(tree.clone());
                assert!(live.twin_grant(owner).is_some());
                assert_eq!(live.panel_headphone_level(1), Some("/devices/0/outputs/5/CRMonitorLevel"));
                for (io, valid) in [("Monitor", true), ("Cue", false), ("Monitor", true)] {
                    live.store_mut().apply([("/devices/0/outputs/4/IOType".into(), io.into())]);
                    assert_eq!(live.twin_grant(owner).is_some(), valid);
                }
                // A missing value leaves the reported layout intact. A live
                // owner still needs the actual level before an edit.
                for n in [4, 5] {
                    live.store_mut().apply([(format!("/devices/0/outputs/{n}/CRMonitorLevel"), Value::Null)]);
                    assert!(live.twin_grant(owner).is_some());
                }
                live.store_mut().apply([("/devices/0/outputs/5/IOType".into(), "Cue".into())]);
                assert!(live.twin_grant(owner).is_none());
                assert!(live.panel_headphone_level(1).is_none());
                tree.set_value("/devices/0/outputs/5/IOType", "Headphone".into());
                assert!(allowed(tree.clone()));
                for (path, property) in [
                    (if owner == OFFER { CONTROLS } else { OFFER }, p.clone()),
                    ("/devices/0/DeviceTypeID", Property::with_value("Apollo Twin X".into())),
                    ("/devices/0/inputs/2/preamps/0/Gain", report(12.0.into())),
                    ("/devices/1/outputs/0/IOType", Property::with_value("Headphone".into())),
                    ("/devices/0/outputs/8/IOType", Property::with_value("Headphone".into())),
                    ("/devices/0/outputs/8/CRMonitorLevel", level.clone()),
                    ("/devices/0/outputs/08/CRMonitorLevel", level.clone()),
                    ("/devices/0/outputs/5/Mute", mute.clone()),
                    ("/devices/0/outputs/5/IOType", Property::with_value(Value::Null)),
                    ("/devices/0/outputs/4/IOType", Property::with_value(true.into())),
                    ("/devices/0/outputs/5/CRMonitorLevel", Property::with_value((-96.0).into())),
                ] {
                    let mut changed = tree.clone();
                    changed.set_property(path, property);
                    assert!(!allowed(changed), "{owner} {path}");
                }
                tree.set_property("/devices/0/outputs/2/CRMonitorLevel", level.clone());
                tree.set_property("/devices/0/outputs/2/Mute", mute.clone());
                assert!(!allowed(tree));
            }
        }
        for tag in [Json::Null, Json::from("another-backend"), Json::from(true)] {
            let mut tree = tree.clone();
            tree.set_property(CONTROLS, grant(Some(tag)));
            assert!(mixer(tree).runtime_property().is_none());
        }
        assert!(capability("0123456789abcdef0123456789abcdef hp", Headphones(2), true).is_none());
    }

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
        assert!(capability(&format!("{grants} hp"), HP, false).is_some());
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
                assert_eq!(capability(&text, HP, desktop),
                    Some(Grant { token, key: "hp", policy: Policy::Legacy, mic_edit: false, parked_pad: false, parked_pair: false, hp_max: Some(n), line_max: None }));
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
                Some(Grant { token, key: name, policy: Policy::Bench, mic_edit: false, parked_pad: false, parked_pair: false, hp_max: None, line_max: None }));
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
                assert_eq!(grant, Grant { token, key, policy: Policy::Legacy, mic_edit: false, parked_pad: false, parked_pair: false, hp_max: None, line_max: Some([10, 47]) });
                assert_eq!(grant.ceiling(kind), match kind {
                    Gain(0) => Some(10), Gain(1) => Some(47), _ => None,
                });
                for other in [Level, Mute, Direct(0), Direct(1)] {
                    assert!(capability(&text, other, desktop).unwrap().policy == Policy::Legacy);
                }
                for other in [Gain(0), Gain(1), LowCut(0), LowCut(1), Phase(0), Phase(1), MicLine(0), Link] {
                    if other != kind { assert!(capability(&text, other, desktop).is_none()); }
                }
            }
        }
    }

    #[test]
    fn combined_line_and_hp_grants_keep_separate_limits_and_invalidate_old_gestures() {
        let token = "0123456789abcdef0123456789abcdef";
        for desktop in [false, true] {
            for n in 1..=12 {
                let text = format!("{token} mute direct1 direct2 hp hpmax{n} gain1 line1max39 gain2 line2max41 hpf1 hpf2 phase1 phase2");
                for (kind, max) in [(Gain(0), 39), (Gain(1), 41), (HP, n)] {
                    let grant = capability(&text, kind, desktop).unwrap();
                    assert_eq!(grant.ceiling(kind), Some(max));
                    assert!(grant.policy != Policy::Bench && !grant.mic_edit);
                    let line = Input { line: true, linked: false, gain: 39, pad: false, low_cut: false, phase: false };
                    assert!(grant.line_position([line; 2], kind, (0, true), 0));
                    assert!(!grant.line_position([line; 2], kind, (0, true), 1));
                    assert!(!grant.line_position([line; 2], kind, (136, false), 0));
                    assert!(!grant.line_position([Input { gain: 40, ..line }, line], kind, (0, true), 0));
                    for focus in ["monitor", "headphone", "input1", "input2"] {
                        let current = if kind == HP { 0 } else { 38 };
                        let id = kind.id(&grant, focus, current);
                        assert_eq!(PanelControl::from_id(&id), Some(kind));
                        assert_ne!(id, kind.id(&grant, focus, current + 1));
                        for next in ["monitor", "headphone", "input1", "input2"] {
                            assert_eq!(id == kind.id(&grant, next, current), focus == next);
                        }
                    }
                }
                assert!(capability(&text, Level, desktop).is_none());
            }
        }
    }

    #[test]
    fn desktop_sends_need_hp_at_minimum_to_enable_but_can_always_be_cleared_when_parked() {
        let token = "0123456789abcdef0123456789abcdef";
        for desktop in [false, true] {
            for kind in [Direct(0), Direct(1)] {
                let text = format!("{token} mute direct1 direct2");
                let grant = capability(&text, kind, desktop).unwrap();
                for focus in ["monitor", "headphone", "input1", "input2"] {
                    for hp in [None, Some(0), Some(1), Some(192)] {
                        assert_eq!(grant.direct_allowed(&text, desktop, focus, 0, hp), hp == Some(0));
                        assert!(grant.direct_allowed(&text, desktop, focus, 1, hp));
                    }
                }
                let text = format!("{token} level mute direct1 direct2");
                let grant = capability(&text, kind, desktop).unwrap();
                assert_eq!(grant.direct_allowed(&text, desktop, "monitor", 0, Some(44)), !desktop);
                assert!(!grant.direct_allowed(&text, desktop, "input1", 0, Some(44)));
            }
        }
    }

    #[test]
    fn mic_gain_needs_a_matching_bench_grant_and_one_unlinked_mic() {
        let token = "0123456789abcdef0123456789abcdef";
        let line = Input { line: true, linked: false, gain: 39, pad: false, low_cut: false, phase: false };
        let mic = Input { line: false, ..line };
        for i in [0, 1] {
            let n = i + 1;
            let other = 2 - i;
            let kind = Gain(i);
            let text = format!("{token} micline{n} micpad{n} gain{n}");
            let grant = capability(&text, kind, false).unwrap();
            assert!(grant.policy == Policy::Bench && grant.mic_edit);
            assert!(capability(&text, kind, true).is_none());
            assert!(capability(&text, Gain(1 - i), false).is_none());
            let mut pair = [line; 2];
            assert!(!grant.allows_inputs(pair, kind));
            pair[i] = mic;
            assert!(grant.allows_inputs(pair, kind));
            assert!(!grant.allows_inputs([pair[1], pair[0]], kind));
            assert!(!grant.allows_inputs([mic, mic], kind));
            for j in [0, 1] {
                let mut bad = pair;
                bad[j].gain = 0;
                assert!(!grant.allows_inputs(bad, kind));
                bad = pair;
                bad[j].linked = true;
                assert!(!grant.allows_inputs(bad, kind));
            }
            for keys in [format!("gain{n}"), format!("gain{n} micline{n}"),
                         format!("gain{n} micpad{n} micline{other}"),
                         format!("gain{n} micpad{other} micline{n}"),
                         format!("gain{n} micpad{n} micline{n} level"),
                         format!("gain{n} line1max40 line2max40")] {
                let text = format!("{token} {keys}");
                assert!(!capability(&text, kind, false).unwrap().allows_inputs(pair, kind));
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
            for bad in ["hp", "hpmax10", "hp hpmax13", "dim", "mono", "micline1", "micline2",
                        "micpad1", "micpad2", "link", "phase2"] {
                assert!(capability(&format!("{text} phase2 {bad}"), Mute, desktop).is_none(), "{bad}");
            }
        }
    }

    #[test]
    fn desktop_link_checks_both_bits_and_the_full_line_gain_range() {
        let text = "0123456789abcdef0123456789abcdef desktop3 link";
        assert_eq!(capability(text, Link, true).unwrap().policy, Policy::Desktop);
        for db in [9.0_f64, 10.0, 47.0, 48.0, 64.5, 65.0, 66.0] {
            let valid = db.fract() == 0.0 && (10.0..=65.0).contains(&db);
            assert_eq!(Input::gain(db, 65).is_some(), valid);
            assert_eq!(Input::gain(db, 47).is_some(), valid && db <= 47.0);
        }
        for gain in [0, 9, 10, 47, 48, 65, 66] {
            for linked in [false, true] {
                let a = Input { line: true, linked, gain, pad: true, low_cut: true, phase: true };
                assert_eq!(inputs_allow([a, a], Link), (10..=65).contains(&gain));
                assert!(!inputs_allow([a, Input { linked: !linked, ..a }], Link));
            }
        }
    }

    #[test]
    fn desktop_link_receipt_allows_a_subsequent_physical_gain_turn() {
        let used = "0123456789abcdef0123456789abcdef";
        let fresh = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
        let unlinked = format!("{fresh} desktop3 gain1 gain2");
        let linked = format!("{fresh} desktop3 link");
        let a = Input { line: true, linked: false, gain: 39, pad: false, low_cut: false, phase: false };
        let b = Input { gain: 38, ..a };
        let moved = Input { linked: true, ..b };
        assert!(desktop_link_confirmed([a, b], 0, used, &unlinked));
        assert!(!inputs_allow([a, b], Link));
        assert!(desktop_link_confirmed([moved, moved], 1, used, &linked));
        assert!(!desktop_link_confirmed([moved, moved], 1, used, &unlinked));
        assert!(!desktop_link_confirmed([Input { linked: true, ..a }, moved], 1, used, &linked));
        for target in [0, 1] {
            assert!(!desktop_link_confirmed([a, moved], target, used, &linked));
        }
        for bad in [format!("{used} desktop3 gain1"), format!("{fresh} mute"),
                    format!("{fresh} desktop3 gain1 unknown")] {
            assert!(!desktop_link_confirmed([a, b], 0, used, &bad));
        }
    }

    #[test]
    fn parked_pair_requires_the_explicit_policy_and_two_valid_unlinked_inputs() {
        let token = "0123456789abcdef0123456789abcdef";
        let keys = "level micline1 micgain1 hpf1 phase1 micpad1 micgain2 hpf2 phase2 micpad2";
        let grant = format!("{token} desktop3 parked_pair {keys}");
        let mic = Input { line: false, linked: false, gain: 47, pad: false, low_cut: false, phase: false };
        for kind in [MicLine(0), MicPad(0), MicPad(1)] {
            let g = capability(&grant, kind, true).unwrap();
            assert!(g.parked_pair && g.allows_inputs([mic, mic], kind));
            for bad in [Input { linked: true, ..mic }, Input { gain: 0, ..mic }, Input { gain: 48, ..mic }] {
                assert!(!g.allows_inputs([mic, bad], kind));
            }
            for policy in ["desktop3", "parked_pair", "desktop3 parked_pair parked_pair"] {
                assert!(capability(&format!("{token} {policy} {keys}"), kind, true).is_none());
            }
        }
        assert!(capability(&grant, MicLine(1), true).is_none());
        let both = format!("{grant} micline2");
        for i in 0..2 {
            assert!(capability(&both, MicLine(i), true).unwrap().allows_inputs([mic, mic], MicLine(i)));
        }
        assert!(capability(&both, Link, true).is_none());
        assert!(capability(&grant.replace("micgain1", "gain1"), MicPad(0), true).is_none());
        assert!(capability(&grant.replace("phase1 ", ""), MicPad(0), true).is_none());
        assert!(capability(&format!("{grant} link"), Link, true).is_none());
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
    fn only_desktop_relays_can_keep_either_preamp_selected() {
        for policy in [Policy::Bench, Policy::Legacy, Policy::Desktop] {
            for relay in [true, false] {
                assert!(valid_focus("monitor", policy, relay));
                assert_eq!(valid_focus("headphone", policy, relay), !relay && policy != Policy::Bench);
                for focus in ["input1", "input2"] {
                    let allowed = if relay { policy == Policy::Desktop } else { policy != Policy::Bench };
                    assert_eq!(valid_focus(focus, policy, relay), allowed);
                }
                for focus in ["", "unset", "input0", "input3", "headphones", "unknown"] {
                    assert!(!valid_focus(focus, policy, relay));
                }
            }
        }
    }

    #[test]
    fn headphone_grants_still_require_the_right_monitor_state() {
        for raw in 0..=192 {
            for muted in [true, false] {
                let mon = (raw, muted);
                let parked = mon == (0, true);
                let headphone = parked || (!muted && raw > 0 && raw <= 136);
                assert_eq!(hp_position(false, mon), headphone);
                assert_eq!(hp_position(true, mon), parked || mon == (136, false));
            }
        }
    }

    #[test]
    fn headphone_raises_are_bounded_by_both_limits() {
        for current in 0..=192 {
            for max in 1..=148 {
                let top = HP.drag(current, 1.0, Some(max)).unwrap();
                assert_eq!(top, current.max(max.min(current + 12)));
                assert_eq!(HP.drag(current, current as f64 / 192.0, Some(max)), Some(current));
                assert_eq!(HP.drag(current, 0.0, Some(max)), Some(0));
            }
        }
        assert_eq!(HP.drag(142, 1.0, Some(192)), Some(148));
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
        for kind in [Level, HP, Gain(0), Gain(1)] {
            let range = match kind { Level | HP => 0..=192, _ => 10..=47 };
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
                    if kind == HP || current > 148 { assert_eq!(up, current); }
                    if kind == Level && down != current { assert!(down <= 148); }
                }
            }
        }
        let (position, _) = Level.encoder(-80.0);
        assert_eq!(Level.drag(32, position - 1.0 / 300.0, None), Some(31));
        assert_eq!(Level.drag(32, position - 1.0 / 3000.0, None), Some(32));
        assert_eq!(HP.drag(192, 191.0 / 192.0, None), Some(148));
    }

    #[test]
    fn line_gain_at_zero_only_moves_up_on_a_positive_gesture() {
        let text = "0123456789abcdef0123456789abcdef desktop3 gain1 gain2";
        for kind in [Gain(0), Gain(1)] {
            let grant = capability(text, kind, true).unwrap();
            let (start, steps) = kind.encoder(0.0);
            assert_eq!(start, 0.0);
            assert_eq!(steps, 56);
            assert_eq!(grant.target(kind, 0, start), Some(0));
            assert_eq!(grant.target(kind, 0, 1.0 / 300.0), Some(0));
            for step in 1..=steps {
                let pos = f64::from(step) / f64::from(steps);
                assert_eq!(grant.target(kind, 0, pos), Some(9 + step as u8));
            }
            assert_eq!(grant.target(kind, 10, start), Some(10));
        }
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
        assert_eq!(Level.drag(156, 155.0 / 192.0, None), Some(148));
        assert_eq!(Level.drag(192, 0.0, None), Some(0));
        assert_eq!(Level.drag(193, 0.0, None), None);
        assert_eq!(Level.drag(148, f64::NAN, None), None);
        assert_eq!(HP.drag(130, 1.0, None), Some(130));
        assert_eq!(HP.drag(130, 0.0, None), Some(0));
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
