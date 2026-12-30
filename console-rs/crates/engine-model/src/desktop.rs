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
    pub active: Option<&'a str>,
    pub choices: Vec<(&'a str, &'a str)>,
    pub reason: Option<&'a str>,
    pub state: InputFxState,
    /// The last confirmed state no longer describes the live DSP reliably.
    pub unknown: bool,
}

impl InputFx<'_> {
    /// Replacing an insert takes two explicit steps. The first is removal.
    pub fn allows(&self, key: &str) -> bool {
        !self.unknown && self.state == InputFxState::Idle && self.reason.is_none() && match self.active {
            Some(_) => key == "off",
            None => self.choices.iter().any(|&(id, _)| id == key),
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
                Ok(status) => {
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
                    self.status = serde_json::json!({"phase": "lost"});
                    changed = true;
                    break;
                }
                _ => break,
            }
        }
        // The owner ignores stale requests. A routing or volume update can
        // supersede our stop, so request it again for the latest revision.
        if changed && self.close_pending.get() {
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

    pub fn phase(&self) -> &str {
        self.status["phase"].as_str().unwrap_or("waiting")
    }

    pub fn detail(&self) -> Option<&str> {
        self.status["detail"].as_str()
    }

    pub fn direct_warning(&self) -> bool {
        matches!(self.phase(), "hold" | "error" | "absent") && self.detail() == Some("direct")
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
            if id.is_empty() || id == "off" || choices.iter().any(|&(k, _)| k == id)
                || !id.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'_' | b'-'))
            { return None; }
            choices.push((id, caption(&choice["name"])?));
        }
        let active = match slot.get("active")? {
            Value::Null => None,
            key => Some(key.as_str().filter(|&k| choices.iter().any(|&(id, _)| k == id))?),
        };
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
        Some(InputFx { active, choices, reason, unknown, state })
    }

    fn allows_input_fx(&self, action: &str) -> bool {
        let Some((index, key)) = action.strip_prefix("input-fx ").and_then(|s| s.split_once(' ')) else {
            return false;
        };
        index.parse::<usize>().ok().filter(|i| i.to_string() == index)
            .and_then(|i| self.input_fx(i)).is_some_and(|slot| slot.allows(key))
    }

    pub fn request(&self, action: &str) {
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
    pub fn request_close(&self) -> bool {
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
        old.is_object() == new.is_object() &&
            ["choices", "active", "state", "unknown"].iter().all(|&key| old.get(key) == new.get(key))
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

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
    fn close_waits_for_the_owner_even_when_parked() {
        let (tx, rx) = mpsc::channel();
        let mut desktop = Desktop { rx, status: Value::Null, close_pending: Cell::new(false), session: 0, menu_generation: 0, awaiting_start: false };
        for phase in ["finish", "interrupt", "stopping"] {
            tx.send(json!({"phase": phase, "parked": true})).unwrap();
            assert!(desktop.poll());
            assert!(!desktop.request_close());
            assert!(!desktop.request_close());
            assert!(desktop.close_pending());
        }
        tx.send(json!({"phase": "closed"})).unwrap();
        drop(tx);
        assert!(desktop.poll());
        assert_eq!(desktop.phase(), "closed");
        assert!(desktop.close_pending());
        assert!(desktop.request_close());
    }

    #[test]
    fn idle_or_disconnected_window_does_not_start_a_handoff() {
        let (tx, rx) = mpsc::channel();
        let mut desktop = Desktop { rx, status: Value::Null, close_pending: Cell::new(false), session: 0, menu_generation: 0, awaiting_start: false };
        for phase in ["absent", "detected", "observer", "closed", "error", "lost", "hold"] {
            tx.send(json!({"phase": phase})).unwrap();
            assert!(desktop.poll());
            assert!(desktop.request_close());
            assert!(!desktop.close_pending());
        }
    }
}
