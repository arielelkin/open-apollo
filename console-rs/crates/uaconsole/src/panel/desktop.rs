//! The mixer stays on screen for the lifetime of the desktop window.
//! Render device and routing state, never free-form instructions from the owner.
use super::*;
use engine_model::Desktop;
use rack::{Control, ControlId};

fn button(ui: &mut Ui, s: &Desktop, r: Rect, action: &str, text: &str, main: bool) {
    ui.fill(r, if main { GREEN } else { LINE });
    label(ui, r, text, 15.0, if main { BASE } else { TEXT }, Align::Center);
    ui.hit(r, ControlId { strip: s.id().into(), control: Control::Desktop(action.into()) }, HitKind::Tap);
}

fn disabled(ui: &mut Ui, r: Rect, text: &str) {
    ui.fill(r, CARD);
    label(ui, r, text, 15.0, DIM, Align::Center);
}

pub fn status(ui: &mut Ui, s: &Desktop, live: bool) {
    let state = match s.phase() {
        "idle" => "Available",
        "starting" => "Connecting…",
        "select" => "Audio routing",
        "ready" if live => "Connected",
        "ready" => "Waiting for data",
        "finish" if !s.can_disconnect() => "Disconnect pending",
        "finish" | "stopping" => "Disconnecting…",
        "closed" => "Disconnected",
        "error" => "Connection failed",
        "hold" => "Driver active",
        "interrupt" => "Audio interrupted",
        "lost" => "Connection lost",
        _ => "Offline",
    };
    let tint = if live && s.phase() == "ready" { GREEN } else { DIM };
    if let Some(rate) = s.sample_rate().filter(|_| live) {
        label(ui, Rect::new(609.0, 31.0, 140.0, 34.0),
              &format!("{} kHz", rate as f64 / 1000.0), 14.0, DIM, Align::Right);
    }
    label(ui, Rect::new(755.0, 31.0, 177.0, 34.0), state, 16.0, tint, Align::Right);
}

pub fn transport(ui: &mut Ui, s: &Desktop, live: bool) {
    let r = |x, w| Rect::new(x, 502.0, w, 44.0);
    if matches!(s.phase(), "finish" | "interrupt") {
        // This space is never used by volume, routing or connection buttons.
        // An interruption may arrive between two clicks on those controls.
        let text = if s.recording() { "Recording stopped" } else { "Speakers off" };
        let confirm = r(358.0, 188.0);
        if s.can_disconnect() {
            button(ui, s, confirm, "off", text, false);
        } else {
            disabled(ui, confirm, text);
        }
        return;
    }
    if s.phase() == "idle" && s.monitor_available() {
        let mode = if s.recording() { "☑  Recording mode" } else { "☐  Recording mode" };
        button(ui, s, r(28.0, 198.0), "record", mode, false);
    } else if s.phase() == "select" {
        let routing = match s.routes() {
            (false, false) => "System input and output unassigned",
            (false, true) => "System input unassigned",
            (true, false) => "System output unassigned",
            (true, true) => "System audio levels",
        };
        label(ui, r(28.0, 520.0), routing, 15.0, DIM, Align::Left);
    } else if s.recording() && matches!(s.phase(), "ready" | "idle") {
        label(ui, r(28.0, 520.0), "Recording mode", 15.0, DIM, Align::Left);
    } else if let Some((level, muted)) = s.volume().filter(|_| s.phase() == "ready") {
        label(ui, r(28.0, 124.0), &format!("Desktop {level}%"), 14.0, TEXT, Align::Left);
        // Desktop mute is independent of panel telemetry. Allow silencing
        // during a gap without offering a level increase or unmute.
        if live {
            button(ui, s, r(154.0, 41.0), "down", "−", false);
            button(ui, s, r(200.0, 41.0), "up", "+", false);
        }
        if live || !muted {
            button(ui, s, r(246.0, 102.0), if muted { "unmute" } else { "mute" },
                   if muted { "Unmute" } else { "Mute" }, muted);
        }
    }

    if matches!(s.phase(), "idle" | "absent" | "select" | "ready") {
        button(ui, s, r(556.0, 192.0), "sound", "Sound Settings", false);
    }
    let connection = r(761.0, 171.0);
    match s.phase() {
        "absent" | "waiting" => disabled(ui, connection, "Connect"),
        "idle" => button(ui, s, connection, "connect", "Connect", true),
        "ready" | "select" => button(ui, s, connection, "stop", "Disconnect", false),
        _ => {}
    }
}
