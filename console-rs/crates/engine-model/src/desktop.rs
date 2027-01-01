//! A graphical front end for a local session owner. Status comes from
//! the parent on stdin. Mixer writes require the separate local control socket.
use std::cell::Cell;
use std::io::{BufRead, Write};
use std::sync::mpsc::{self, Receiver, TryRecvError};

use serde_json::Value;
use super::EngineMixer;

/// System capture volume, independent of the hardware preamps and meters.
#[derive(Debug, PartialEq, Eq)]
pub enum DesktopInput {
    Unassigned,
    Muted,
    Levels { left: u64, right: u64 },
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum InputFxState {
    Idle,
    Pending,
    Declined,
}

static CLASSICS: std::sync::LazyLock<Value> = std::sync::LazyLock::new(|| {
    serde_json::from_str(include_str!("../../../../vst3/classics.json")).unwrap()
});

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct InputSlot<'a> {
    pub active: &'a str,
    pub bypassed: bool,
    pub editor: Option<InputEditor<'a>>,
}

/// One physical input's confirmed insert and the choices offered by its owner.
#[derive(Debug, PartialEq)]
pub struct InputFx<'a> {
    /// Owner's persistent notice and observed signal path, separate from edit permission.
    pub alert: Option<(&'a str, &'a str)>,
    pub editor: Option<InputEditor<'a>>,
    pub active: Option<&'a str>,
    /// Only owners with a separate monitor/print selector publish this.
    pub mode: Option<&'a str>,
    pub bypassed: bool,
    pub choices: Vec<(&'a str, &'a str)>,
    pub reason: Option<&'a str>,
    /// The owner is serializing a knob change. Keep the confirmed layout
    /// and appearance, but do not grant any additional writes.
    pub adjusting: bool,
    /// Blocks placement or restoration without trapping an existing insert.
    pub placement_reason: Option<&'a str>,
    pub state: InputFxState,
    /// The last confirmed state no longer describes the live DSP reliably.
    pub unknown: bool,
    /// Absent on single-insert owners. The first slot must match the legacy fields above.
    pub slots: Option<Vec<InputSlot<'a>>>,
    pub saved: Option<&'a str>,
    pub incomplete: bool,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum InputEffect {
    Legacy1176,
    Neve88Legacy,
    Neve88,
    Catalog(&'static str),
}

impl InputEffect {
    /// Resolve against the embedded catalog only. The owner still has to
    /// offer this exact route and confirm its bank before it can be edited.
    pub fn lookup(key: &str) -> Option<Self> {
        Some(match key {
            "1176" => Self::Legacy1176,
            "neve88legacy" => Self::Neve88Legacy,
            "neve88" => Self::Neve88,
            _ => {
                let (name, entry) = CLASSICS.as_object()?.get_key_value(key)?;
                if !(1..=64).contains(&entry["ids"].as_array()?.len()) { return None; }
                Self::Catalog(name)
            }
        })
    }

    pub fn is_neve(self) -> bool {
        matches!(self, Self::Neve88Legacy | Self::Neve88)
    }

    pub fn title(self) -> &'static str {
        match self {
            Self::Legacy1176 => "1176LN Legacy",
            Self::Neve88Legacy => "Neve 88RS Legacy",
            Self::Neve88 => "Neve 88RS",
            Self::Catalog(_) => self.catalog()["title"].as_str().unwrap(),
        }
    }

    pub fn catalog(self) -> &'static Value {
        match self {
            Self::Legacy1176 => &Value::Null,
            Self::Neve88Legacy => &CLASSICS["neve88legacy"],
            Self::Neve88 => &CLASSICS["neve88"],
            Self::Catalog(key) => &CLASSICS[key],
        }
    }

    pub fn count(self) -> usize {
        self.catalog()["ids"].as_array().map_or(5, Vec::len)
    }

    pub fn stride(self, k: usize) -> u32 {
        if self == Self::Legacy1176 { return if k == 4 { 1 } else { 64 }; }
        self.catalog()["strides"][k].as_u64().unwrap() as u32
    }

    pub fn maximum(self, k: usize) -> u32 {
        if self == Self::Legacy1176 { return if k == 4 { 4 } else { 32768 }; }
        self.catalog()["maxima"][k].as_u64().unwrap() as u32
    }

    pub fn default_position(self, k: usize) -> u32 {
        if self == Self::Legacy1176 { return [16384, 20480, 16384, 21823, 0][k]; }
        self.catalog()["defaults"][k].as_u64().unwrap() as u32
    }

    /// The factory position replaces the nearest cell, including for
    /// thresholds, release times and level controls between grid lines.
    pub fn quantize(self, k: usize, value: f64) -> u32 {
        let raw = (value.clamp(0., 1.) * self.maximum(k) as f64).round() as u32;
        let stride = self.stride(k);
        let cell = |v| (v + stride / 2) / stride;
        let default = self.default_position(k);
        if cell(raw) == cell(default) { default } else { cell(raw) * stride }
    }

    fn valid(self, k: usize, target: u32) -> bool {
        k < self.count() && self.quantize(k, target as f64 / self.maximum(k) as f64) == target
    }
}

/// A bounded snapshot. Never expose the unreported tail to an older owner.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct InputPositions {
    values: [u32; 64],
    len: usize,
}

impl InputPositions {
    pub const fn new<const N: usize>(values: [u32; N]) -> Self {
        let mut positions = Self { values: [0; 64], len: N };
        positions.values.split_at_mut(N).0.copy_from_slice(&values);
        positions
    }
}

impl std::ops::Deref for InputPositions {
    type Target = [u32];
    fn deref(&self) -> &[u32] { &self.values[..self.len] }
}

impl std::ops::DerefMut for InputPositions {
    fn deref_mut(&mut self) -> &mut [u32] { &mut self.values[..self.len] }
}

/// Confirmed positions on the physical insert, in wire order.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct InputEditor<'a> {
    pub alert: Option<(&'a str, &'a str)>,
    pub neve_meter: bool,
    pub effect: InputEffect,
    pub bypassed: bool,
    pub generation: u32,
    pub slot: Option<usize>,
    pub positions: InputPositions,
    pub needle: Option<u32>,
    pub sample: Option<u32>,
    pub pending: bool,
    pub reason: Option<&'a str>,
    pub mode: &'a str,
}

impl<'a> InputEditor<'a> {
    fn parse(editor: &'a Value, key: &str, mode: &'a str) -> Option<Self> {
        let (name, suffix) = key.rsplit_once('-')?;
        if !matches!((suffix, mode), ("rec","REC") | ("mon","MON")) { return None; }
        let effect = InputEffect::lookup(name)?;
        let number = |v: &Value| u32::try_from(v.as_u64()?).ok();
        let generation = number(&editor["generation"])?;
        let values = editor["positions"].as_array()?;
        if generation == 0 || (values.len() != effect.count() && !(effect.is_neve() && values.len() == 5)) { return None; }
        let mut positions = InputPositions { values: [0; 64], len: values.len() };
        if positions.len > positions.values.len() { return None; }
        for (k, pos) in positions.iter_mut().enumerate() {
            *pos = number(&values[k])?;
            if !effect.valid(k, *pos) { return None; }
        }
        let pending = editor["pending"].as_bool()?;
        let reason = match editor.get("reason")? {
            Value::Null => None,
            value => Some(caption(value)?),
        };
        let needle = number(&editor["needle"]).filter(|n| *n <= 65536);
        let sample = number(&editor["sample"]);
        let neve_meter = effect.is_neve() && positions.len() > 5 && editor["neve_meter"] == true;
        Some(Self { effect, generation, slot: None, positions, needle, sample, pending, reason, mode, bypassed: false,
                    alert: None, neve_meter })
    }

