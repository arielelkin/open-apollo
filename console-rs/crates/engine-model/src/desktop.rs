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

/// One physical input's confirmed insert and the choices offered by its owner.
#[derive(Debug, PartialEq)]
pub struct InputFx<'a> {
    pub editor: Option<InputEditor<'a>>,
    pub active: Option<&'a str>,
    /// Only owners with a separate monitor/print selector publish this.
    pub mode: Option<&'a str>,
    pub bypassed: bool,
    pub choices: Vec<(&'a str, &'a str)>,
    pub reason: Option<&'a str>,
    /// Blocks placement or restoration without trapping an existing insert.
    pub placement_reason: Option<&'a str>,
    pub state: InputFxState,
    /// The last confirmed state no longer describes the live DSP reliably.
    pub unknown: bool,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum InputEffect {
    Legacy1176,
    Neve88Legacy,
    Neve88,
}

impl InputEffect {
    pub fn title(self) -> &'static str {
        match self {
            Self::Legacy1176 => "1176LN Legacy",
            Self::Neve88Legacy => "Neve 88RS Legacy",
            Self::Neve88 => "Neve 88RS",
        }
    }

    pub fn stride(self) -> u32 {
        if self == Self::Legacy1176 { 64 } else { 256 }
    }

    pub fn last_step(self) -> u32 {
        if self == Self::Legacy1176 { 4 } else { 1 }
    }

    pub fn quantize(self, k: usize, value: f64) -> u32 {
        if k == 4 { return (value.clamp(0., 1.) * self.last_step() as f64).round() as u32; }
        let raw = (value.clamp(0., 1.) * 32768.).round() as u32;
        let stride = self.stride();
        let cell = (raw + stride/2) / stride * stride;
        if self == Self::Legacy1176 && k == 3 && cell == 21824 { 21823 } else { cell }
    }

    fn valid(self, k: usize, target: u32) -> bool {
        match k {
            0..=3 => self.quantize(k, target as f64 / 32768.) == target,
            4 => target <= self.last_step(),
            _ => false,
        }
    }
}

