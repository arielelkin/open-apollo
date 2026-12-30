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

pub struct Desktop {
    rx: Receiver<Value>,
    status: Value,
    close_pending: Cell<bool>,
    // Desktop status revisions can change on every volume update. Only a
    // completed teardown followed by a new start identifies another session.
    session: u64,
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
        Self { rx, status: Value::Null, close_pending: Cell::new(false), session: 0, awaiting_start: false }
    }

    pub(crate) fn poll(&mut self) -> bool {
        let mut changed = false;
        loop {
            match self.rx.try_recv() {
                Ok(status) => {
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

    pub fn live_inserts(&self) -> Option<bool> {
        self.status["live_inserts"].as_bool()
    }

    /// Only known keys get a label. The parent cannot supply display text.
    pub fn daw_title(&self) -> Option<&'static str> {
        static CLASSICS: std::sync::LazyLock<Value> = std::sync::LazyLock::new(|| {
            serde_json::from_str(include_str!("../../../../vst3/classics.json")).unwrap()
        });
        let selection = self.status["daw"].as_str()?;
        if selection.contains(',') {
            let known = |key: &str| key == "1176" || CLASSICS.get(key).is_some();
            if self.phase() != "ready" || !selection.split(',').all(known) {
                return None;
            }
            return match selection.split(',').count() {
                2 => Some("2 DAW inserts"),
                3 => Some("3 DAW inserts"),
                4 => Some("4 DAW inserts"),
                _ => None,
            };
        }
        match selection {
            "off" if self.phase() == "absent" => Some("Tracking only"),
            "live" => Some("DAW plug-ins"),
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

    pub fn request(&self, action: &str) {
        if matches!(action, "stop" | "off" | "down" | "up" | "mute" | "unmute")
            || (matches!(action, "insert-prev" | "insert-next") && self.phase() == "absent"
                && self.daw_title().is_some())
            || (action == "legacy1176" && self.phase() == "absent" && self.legacy_1176().is_some())
            || (action == "toggle-inserts" && self.phase() == "absent" && self.live_inserts().is_some())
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

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn daw_title_follows_the_selected_key_and_explicit_activity() {
        let (_tx, rx) = mpsc::channel();
        let mut d = Desktop {
            rx, status: Value::Null, close_pending: Cell::new(false), session: 0, awaiting_start: false,
        };
        d.status = json!({"phase":"absent", "daw":"off"});
        assert_eq!(d.daw_title(), Some("Tracking only"));
        d.status = json!({"phase":"absent", "live_inserts":false});
        assert_eq!(d.live_inserts(), Some(false));
        d.status = json!({"phase":"ready", "daw":"live", "active":true});
        assert_eq!(d.daw_title(), Some("DAW plug-ins"));
        assert!(d.daw_active());
        d.status = json!({"phase":"ready", "daw":"gray", "active":true});
        assert_eq!(d.daw_title(), Some("Teletronix LA-2A Gray"));
        assert!(d.daw_active());
        for pair in ["1176,1176", "gray,1176"] {
            d.status["daw"] = json!(pair);
            assert_eq!(d.daw_title(), Some("2 DAW inserts"));
        }
        d.status["daw"] = json!("gray,1176,gray");
        assert_eq!(d.daw_title(), Some("3 DAW inserts"));
        d.status["daw"] = json!("gray,1176,gray,eqp");
        assert_eq!(d.daw_title(), Some("4 DAW inserts"));
        for invalid in ["gray,unsupported", "1176,,gray", "1176,gray,gray,eqp,eqp"] {
            d.status["daw"] = json!(invalid);
            assert_eq!(d.daw_title(), None);
        }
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
            rx, status: Value::Null, close_pending: Cell::new(false), session: 0, awaiting_start: false,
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
            rx, status: Value::Null, close_pending: Cell::new(false), session: 0, awaiting_start: false,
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
            rx, status: Value::Null, close_pending: Cell::new(false), session: 0, awaiting_start: false,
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
            rx, status: Value::Null, close_pending: Cell::new(false), session: 0, awaiting_start: false,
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
        let mut desktop = Desktop { rx, status: Value::Null, close_pending: Cell::new(false), session: 0, awaiting_start: false };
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
        let mut desktop = Desktop { rx, status: Value::Null, close_pending: Cell::new(false), session: 0, awaiting_start: false };
        for phase in ["absent", "detected", "observer", "closed", "error", "lost", "hold"] {
            tx.send(json!({"phase": phase})).unwrap();
            assert!(desktop.poll());
            assert!(desktop.request_close());
            assert!(!desktop.close_pending());
        }
    }
}