    pub fn enabled(&self) -> bool {
        !self.bypassed && !self.pending && self.reason.is_none()
    }

    /// Read-only monitoring still has live gain reduction. A pending
    /// control transaction takes priority over meter reads.
    pub fn can_meter(&self) -> bool {
        (self.effect == InputEffect::Legacy1176 || self.neve_meter) && !self.pending && !self.bypassed
    }

    fn command(&self, index: usize, edit: Option<(usize, u32)>) -> Option<String> {
        let suffix = match edit {
            Some((k, target)) if self.enabled() && k < self.positions.len() && self.effect.valid(k, target) && self.positions[k] != target =>
                format!("set {k} {target}"),
            None if self.can_meter() => "meter".to_owned(),
            _ => return None,
        };
        Some(format!("input-control {index} {} {suffix}", self.generation))
    }
}

impl<'a> InputFx<'a> {
    /// The owner addresses individual DSP routes. Show the title once
    /// and send only the route corresponding to this strip's selector.
    pub fn titles(&self) -> impl Iterator<Item = (&'a str, &'a str)> + '_ {
        self.choices.iter().filter_map(|&(id, name)| {
            let Some(mode) = self.mode else { return Some((id, name)) };
            let (title, label) = name.rsplit_once(" · ")?;
            (id.rsplit_once('-')?.1 == mode && label.eq_ignore_ascii_case(mode)).then_some((id, title))
        })
    }

    pub fn editor_for(&self, generation: u32) -> Option<InputEditor<'a>> {
        match &self.slots {
            None => self.editor.filter(|e| e.generation == generation),
            Some(slots) => slots.iter().filter_map(|s| s.editor).find(|e| e.generation == generation),
        }
    }

    pub fn allows(&self, key: &str) -> bool {
        !self.adjusting && self.available(key)
    }

    /// The capability used for painting. Use allows() for every action.
    pub fn available(&self, key: &str) -> bool {
        if self.unknown || self.state != InputFxState::Idle || self.reason.is_some() {
            return false;
        }
        let place = self.placement_reason.is_none();
        if let Some(slots) = &self.slots {
            match key {
                "save" => return !self.incomplete && !slots.is_empty(),
                "restore" => return place && self.incomplete && !slots.is_empty(),
                "recall" => return place && self.saved.is_some(),
                "recall-rec" => return place && self.saved == Some("rec"),
                _ => (),
            }
            if let Some((pos, command)) = key.split_once(' ') {
                let Some(pos) = canonical_index(pos) else { return false };
                if pos > slots.len() || pos >= 4 { return false; }
                let current = slots.get(pos);
                match command {
                    "off" => return current.is_some(),
                    "bypass" => return current.is_some_and(|s| !s.bypassed),
                    "resume" => return place && current.is_some_and(|s| s.bypassed),
                    _ if !place => return false,
                    _ => (),
                }
                if let Some(dest) = command.strip_prefix("move-").and_then(canonical_index) {
                    return current.is_some() && dest != pos && dest < slots.len();
                }
                let title = command.strip_prefix("insert-");
                if title.is_some() {
                    if current.is_none() || slots.len() >= 4 { return false; }
                } else if current.is_some_and(|s| s.active == command) {
                    return false;
                }
                return self.titles().any(|(id, _)| id == title.unwrap_or(command));
            }
        }
        if !place && !matches!(key, "off" | "bypass") { return false; }
        match key {
            "off" => self.active.is_some(),
            "bypass" | "resume" => self.mode.is_some() && self.active.is_some()
                && self.bypassed == (key == "resume"),
            "mode-rec" | "mode-mon" => {
                let target = &key[5..];
                let available = |active: Option<&str>| self.choices.iter().any(|(id, _)| {
                    id.rsplit_once('-').is_some_and(|(title, mode)| {
                        mode == target && active.is_none_or(|k| k.rsplit_once('-').is_some_and(|p| p.0 == title))
                    })
                });
                self.mode.is_some_and(|mode| mode != target) && available(self.active)
                    && self.slots.iter().flatten().all(|slot| available(Some(slot.active)))
            }
            _ => (self.active.is_none() || self.mode.is_some()) && self.active != Some(key)
                && self.titles().any(|(id, _)| id == key),
        }
    }
}

fn canonical_index(value: &str) -> Option<usize> {
    value.parse().ok().filter(|i: &usize| i.to_string() == value)
}

fn caption(value: &Value) -> Option<&str> {
    value.as_str().filter(|s| !s.trim().is_empty() && !s.contains(char::is_control))
}

pub struct Desktop {
    rx: Receiver<Value>,
    status: Value,
    close_pending: Cell<bool>,
    // Desktop status revisions can change on every volume update. Only a
    // completed teardown followed by a new start identifies another session.
    session: u64,
    menu_generation: u64,
    awaiting_start: bool,
}

fn levels(value: &Value) -> Option<(u64, u64)> {
    let [left, right] = value.as_array()?.as_slice() else { return None };
    let (left, right) = (left.as_u64()?, right.as_u64()?);
    (left <= 999 && right <= 999).then_some((left, right))
}

impl Desktop {
    fn open() -> Self {
        let (tx, rx) = mpsc::channel();
        std::thread::spawn(move || {
            for line in std::io::stdin().lock().lines().map_while(Result::ok) {
                let Ok(status) = serde_json::from_str::<Value>(&line) else { break };
                if !status["phase"].is_string() || !status["id"].is_u64() || tx.send(status).is_err() {
                    break;
                }
            }
        });
        Self { rx, status: Value::Null, close_pending: Cell::new(false), session: 0, menu_generation: 0, awaiting_start: false }
    }

    pub(crate) fn poll(&mut self) -> bool {
        let mut changed = false;
        loop {
            match self.rx.try_recv() {
                Ok(mut status) => {
                    // A later revision cannot transfer ownership to this window.
                    if self.attached() && status["attached"] != true {
                        status["attached"] = Value::Bool(true);
                    }
                    // A change in the availability hint rechecks the hit targets
                    // in place. A different assignment or menu cancels the click.
                    if ["phase", "record"].iter().any(|&key| self.status[key] != status[key])
                        || !same_input_menu(&self.status["input_fx"], &status["input_fx"]) {
                        self.menu_generation += 1;
                    }
                    self.status = status;
                    match self.phase() {
                        "closed" | "absent" => self.awaiting_start = true,
                        "starting" if self.awaiting_start => {
                            self.session += 1;
                            self.awaiting_start = false;
                        }
                        _ => (),
                    }
                    changed = true;
                }
                Err(TryRecvError::Disconnected) if !matches!(self.phase(), "lost" | "closed") => {
                    // A final hold and EOF can arrive together. Revoke
                    // controls without losing uncertainty about a live send.
                    let direct = self.direct_warning();
                    let phantom = self.phantom_warning();
                    self.status = serde_json::json!({"phase": "lost", "attached": self.attached()});
                    if direct {
                        self.status["detail"] = Value::String("direct".into());
                    }
                    if phantom {
                        self.status["phantom_uncertain"] = Value::Bool(true);
                    }
                    changed = true;
                    break;
                }
                _ => break,
            }
        }
        // The owner ignores stale requests. A routing or volume update can
        // supersede our stop, so request it again for the latest revision.
        if changed && self.close_pending.get() && !self.attached() {
            if self.phase() != "closed" && self.idle() {
                self.close_pending.set(false);
            } else {
                self.stop_if_active();
            }
        }
        changed
    }

