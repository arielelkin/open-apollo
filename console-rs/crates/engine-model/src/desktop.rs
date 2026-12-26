//! A graphical front end for a local session owner. Status comes from
//! the parent on stdin. The mixer connection remains strictly read-only.
use std::io::{BufRead, Write};
use std::sync::mpsc::{self, Receiver, TryRecvError};

use serde_json::Value;
use super::EngineMixer;

pub struct Desktop {
    rx: Receiver<Value>,
    status: Value,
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
        Self { rx, status: Value::Null }
    }

    pub(crate) fn poll(&mut self) -> bool {
        let mut changed = false;
        loop {
            match self.rx.try_recv() {
                Ok(status) => {
                    self.status = status;
                    changed = true;
                }
                Err(TryRecvError::Disconnected) if self.phase() != "lost" => {
                    self.status = serde_json::json!({"phase": "lost"});
                    return true;
                }
                _ => return changed,
            }
        }
    }

    pub fn phase(&self) -> &str {
        self.status["phase"].as_str().unwrap_or("waiting")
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

    pub fn recording(&self) -> bool {
        self.status["record"].as_bool().unwrap_or(false)
    }

    pub fn monitor_available(&self) -> bool {
        self.status["monitor_available"].as_bool().unwrap_or(false)
    }

    pub fn can_disconnect(&self) -> bool {
        self.phase() == "interrupt" || self.status["parked"] == true
    }

    pub fn volume(&self) -> Option<(u64, bool)> {
        Some((self.status["volume"].as_u64()?, self.status["muted"].as_bool()?))
    }

    pub fn request(&self, action: &str) {
        if matches!(action, "record" | "connect" | "sound" | "stop"
                    | "off" | "down" | "up" | "mute" | "unmute") {
            let _ = writeln!(std::io::stdout().lock(), "{} {action}", self.id());
        }
    }

    /// The window close button requests the regular handoff. Only a
    /// confirmed idle window can exit without losing its session owner.
    pub fn request_close(&self) -> bool {
        if matches!(self.phase(), "waiting" | "absent" | "idle" | "closed" | "error" | "lost" | "hold") {
            return true;
        }
        self.request("stop");
        false
    }
}

impl EngineMixer {
    pub fn with_desktop(mut self, enabled: bool) -> Self {
        if enabled && self.panel_only && self.monitor_client.is_none() {
            self.desktop = Some(Desktop::open());
        }
        self
    }

    pub fn desktop(&self) -> Option<&Desktop> {
        self.desktop.as_ref()
    }
}