/// Confirmed positions on the physical insert, in wire order.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct InputEditor<'a> {
    pub effect: InputEffect,
    pub bypassed: bool,
    pub generation: u32,
    pub positions: [u32; 5],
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
        let effect = match name {
            "1176" => InputEffect::Legacy1176,
            "neve88legacy" => InputEffect::Neve88Legacy,
            "neve88" => InputEffect::Neve88,
            _ => return None,
        };
        let number = |v: &Value| u32::try_from(v.as_u64()?).ok();
        let generation = number(&editor["generation"])?;
        let mut positions = [0; 5];
        let values = editor["positions"].as_array()?;
        if generation == 0 || values.len() != positions.len() { return None; }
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
        Some(Self { effect, generation, positions, needle, sample, pending, reason, mode, bypassed: false })
    }

    pub fn enabled(&self) -> bool {
        !self.bypassed && !self.pending && self.reason.is_none()
    }

    /// Read-only monitoring still has live gain reduction. A pending
    /// control transaction takes priority over meter reads.
    pub fn can_meter(&self) -> bool {
        self.effect == InputEffect::Legacy1176 && !self.pending && !self.bypassed
    }

    fn command(&self, index: usize, edit: Option<(usize, u32)>) -> Option<String> {
        let suffix = match edit {
            Some((k, target)) if self.enabled() && self.effect.valid(k, target) && self.positions[k] != target =>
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

    pub fn allows(&self, key: &str) -> bool {
        if self.unknown || self.state != InputFxState::Idle || self.reason.is_some() {
            return false;
        }
        if self.placement_reason.is_some() && !matches!(key, "off" | "bypass") {
            return false;
        }
        match key {
            "off" => self.active.is_some(),
            "bypass" | "resume" => self.mode.is_some() && self.active.is_some()
                && self.bypassed == (key == "resume"),
            "mode-rec" | "mode-mon" => {
                let target = &key[5..];
                self.mode.is_some_and(|mode| mode != target)
                    && self.choices.iter().any(|(id, _)| id.rsplit_once('-').is_some_and(|(title, mode)| {
                        mode == target && self.active.is_none_or(|k| k.rsplit_once('-').is_some_and(|p| p.0 == title))
                    }))
            }
            _ => (self.active.is_none() || self.mode.is_some()) && self.active != Some(key)
                && self.titles().any(|(id, _)| id == key),
        }
    }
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
                    self.status = serde_json::json!({"phase": "lost", "attached": self.attached()});
                    if direct {
                        self.status["detail"] = Value::String("direct".into());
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

    pub(crate) fn control_session(&self) -> Option<u64> {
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
        matches!(self.phase(), "hold" | "error" | "absent" | "lost") && self.detail() == Some("direct")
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
        static CLASSICS: std::sync::LazyLock<Value> = std::sync::LazyLock::new(|| {
            serde_json::from_str(include_str!("../../../../vst3/classics.json")).unwrap()
        });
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

    pub fn input_fx(&self, index: usize) -> Option<InputFx<'_>> {
        if !self.has_input_fx() { return None; }
        let slot = self.status.get("input_fx")?.get(index)?;
        let offered = slot.get("choices")?.as_array()?;
        if offered.len() > 8 { return None; }
        let mut choices = Vec::with_capacity(offered.len());
        for choice in offered {
            let id = choice["id"].as_str()?;
            if id.is_empty() || matches!(id, "off" | "bypass" | "resume" | "mode-rec" | "mode-mon")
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
        let reason = match &slot["reason"] {
            _ if unknown => Some("Insert state unknown"),
            Value::Null if state == InputFxState::Pending => Some("Changing insert…"),
            Value::Null if state == InputFxState::Declined => Some("Change declined"),
            Value::Null if self.recording() => Some("Recording in progress"),
            Value::Null if choices.is_empty() => Some("No plug-ins available"),
            Value::Null => None,
            value => Some(caption(value)?),
        };
        let editor = active.filter(|_| !unknown && state != InputFxState::Pending)
            .and_then(|key| choices.iter().find(|&&(id, _)| id == key)
                .and_then(|&(_, name)| name.rsplit_once(" · "))
                .and_then(|(_, mode)| InputEditor::parse(&slot["editor"], key, mode)))
            .map(|editor| InputEditor { bypassed, ..editor });
        let placement_reason = match &slot["placement_reason"] {
            Value::Null => None,
            value => Some(caption(value)?),
        };
        Some(InputFx { active, mode, bypassed, choices, reason, placement_reason, unknown, state, editor })
    }

    pub fn request_input_control(&self, index: usize, generation: u32, edit: Option<(usize, u32)>) -> bool {
        if let Some(editor) = self.input_fx(index).and_then(|fx| fx.editor)
            && editor.generation == generation && !self.recording()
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
        index.parse::<usize>().ok().filter(|i| i.to_string() == index)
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
        old.is_object() == new.is_object() && old["editor"]["generation"] == new["editor"]["generation"] &&
            ["choices", "active", "mode", "bypassed", "state", "unknown"].iter()
                .all(|&key| old.get(key) == new.get(key))
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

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
    fn direct_warning_only_survives_an_unconfirmed_shutdown() {
        let (tx, rx) = mpsc::channel();
        let mut desktop = Desktop {
            rx, status: Value::Null, close_pending: Cell::new(false), session: 0, menu_generation: 0, awaiting_start: false,
        };
        for (phase, detail, expected) in [
            ("hold", "direct", true), ("error", "direct", true), ("error", "busy", false),
            ("absent", "direct", true),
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
    fn terminal_monitor_uncertainty_survives_attached_owner_eof() {
        for phase in ["hold", "error", "absent"] {
            let (tx, rx) = mpsc::channel();
            let mut desktop = Desktop {
                rx, status: Value::Null, close_pending: Cell::new(false), session: 0, menu_generation: 0, awaiting_start: false,
            };
            tx.send(json!({"phase":phase, "attached":true, "detail":"direct"})).unwrap();
            drop(tx);
            assert!(desktop.poll());
            assert!(desktop.direct_warning());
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