    pub fn control_session(&self) -> Option<u64> {
        (self.phase() == "ready" && !self.awaiting_start && !self.close_pending() && !self.recording())
            .then_some(self.session)
    }

    pub fn attached(&self) -> bool {
        self.status["attached"] == true
    }

    pub fn phase(&self) -> &str {
        self.status["phase"].as_str().unwrap_or("waiting")
    }

    pub fn detail(&self) -> Option<&str> {
        self.status["detail"].as_str()
    }

    pub fn direct_warning(&self) -> bool {
        // A detached device can carry the last session's diagnostic in status.
        // Show it only while a live path may still need attention.
        matches!(self.phase(), "hold" | "error" | "lost") && self.detail() == Some("direct")
    }

    pub fn phantom_warning(&self) -> bool {
        matches!(self.phase(), "hold" | "error" | "lost") && self.status["phantom_uncertain"] == true
    }

    pub fn id(&self) -> String {
        format!("desktop-{}", self.status["id"].as_u64().unwrap_or_default())
    }

    pub fn sample_rate(&self) -> Option<u64> {
        self.status["rate"].as_u64().filter(|v| *v > 0)
    }

    pub fn routes(&self) -> (bool, bool) {
        (self.status["input_selected"] == true, self.status["output_selected"] == true)
    }

    /// Omitted routes are unknown. Older owners only sent a system volume
    /// while the Apollo was the selected output and the session was ready.
    pub fn default_routes(&self) -> (Option<bool>, Option<bool>) {
        let output = self.status.get("output_selected").map_or_else(
            || (self.phase() == "ready" && self.volume().is_some()).then_some(true),
            Value::as_bool,
        );
        (self.status["input_selected"].as_bool(), output)
    }

    /// A preference while absent. When ready, None is ordinary stereo
    /// and Some(false) means the selected insert has stopped.
    pub fn legacy_1176(&self) -> Option<bool> {
        self.status["legacy1176"].as_bool()
    }

    /// Only fixed profiles get a label. The parent cannot supply display text.
    pub fn daw_title(&self) -> Option<&'static str> {
        if self.status["daw_dynamic"] == true {
            return None;
        }
        match self.status["daw"].as_str()? {
            "off" if self.phase() == "absent" => Some("Tracking only"),
            "1176" => Some("1176LN Legacy"),
            key => CLASSICS.get(key)?["title"].as_str()?.strip_prefix("UAD "),
        }
    }

    pub fn daw_unavailable(&self) -> bool {
        self.status["unavailable"].as_bool() == Some(true)
    }

    pub fn daw_active(&self) -> bool {
        self.phase() == "ready" && !self.daw_unavailable() && self.status["active"].as_bool() == Some(true)
    }

    pub fn recording(&self) -> bool {
        self.status["record"].as_bool().unwrap_or(false)
    }

    pub fn can_disconnect(&self) -> bool {
        self.phase() == "interrupt" || self.status["parked"] == true
    }

    pub fn volume(&self) -> Option<(u64, bool)> {
        Some((self.status["volume"].as_u64()?, self.status["muted"].as_bool()?))
    }

    /// The original desktop protocol only carried a single output level.
    /// A stereo owner also supplies both channels so balance remains visible.
    pub fn output_levels(&self) -> Option<(u64, u64)> {
        let (level, _) = self.volume()?;
        if self.default_routes().1 != Some(true) { return None; }
        match self.status.get("output_volume") {
            Some(pair) => levels(pair),
            None => Some((level, level)),
        }
    }

    pub fn input(&self) -> Option<DesktopInput> {
        if self.phase() != "ready" || self.recording() {
            return None;
        }
        // A missing route field from an older owner does not mean unassigned.
        if !self.status["input_selected"].as_bool()? {
            return Some(DesktopInput::Unassigned);
        }
        if self.status["input_muted"].as_bool()? {
            return Some(DesktopInput::Muted);
        }
        let (left, right) = levels(&self.status["input_volume"])?;
        Some(DesktopInput::Levels { left, right })
    }

    /// Local anchor only. A selection still needs the latest desktop ID.
    pub fn input_menu_id(&self) -> String {
        format!("input-menu-{}", self.menu_generation)
    }

    /// Reserve the same row on every strip, including holes in a sparse list.
    pub fn has_input_fx(&self) -> bool {
        self.phase() == "ready" && !self.close_pending() && !self.awaiting_start
            && self.status["input_fx"].as_array().is_some_and(|slots| slots.iter().any(Value::is_object))
    }

    pub fn input_fx<'a>(&'a self, index: usize) -> Option<InputFx<'a>> {
        if !self.has_input_fx() { return None; }
        let slot = self.status.get("input_fx")?.get(index)?;
        let offered = slot.get("choices")?.as_array()?;
        if offered.len() > 128 { return None; }
        let mut choices = Vec::with_capacity(offered.len());
        for choice in offered {
            let id = choice["id"].as_str()?;
            if id.is_empty() || matches!(id, "off" | "bypass" | "resume" | "mode-rec" | "mode-mon"
                | "save" | "restore" | "recall" | "recall-rec") || id.starts_with("move-") || id.starts_with("insert-")
                || choices.iter().any(|&(k, _)| k == id)
                || !id.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'_' | b'-'))
            { return None; }
            choices.push((id, caption(&choice["name"])?));
        }
        let active = match slot.get("active")? {
            Value::Null => None,
            key => Some(key.as_str().filter(|&k| choices.iter().any(|&(id, _)| k == id))?),
        };
        let mode = match slot.get("mode") {
            None => None,
            Some(value) => Some(value.as_str().filter(|&m| matches!(m, "rec" | "mon"))?),
        };
        let bypassed = match slot.get("bypassed") {
            None => false,
            Some(value) => value.as_bool()?,
        };
        if bypassed && (active.is_none() || mode.is_none()) { return None; }
        if let Some(selected) = mode {
            for &(id, name) in &choices {
                let (title, route) = id.rsplit_once('-')?;
                let (caption, label) = name.rsplit_once(" · ")?;
                if title.is_empty() || caption.trim().is_empty() || !matches!(route, "rec" | "mon")
                    || !label.eq_ignore_ascii_case(route) || (active == Some(id) && selected != route)
                { return None; }
            }
        }
        let unknown = match slot.get("unknown") {
            None => false,
            Some(value) => value.as_bool()?,
        };
        let state = match slot.get("state") {
            None => InputFxState::Idle,
            Some(value) => match value.as_str()? {
                "pending" => InputFxState::Pending,
                "declined" => InputFxState::Declined,
                _ => return None,
            },
        };
        let adjusting = slot["adjusting"] == true && state == InputFxState::Idle && !unknown;
        let reason = match &slot["reason"] {
            _ if adjusting && self.recording() => Some("Recording in progress"),
            _ if adjusting && choices.is_empty() => Some("No plug-ins available"),
            _ if adjusting => None,
            _ if unknown => Some("Insert state unknown"),
            Value::Null if state == InputFxState::Pending => Some("Changing insert…"),
            Value::Null if state == InputFxState::Declined => Some("Change declined"),
            Value::Null if self.recording() => Some("Recording in progress"),
            Value::Null if choices.is_empty() => Some("No plug-ins available"),
            Value::Null => None,
            value => Some(caption(value)?),
        };
        let placement_reason = match &slot["placement_reason"] {
            Value::Null => None,
            value => Some(caption(value)?),
        };
        let signal = caption(&slot["signal"]);
        let alert = caption(&slot["alert"]).zip(signal);
        let parse = |value: &'a Value, key: &str, bypassed| {
            if unknown || state == InputFxState::Pending { return None; }
            let (_, name) = choices.iter().find(|&&(id, _)| id == key)?;
            let (_, mode) = name.rsplit_once(" · ")?;
            let editor = InputEditor::parse(&value["editor"], key, mode)?;
            // The busy caption is shared by both strips. Never hide a
            // separate editor error or a change to the input's source.
            let issue = editor.reason.filter(|s| !adjusting || Some(*s) != slot["reason"].as_str());
            let reason = issue.or(placement_reason).or(if editor.pending { None } else { reason });
            // A bypassed slot can share a strip with other live processors.
            // Report the strip's actual route only on that inactive face.
            let alert = alert.or_else(|| signal.filter(|_| bypassed).map(|path| ("Plug-in deactivated", path)));
            Some(InputEditor { alert, bypassed, reason, pending: editor.pending || adjusting, ..editor })
        };
        let editor = active.and_then(|key| parse(slot, key, bypassed));
        let slots = match (slot.get("limit"), slot.get("slots")) {
            (None, None) => None,
            (Some(limit), Some(values)) if limit.as_u64() == Some(4) => {
                let values = values.as_array()?;
                if values.len() > 4 || mode.is_none() { return None; }
                if values.first().and_then(|v| v["active"].as_str()) != active
                    || values.first().is_some_and(|v| v["bypassed"] != bypassed || v["editor"] != slot["editor"])
                { return None; }
                let mut slots = Vec::new();
                for value in values {
                    let active = value["active"].as_str()?;
                    if !choices.iter().any(|&(id, _)| id == active) || Some(active.rsplit_once('-')?.1) != mode {
                        return None;
                    }
                    let bypassed = value["bypassed"].as_bool()?;
                    let editor = parse(value, active, bypassed)
                        .map(|e| InputEditor { slot: Some(slots.len()), ..e });
                    if let Some(generation) = value["editor"]["generation"].as_u64()
                        && values[..slots.len()].iter().any(|s| s["editor"]["generation"] == generation)
                    { return None; }
                    slots.push(InputSlot { active, bypassed, editor });
                }
                Some(slots)
            }
            _ => return None,
        };
        let saved = match slot.get("saved") {
            Some(m) => Some(m.as_str().filter(|&m| matches!(m, "mon" | "rec"))?),
            None => None,
        };
        let incomplete = match slot.get("incomplete") {
            Some(v) => v.as_bool()?,
            None => false,
        };
        Some(InputFx { alert, active, mode, bypassed, choices, reason, adjusting, placement_reason, unknown, state, editor,
                       slots, saved, incomplete })
    }

    pub fn request_input_control(&self, index: usize, generation: u32, edit: Option<(usize, u32)>) -> bool {
        if let Some(editor) = self.input_fx(index).and_then(|fx| fx.editor_for(generation))
            && !self.recording()
            && let Some(action) = editor.command(index, edit)
        {
            return writeln!(std::io::stdout().lock(), "{} {action}", self.id()).is_ok();
        }
        false
    }

    fn allows_input_fx(&self, action: &str) -> bool {
        let Some((index, key)) = action.strip_prefix("input-fx ").and_then(|s| s.split_once(' ')) else {
            return false;
        };
        canonical_index(index)
            .and_then(|i| self.input_fx(i)).is_some_and(|slot| slot.allows(key))
    }

    pub fn request(&self, action: &str) {
        if self.phase() == "lost" || (self.attached() && (self.close_pending() || action == "stop")) {
            return;
        }
        if matches!(action, "stop" | "off" | "down" | "up" | "mute" | "unmute")
            || self.allows_input_fx(action)
            || (matches!(action, "insert-prev" | "insert-next") && self.phase() == "absent"
                && self.daw_title().is_some())
            || (action == "legacy1176" && self.phase() == "absent" && self.legacy_1176().is_some())
        {
            let _ = writeln!(std::io::stdout().lock(), "{} {action}", self.id());
        }
    }

    fn stop_if_active(&self) {
        if matches!(self.phase(), "starting" | "select" | "ready") {
            self.request("stop");
        }
    }

    pub fn close_pending(&self) -> bool {
        self.close_pending.get()
    }

    fn idle(&self) -> bool {
        matches!(self.phase(), "waiting" | "absent" | "detected" | "observer" | "closed" | "error" | "lost" | "hold")
    }

    /// An ordinary window close asks the owner to stop before exiting.
    /// The separate on-screen confirmation is the only source of "off".
    pub fn request_close(&self, panel_pending: bool) -> bool {
        // A CLI session outlives this window. Drain the panel socket before
        // dropping it, without requesting or waiting for owner shutdown.
        if self.attached() {
            self.close_pending.set(true);
            return !panel_pending;
        }
        if self.idle() {
            return true;
        }
        if !self.close_pending.replace(true) {
            self.stop_if_active();
        }
        false
    }
}

impl EngineMixer {
    pub fn with_desktop(mut self, enabled: bool) -> Self {
        if enabled && self.panel_only {
            self.desktop = Some(Desktop::open());
        }
        self
    }

    pub fn desktop(&self) -> Option<&Desktop> {
        self.desktop.as_ref()
    }
}

fn same_input_menu(a: &Value, b: &Value) -> bool {
    let (Some(a), Some(b)) = (a.as_array(), b.as_array()) else { return a == b };
    a.len() == b.len() && a.iter().zip(b).all(|(old, new)| {
        let same_slot = |a: &Value, b: &Value| {
            a["active"] == b["active"] && a["bypassed"] == b["bypassed"]
                && a["editor"]["generation"] == b["editor"]["generation"]
                && a["editor"]["positions"].as_array().map(Vec::len) == b["editor"]["positions"].as_array().map(Vec::len)
        };
        let same_chain = match (old.get("slots"), new.get("slots")) {
            (None, None) => true,
            (Some(Value::Array(a)), Some(Value::Array(b))) =>
                a.len() == b.len() && a.iter().zip(b).all(|(a, b)| same_slot(a, b)),
            _ => false,
        };
        old.is_object() == new.is_object() && same_slot(old, new) && same_chain &&
            ["choices", "mode", "state", "unknown", "saved", "saved_generation", "limit", "incomplete"].iter()
                .all(|&key| old.get(key) == new.get(key))
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn catalog_banks_require_exact_route_and_all_confirmed_cells() {
        let mut choices = Vec::new();
        for (key, entry) in CLASSICS.as_object().unwrap() {
            let effect = InputEffect::lookup(key).unwrap();
            let editor = json!({"generation":9,"positions":entry["defaults"],"pending":false,"reason":null});
            for route in ["mon", "rec"] {
                let id = format!("{key}-{route}");
                let mode = if route == "mon" { "MON" } else { "REC" };
                choices.push(json!({"id":id,"name":format!("{} · {mode}", effect.title())}));
                let fx = InputEditor::parse(&editor, &id, mode).unwrap();
                assert!(!fx.can_meter());
                assert_eq!(effect, fx.effect);
                assert_eq!(fx.positions.len(), effect.count());
                for (i, &v) in fx.positions.iter().enumerate() {
                    let max = effect.maximum(i);
                    let stride = effect.stride(i);
                    assert_eq!(max % stride, 0);
                    assert!(max / stride <= u16::MAX as u32);
                    let steps = entry["steps"][i].as_array().unwrap();
                    assert!(steps.is_empty() || steps.len() == max as usize + 1);
                    assert_eq!(v, effect.default_position(i));
                    let target = effect.quantize(i, if v > max / 2 { 0. } else { 1. });
                    assert!(fx.command(1, Some((i, target))).is_some());
                    assert!(fx.command(1, Some((i, max + 1))).is_none());
                }
                let mut malformed = editor.clone();
                malformed["positions"][0] = json!(effect.maximum(0) + 1);
                assert!(InputEditor::parse(&malformed, &id, mode).is_none());
                if !effect.is_neve() && effect.count() != 5 {
                    malformed["positions"] = json!(vec![0; 5]);
                    assert!(InputEditor::parse(&malformed, &id, mode).is_none());
                }
            }
        }
        let status = json!({"phase":"ready","input_fx":[{
            "active":null,"mode":"mon","bypassed":false,"choices":choices,"reason":null
        }]});
        let d = Desktop { rx: mpsc::channel().1, status, close_pending: Cell::new(false),
            session:1, menu_generation:0, awaiting_start:false };
        assert_eq!(d.input_fx(0).unwrap().titles().count(), choices.len() / 2);
    }

    #[test]
    fn extended_banks_accept_only_complete_confirmed_catalog_cells() {
        for (key, count) in [("neve88", 39), ("neve88legacy", 38)] {
            let route = format!("{key}-mon");
            let editor = json!({"generation":9,"positions":CLASSICS[key]["defaults"],"pending":false,"reason":null});
            let fx = InputEditor::parse(&editor, &route, "MON").unwrap();
            assert_eq!(fx.positions.len(), count);
            assert!(fx.command(0, None).is_none());
            let mut editor = editor.clone();
            editor["neve_meter"] = json!(true);
            let metered = InputEditor::parse(&editor, &route, "MON").unwrap();
            assert_eq!(metered.command(0, None).unwrap(), "input-control 0 9 meter");
            assert!(!InputEditor { bypassed: true, ..metered }.can_meter());
            for k in 0..count {
                let max = fx.effect.maximum(k);
                let stride = fx.effect.stride(k);
                let default = fx.positions[k];
                assert_eq!(fx.effect.quantize(k, default as f64 / max as f64), default);
                for target in [0, max] {
                    assert_eq!(fx.command(0, Some((k, target))).is_some(), target != default);
                }
                assert!(fx.command(0, Some((k, max + 1))).is_none());
                let nearest = (default + stride / 2) / stride * stride;
                if default != nearest {
                    assert!(fx.command(0, Some((k, nearest))).is_none());
                    let mut editor = editor.clone();
                    editor["positions"][k] = json!(nearest);
                    assert!(InputEditor::parse(&editor, &route, "MON").is_none());
                }
            }
            assert!(fx.command(0, Some((count, 1))).is_none());
            editor["positions"].as_array_mut().unwrap().pop();
            assert!(InputEditor::parse(&editor, &route, "MON").is_none());
            editor["positions"].as_array_mut().unwrap().truncate(5);
            let short = InputEditor::parse(&editor, &route, "MON").unwrap();
            assert!(!short.can_meter());
            assert!(short.command(0, Some((5, 1))).is_none());
        }
    }

    #[test]
    fn ordered_slots_validate_route_position_generation_and_explicit_recall() {
        let (_, rx) = mpsc::channel();
        let make = |generation, bypassed| json!({"active":"1176-mon","bypassed":bypassed,
            "editor":{"generation":generation,"positions":[0,0,0,0,0],"pending":false,"reason":null}});
        let mut first = make(7, true);
        first["editor"]["reason"] = json!("Bypassed");
        let mut d = Desktop { rx, status: json!({"phase":"ready","input_fx":[{
            "active":"1176-mon","editor":first["editor"],"mode":"mon","bypassed":true,
            "choices":[{"id":"1176-mon","name":"1176 · MON"},{"id":"1176-rec","name":"1176 · REC"},
                       {"id":"neve88-mon","name":"88RS · MON"}],
            "slots":[first,make(8,false)],"limit":4,"saved":"mon","saved_generation":0,
            "signal":"Direct FX · Record dry"
        }]}), close_pending: Cell::new(false), session:1, menu_generation:0, awaiting_start:false };
        let fx = d.input_fx(0).unwrap();
        assert_eq!(fx.alert, None);
        assert_eq!(fx.editor_for(7).unwrap().alert, Some(("Plug-in deactivated", "Direct FX · Record dry")));
        assert_eq!(fx.editor_for(8).unwrap().alert, None);
        assert_eq!(fx.editor_for(7).unwrap().reason, Some("Bypassed"));
        assert!(!fx.editor_for(7).unwrap().enabled());
        assert!(fx.editor_for(6).is_none());
        assert_eq!(fx.editor_for(8).unwrap().command(0, Some((4, 1))).unwrap(), "input-control 0 8 set 4 1");
        for key in ["0 resume", "1 bypass", "1 off", "1 move-0", "0 move-1", "1 neve88-mon",
                    "0 insert-1176-mon", "2 1176-mon", "mode-rec", "save", "recall"] {
            assert!(d.allows_input_fx(&format!("input-fx 0 {key}")), "{key}");
        }
        for key in ["0 bypass", "1 resume", "2 off", "1 move-1", "2 move-0", "1 move-2", "1 move-00",
                    "1 1176-mon", "1 1176-rec", "2 insert-1176-mon", "3 1176-mon", "2 1176-mon\nstop",
                    "01 off", "1 save", "1 mode-rec", "recall-rec", "restore"] {
            assert!(!d.allows_input_fx(&format!("input-fx 0 {key}")), "{key}");
        }
        let baseline = d.status.clone();
        let slot = &mut d.status["input_fx"][0];
        slot["slots"][1]["editor"]["positions"][0] = json!(64);
        assert!(same_input_menu(&baseline["input_fx"], &d.status["input_fx"]));
        d.status["input_fx"][0]["saved_generation"] = json!(1);
        assert!(!same_input_menu(&baseline["input_fx"], &d.status["input_fx"]));
        d.status = baseline.clone();
        d.status["input_fx"][0]["slots"][1]["editor"]["generation"] = json!(9);
        assert!(!same_input_menu(&baseline["input_fx"], &d.status["input_fx"]));
        assert!(d.input_fx(0).unwrap().editor_for(8).is_none());
        d.status["input_fx"][0]["saved"] = json!("rec");
        assert!(d.allows_input_fx("input-fx 0 recall-rec"));
        d.status["input_fx"][0]["incomplete"] = json!(true);
        assert!(d.allows_input_fx("input-fx 0 restore"));
        assert!(!d.allows_input_fx("input-fx 0 save"));
        d.status["input_fx"][0]["placement_reason"] = json!("Source changed");
        assert!(d.allows_input_fx("input-fx 0 1 bypass"));
        for key in ["restore", "recall", "recall-rec", "0 resume", "0 move-1", "2 1176-mon"] {
            assert!(!d.allows_input_fx(&format!("input-fx 0 {key}")));
        }
        for bad in [Value::Null, json!({"active":"1176-rec","bypassed":true}), make(7, false)] {
            d.status = baseline.clone();
            d.status["input_fx"][0]["slots"][1] = bad;
            assert!(d.input_fx(0).is_none());
        }
        d.status = baseline;
        let slots = d.status["input_fx"][0]["slots"].as_array_mut().unwrap();
        slots.extend([make(9, false), make(10, true)]);
        assert!(!d.allows_input_fx("input-fx 0 3 insert-1176-mon"));
        assert!(!d.allows_input_fx("input-fx 0 4 1176-mon"));
        d.status["input_fx"][0]["bypassed"] = json!(false);
        assert!(d.input_fx(0).is_none());
    }

    #[test]
    fn input_editor_neve_accepts_only_eq_cells_and_no_meter_or_unison() {
        let editor = json!({"generation":3,"positions":[16384,16384,16384,16384,0],"pending":false,"reason":null});
        for key in ["neve88","neve88legacy"] {
            for (mode, suffix) in [("REC","rec"), ("MON","mon")] {
                let fx = InputEditor::parse(&editor,&format!("{key}-{suffix}"),mode).unwrap();
                assert!(fx.command(0, None).is_none());
                assert_eq!(fx.command(1,Some((4,1))).unwrap(),"input-control 1 3 set 4 1");
                assert!(fx.command(1,Some((4,2))).is_none());
                assert!(fx.command(1,Some((3,21823))).is_none());
                assert!(fx.command(1,Some((0,64))).is_none());
                assert_eq!(fx.command(0,Some((0,256))).unwrap(),"input-control 0 3 set 0 256");
            }
        }
        assert!(InputEditor::parse(&editor,"neve88-rec","MON").is_none());
        assert!(InputEditor::parse(&editor,"neve88-unison-rec","REC").is_none());
    }

    #[test]
    fn input_editor_accepts_only_live_confirmed_positions_and_keeps_meter_out_of_menu_identity() {
        let (tx, rx) = mpsc::channel();
        let mut d = Desktop {
            rx, status: Value::Null, close_pending: Cell::new(false), session: 0, menu_generation: 0, awaiting_start: false,
        };
        let mut status = json!({"phase":"ready","id":9,"input_fx":[null,{
            "active":"1176-mon","choices":[{"id":"1176-mon","name":"1176LN Legacy · MON"}],
            "editor":{"generation":12,"positions":[16384,20480,16384,21823,0],
                      "needle":null,"reason":null,"pending":false}
        }]});
        tx.send(status.clone()).unwrap();
        d.poll();
        let anchor = d.input_menu_id();
        let fx = d.input_fx(1).unwrap().editor.unwrap();
        assert_eq!(fx.command(1, None).unwrap(), "input-control 1 12 meter");
        assert_eq!(fx.command(1, Some((4,4))).unwrap(), "input-control 1 12 set 4 4");
        assert_eq!(fx.command(1, Some((0,16448))).unwrap(), "input-control 1 12 set 0 16448");
        for invalid in [(0,16384),(0,16447),(1,32769),(3,21824),(4,5),(5,0)] {
            assert!(fx.command(1, Some(invalid)).is_none());
        }
        for text in ["Adjusting effect…", "Panel busy"] {
            let mut in_flight = status.clone();
            let strip = &mut in_flight["input_fx"][1];
            strip["adjusting"] = json!(true);
            strip["reason"] = json!(text);
            strip["editor"]["reason"] = json!(text);
            tx.send(in_flight.clone()).unwrap();
            d.poll();
            let f = d.input_fx(1).unwrap();
            assert!(f.available("off") && !f.allows("off"));
            let edit = f.editor.unwrap();
            assert_eq!(edit.reason, None);
            assert!(edit.pending && !edit.enabled());
            assert!(edit.command(1, Some((4,4))).is_none());
            assert_eq!(d.input_menu_id(), anchor);
            in_flight["input_fx"][1]["editor"]["reason"] = json!("Change declined");
            tx.send(in_flight).unwrap();
            d.poll();
            assert_eq!(d.input_fx(1).unwrap().editor.unwrap().reason, Some("Change declined"));
        }
        let reason = json!("Turn input monitoring off first");
        status["input_fx"][1]["reason"] = reason.clone();
        status["input_fx"][1]["editor"]["reason"] = reason;
        tx.send(status.clone()).unwrap();
        d.poll();
        let monitor = d.input_fx(1).unwrap().editor.unwrap();
        assert_eq!(monitor.command(1, None).unwrap(), "input-control 1 12 meter");
        assert!(monitor.command(1, Some((4,4))).is_none());
        status["input_fx"][1]["reason"] = Value::Null;
        let editor = &mut status["input_fx"][1]["editor"];
        editor["reason"] = Value::Null;
        editor["sample"] = json!(17);
        editor["needle"] = json!(65536);
        editor["pending"] = json!(true);
        tx.send(status.clone()).unwrap();
        d.poll();
        let busy = d.input_fx(1).unwrap().editor.unwrap();
        assert_eq!(busy.needle, Some(65536));
        assert!(busy.command(1,None).is_none());
        assert!(busy.command(1, Some((0,64))).is_none());
        assert_eq!(d.input_menu_id(), anchor);
        status["input_fx"][1]["editor"]["generation"] = json!(13);
        tx.send(status).unwrap();
        d.poll();
        assert_ne!(d.input_menu_id(), anchor);
        let baseline = d.status.clone();
        for (key, bad) in [("generation",json!(0)),("generation",json!(4294967296u64)),
                           ("positions",json!([0,0,0,21824,0])),("positions",json!([0,0])),
                           ("pending",json!(0)),("reason",json!(""))] {
            d.status = baseline.clone();
            d.status["input_fx"][1]["editor"][key] = bad;
            assert!(d.input_fx(1).unwrap().editor.is_none());
        }
        for (key,bad) in [("unknown",json!(true)),("state",json!("pending")),("active",Value::Null)] {
            d.status = baseline.clone();
            d.status["input_fx"][1][key] = bad;
            assert!(d.input_fx(1).unwrap().editor.is_none());
        }
        drop(tx);
        d.poll();
        assert!(d.input_fx(1).is_none());
    }

    #[test]
    fn input_fx_menu_survives_volume_and_hints_but_expires_on_slot_or_phase_change() {
        let (tx, rx) = mpsc::channel();
        let mut d = Desktop {
            rx, status: Value::Null, close_pending: Cell::new(false), session: 0, menu_generation: 0, awaiting_start: false,
        };
        let mut status = json!({"phase":"ready", "id":1, "input_fx":[{
            "active":null, "choices":[{"id":"rec", "name":"Compressor · REC"}]
        }]});
        tx.send(status.clone()).unwrap();
        d.poll();
        let anchor = d.input_menu_id();
        status["id"] = json!(2);
        status["volume"] = json!(65);
        tx.send(status.clone()).unwrap();
        d.poll();
        assert_eq!(d.input_menu_id(), anchor);
        assert_eq!(d.id(), "desktop-2");
        assert!(d.allows_input_fx("input-fx 0 rec"));
        status["input_fx"][0]["reason"] = json!("Panel busy");
        tx.send(status.clone()).unwrap();
        d.poll();
        assert_eq!(d.input_menu_id(), anchor);
        assert!(!d.allows_input_fx("input-fx 0 rec"));
        status["input_fx"][0]["reason"] = Value::Null;
        for (name, state) in [("pending", InputFxState::Pending), ("declined", InputFxState::Declined)] {
            status["input_fx"][0]["state"] = json!(name);
            tx.send(status.clone()).unwrap();
            d.poll();
            assert_ne!(d.input_menu_id(), anchor);
            assert_eq!(d.input_fx(0).unwrap().state, state);
            assert!(!d.allows_input_fx("input-fx 0 rec"));
        }
        let previous = d.input_menu_id();
        tx.send(json!({"phase":"absent", "id":3})).unwrap();
        tx.send(json!({"phase":"starting", "id":4})).unwrap();
        tx.send(status).unwrap();
        d.poll();
        assert_ne!(d.input_menu_id(), previous);
    }

    #[test]
    fn input_fx_uses_only_the_selected_route_and_never_arms_a_bypassed_editor() {
        let (_tx, rx) = mpsc::channel();
        let mut d = Desktop {
            rx, status: json!({"phase":"ready", "id":12, "input_fx":[{
                "choices":[{"id":"1176-rec","name":"1176 · REC"},{"id":"1176-mon","name":"1176 · MON"},
                           {"id":"neve88-rec","name":"88RS · REC"},{"id":"neve88-mon","name":"88RS · MON"}],
                "mode":"mon", "bypassed":false, "active":null
            }]}), close_pending: Cell::new(false), session: 0, menu_generation: 0, awaiting_start: false,
        };
        let before = d.status["input_fx"].clone();
        let strip = d.input_fx(0).unwrap();
        assert_eq!(strip.titles().collect::<Vec<_>>(), [("1176-mon","1176"), ("neve88-mon","88RS")]);
        assert!(strip.allows("1176-mon") && strip.allows("mode-rec"));
        for key in ["1176-rec", "mode-mon", "off", "resume", "bypass"] { assert!(!strip.allows(key)); }
        d.status["input_fx"][0]["mode"] = json!("rec");
        assert!(!same_input_menu(&before, &d.status["input_fx"]));
        d.status["input_fx"][0]["active"] = json!("1176-mon");
        assert!(d.input_fx(0).is_none());
        d.status["input_fx"][0]["active"] = json!("1176-rec");
        d.status["input_fx"][0]["editor"] = json!({"generation":2,"positions":[0,0,0,0,0],
                "pending":false,"sample":0,"reason":null});
        let fx = d.input_fx(0).unwrap();
        assert!(fx.allows("bypass") && fx.allows("mode-mon") && fx.allows("neve88-rec"));
        for key in ["1176-mon", "1176-rec", "neve88-mon", "resume"] { assert!(!fx.allows(key)); }
        d.status["input_fx"][0]["placement_reason"] = json!("Hi-Z active");
        let fx = d.input_fx(0).unwrap();
        assert!(fx.allows("bypass") && fx.allows("off"));
        assert!(!fx.allows("mode-mon") && !fx.allows("neve88-rec"));
        d.status["input_fx"][0]["placement_reason"] = Value::Null;
        let live = d.status["input_fx"].clone();
        d.status["input_fx"][0]["bypassed"] = json!(true);
        assert!(!same_input_menu(&live, &d.status["input_fx"]));
        let bypass = d.input_fx(0).unwrap();
        assert!(bypass.allows("resume") && !bypass.allows("bypass"));
        assert!(!bypass.editor.unwrap().can_meter() && !bypass.editor.unwrap().enabled());
        d.status["input_fx"][0]["active"] = Value::Null;
        assert!(d.input_fx(0).is_none());
        d.status["input_fx"][0]["bypassed"] = json!(false);
        d.status["input_fx"][0]["choices"][0]["name"] = json!("1176 · MON");
        assert!(d.input_fx(0).is_none());
    }

    #[test]
    fn input_fx_validates_the_physical_slot_and_current_owner_choices() {
        let (_tx, rx) = mpsc::channel();
        let mut d = Desktop {
            rx, status: json!({"phase":"ready", "id":12, "input_fx":[null, {
                "choices":[{"id":"1176-rec", "name":"1176LN Legacy · REC"}, {"id":"eqp", "name":"Pultec"}],
                "active":null, "reason":null
            }]}), close_pending: Cell::new(false), session: 0, menu_generation: 0, awaiting_start: false,
        };
        assert!(d.input_fx(0).is_none());
        assert!(d.allows_input_fx("input-fx 1 1176-rec"));
        for action in ["input-fx 0 eqp", "input-fx 2 eqp", "input-fx 1 off", "input-fx 1 other",
                       "input-fx +1 eqp", "input-fx 1 eqp\nstop"] {
            assert!(!d.allows_input_fx(action));
        }
        d.status["input_fx"][1]["active"] = json!("1176-rec");
        assert!(d.allows_input_fx("input-fx 1 off"));
        assert!(!d.allows_input_fx("input-fx 1 eqp"));
        assert!(!d.allows_input_fx("input-fx 1 1176-rec"));
        d.status["input_fx"][1]["reason"] = json!("Busy");
        assert_eq!(d.input_fx(1).unwrap().reason, Some("Busy"));
        assert!(!d.allows_input_fx("input-fx 1 off"));
        d.status["input_fx"][1]["reason"] = Value::Null;
        d.status["input_fx"][1]["unknown"] = json!(true);
        assert!(d.input_fx(1).unwrap().unknown);
        assert!(!d.allows_input_fx("input-fx 1 off"));
        d.status["input_fx"][1]["unknown"] = json!(false);
        d.status["record"] = json!(true);
        assert!(!d.allows_input_fx("input-fx 1 off"));
        d.status["record"] = json!(false);
        d.status["phase"] = json!("lost");
        assert!(d.input_fx(1).is_none());
        d.status["phase"] = json!("ready");
        for id in ["", "1176-rec", "off", "é", "a b", "A", "stop\n"] {
            d.status["input_fx"][1]["choices"][1]["id"] = json!(id);
            assert!(d.input_fx(1).is_none());
        }
    }

    #[test]
    fn daw_title_follows_the_selected_key_and_explicit_activity() {
        let (_tx, rx) = mpsc::channel();
        let mut d = Desktop {
            rx, status: Value::Null, close_pending: Cell::new(false), session: 0, menu_generation: 0, awaiting_start: false,
        };
        d.status = json!({"phase":"absent", "daw":"off"});
        assert_eq!(d.daw_title(), Some("Tracking only"));
        d.status = json!({"phase":"ready", "daw":"gray", "active":true});
        assert_eq!(d.daw_title(), Some("Teletronix LA-2A Gray"));
        assert!(d.daw_active());
        for key in ["live", "gray,1176", "gray,1176,gray", "gray,1176,gray,eqp"] {
            d.status["daw"] = json!(key);
            assert_eq!(d.daw_title(), None);
        }
        d.status["daw"] = json!("gray");
        d.status["daw_dynamic"] = json!(true);
        assert_eq!(d.daw_title(), None);
        assert!(d.daw_active());
        d.status["unavailable"] = json!(true);
        assert!(d.daw_unavailable() && !d.daw_active());
        d.status = json!({"phase":"ready", "daw":"silver", "active":false});
        assert_eq!(d.daw_title(), Some("Teletronix LA-2A Silver"));
        assert!(!d.daw_active());
        d.status["daw"] = json!("unknown");
        assert_eq!(d.daw_title(), None);
    }

    #[test]
    fn direct_warning_clears_on_absence_even_with_the_previous_diagnostic() {
        let (tx, rx) = mpsc::channel();
        let mut desktop = Desktop {
            rx, status: Value::Null, close_pending: Cell::new(false), session: 0, menu_generation: 0, awaiting_start: false,
        };
        for (phase, detail, expected) in [
            ("hold", "direct", true), ("error", "direct", true), ("error", "busy", false),
            ("absent", "direct", false),
            ("ready", "direct", false), ("closed", "direct", false),
        ] {
            tx.send(json!({"phase":phase, "detail":detail})).unwrap();
            assert!(desktop.poll());
            assert_eq!(desktop.direct_warning(), expected);
        }
    }

    #[test]
    fn desktop_reports_each_default_even_if_muted_or_unselected() {
        let (tx, rx) = mpsc::channel();
        let mut desktop = Desktop {
            rx, status: Value::Null, close_pending: Cell::new(false), session: 0, menu_generation: 0, awaiting_start: false,
        };
        for (msg, routes) in [
            (json!({"phase":"ready","input_selected":true,"output_selected":false,"volume":0,"muted":true}),
             (Some(true), Some(false))),
            (json!({"phase":"select","input_selected":false,"output_selected":true}), (Some(false), Some(true))),
            (json!({"phase":"ready","volume":42,"muted":true}), (None, Some(true))),
            (json!({"phase":"closed"}), (None, None)),
        ] {
            tx.send(msg).unwrap();
            assert!(desktop.poll());
            assert_eq!(desktop.default_routes(), routes);
        }
    }

    #[test]
    fn desktop_input_follows_each_ready_message_independently_of_detail() {
        let (tx, rx) = mpsc::channel();
        let mut desktop = Desktop {
            rx, status: Value::Null, close_pending: Cell::new(false), session: 0, menu_generation: 0, awaiting_start: false,
        };
        for (mut status, expected) in [
            (
                json!({"input_selected": true, "input_muted": false, "input_volume": [0, 125]}),
                Some(DesktopInput::Levels { left: 0, right: 125 }),
            ),
            (json!({"input_selected": true, "input_muted": true}), Some(DesktopInput::Muted)),
            (json!({"input_selected": false}), Some(DesktopInput::Unassigned)),
            (json!({}), None),
            (json!({"input_selected": true, "input_muted": false, "input_volume": [50]}), None),
            (json!({"input_selected": true, "input_muted": false, "input_volume": [50, 1000]}), None),
            (json!({"input_selected": false, "record": true}), None),
        ] {
            status["phase"] = json!("ready");
            status["detail"] = json!("other_sink");
            tx.send(status).unwrap();
            assert!(desktop.poll());
            assert_eq!(desktop.input(), expected);
        }
    }

    #[test]
    fn only_a_completed_teardown_and_new_start_advance_the_control_session() {
        let (tx, rx) = mpsc::channel();
        let mut desktop = Desktop {
            rx, status: Value::Null, close_pending: Cell::new(false), session: 0, menu_generation: 0, awaiting_start: false,
        };
        for (phases, expected) in [
            (&["ready"][..], Some(0)),
            (&["error", "starting", "ready"], Some(0)),
            (&["closed", "ready"], None),
            (&["starting", "ready"], Some(1)),
            (&["absent", "detected", "starting", "select"], None),
            (&["ready"], Some(2)),
            (&["interrupt"], None),
        ] {
            for phase in phases { tx.send(json!({"phase": phase})).unwrap(); }
            assert!(desktop.poll());
            assert_eq!(desktop.control_session(), expected);
        }
    }

    #[test]
    fn attached_close_waits_only_for_a_panel_receipt() {
        let (tx, rx) = mpsc::channel();
        let mut desktop = Desktop {
            rx, status: Value::Null, close_pending: Cell::new(false), session: 0, menu_generation: 0, awaiting_start: false,
        };
        tx.send(json!({"phase":"ready", "id":1, "attached":true})).unwrap();
        assert!(desktop.poll());
        assert_eq!(desktop.control_session(), Some(0));
        assert!(!desktop.request_close(true));
        assert_eq!(desktop.control_session(), None);
        tx.send(json!({"phase":"ready", "id":2})).unwrap();
        assert!(desktop.poll());
        assert!(desktop.close_pending());
        assert!(desktop.request_close(false));
        assert_eq!(desktop.phase(), "ready");
        assert_eq!(desktop.control_session(), None);
    }

    #[test]
    fn attached_owner_eof_revokes_controls_and_preserves_a_pending_close() {
        for closing in [false, true] {
            let (tx, rx) = mpsc::channel();
            let mut desktop = Desktop {
                rx, status: json!({"phase":"ready", "id":1, "attached":true, "rate":48000}),
                close_pending: Cell::new(false), session: 0, menu_generation: 0, awaiting_start: false,
            };
            if closing { assert!(!desktop.request_close(true)); }
            drop(tx);
            assert!(desktop.poll());
            assert_eq!(desktop.phase(), "lost");
            assert_eq!(desktop.sample_rate(), None);
            assert_eq!(desktop.close_pending(), closing);
            assert_eq!(desktop.control_session(), None);
            assert!(desktop.request_close(false));
        }
    }

    #[test]
    fn owner_eof_keeps_monitor_uncertainty_only_if_the_device_was_present() {
        for phase in ["hold", "error", "absent"] {
            let (tx, rx) = mpsc::channel();
            let mut desktop = Desktop {
                rx, status: Value::Null, close_pending: Cell::new(false), session: 0, menu_generation: 0, awaiting_start: false,
            };
            tx.send(json!({"phase":phase, "attached":true, "detail":"direct", "phantom_uncertain":true})).unwrap();
            drop(tx);
            assert!(desktop.poll());
            assert_eq!(desktop.direct_warning(), phase != "absent");
            assert_eq!(desktop.phantom_warning(), phase != "absent");
            assert_eq!(desktop.phase(), "lost");
            assert_eq!(desktop.control_session(), None);
        }
    }

    #[test]
    fn close_waits_for_the_owner_even_when_parked() {
        let (tx, rx) = mpsc::channel();
        let mut desktop = Desktop { rx, status: Value::Null, close_pending: Cell::new(false), session: 0, menu_generation: 0, awaiting_start: false };
        for phase in ["finish", "interrupt", "stopping"] {
            tx.send(json!({"phase": phase, "parked": true})).unwrap();
            assert!(desktop.poll());
            assert!(!desktop.request_close(false));
            assert!(!desktop.request_close(false));
            assert!(desktop.close_pending());
        }
        tx.send(json!({"phase": "closed"})).unwrap();
        drop(tx);
        assert!(desktop.poll());
        assert_eq!(desktop.phase(), "closed");
        assert!(desktop.close_pending());
        assert!(desktop.request_close(false));
    }

    #[test]
    fn idle_or_disconnected_window_does_not_start_a_handoff() {
        let (tx, rx) = mpsc::channel();
        let mut desktop = Desktop { rx, status: Value::Null, close_pending: Cell::new(false), session: 0, menu_generation: 0, awaiting_start: false };
        for phase in ["absent", "detected", "observer", "closed", "error", "lost", "hold"] {
            tx.send(json!({"phase": phase})).unwrap();
            assert!(desktop.poll());
            assert!(desktop.request_close(false));
            assert!(!desktop.close_pending());
        }
    }
}
