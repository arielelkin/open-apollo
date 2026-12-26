//! Session controls share the existing front panel and its hit testing.
use super::*;
use engine_model::Desktop;
use rack::{Control, ControlId};

fn button(ui: &mut Ui, s: &Desktop, r: Rect, action: &str, text: &str, main: bool) {
    ui.fill(r, if main { GREEN } else { LINE });
    label(ui, r, text, 15.0, if main { BASE } else { TEXT }, Align::Center);
    ui.hit(r, ControlId { strip: s.id().into(), control: Control::Desktop(action.into()) }, HitKind::Tap);
}

pub fn show_panel(s: &Desktop, live: bool) -> bool {
    live && matches!(s.phase(), "ready" | "select" | "finish")
}

pub fn setup(ui: &mut Ui, s: &Desktop) {
    label(ui, Rect::new(73.0, 28.0, 620.0, 40.0), "Apollo Twin MkII  ·  Beta", 23.0, TEXT, Align::Left);
    label(ui, Rect::new(666.0, 31.0, 266.0, 34.0), "48 kHz    /    STEREO", 12.0, GREEN, Align::Right);
    ui.fill(Rect::new(28.0, 86.0, 904.0, 1.0), LINE);
    if s.phase() == "idle" {
        label(ui, Rect::new(28.0, 109.0, 900.0, 48.0), "Start a desktop session", 29.0, TEXT, Align::Left);
        for (x, title, route, description, action, cta) in [
            (28.0, "Playback", "DESKTOP   →   MON L / R", "Use your usual music and browser apps.", "play", "Set up playback"),
            (490.0, "Recording", "LINE 1 / 2   →   DESKTOP", "Record both inputs in Ardour or another DAW.", "record", "Set up recording"),
        ] {
            ui.fill(Rect::new(x, 183.0, 442.0, 267.0), CARD);
            label(ui, Rect::new(x + 24.0, 208.0, 394.0, 24.0), route, 12.0, GREEN, Align::Left);
            label(ui, Rect::new(x + 24.0, 250.0, 394.0, 35.0), title, 25.0, TEXT, Align::Left);
            label(ui, Rect::new(x + 24.0, 296.0, 394.0, 30.0), description, 15.0, DIM, Align::Left);
            button(ui, s, Rect::new(x + 24.0, 376.0, 394.0, 48.0), action, cta, true);
        }
        label(ui, Rect::new(28.0, 477.0, 904.0, 31.0), "Direct monitoring starts off. Both LINE inputs remain available.", 16.0, TEXT, Align::Left);
        label(ui, Rect::new(28.0, 511.0, 904.0, 25.0), s.message(), 14.0, DIM, Align::Left);
        return;
    }
    if s.phase() == "setup" {
        let title = if s.recording() { "Check your LINE inputs" } else { "Check your monitor outputs" };
        label(ui, Rect::new(28.0, 110.0, 904.0, 44.0), title, 29.0, TEXT, Align::Left);
        ui.fill(Rect::new(28.0, 177.0, 904.0, 234.0), CARD);
        let leads = if s.recording() {
            "Rear LINE 1/2 only. Stop the source. Disconnect all outputs, headphones, XLR and Hi-Z."
        } else {
            "Use MON L/R only. Leave inputs and headphones empty. Keep both power switches in reach."
        };
        for (i, line) in [
            "Save your work, pause media and power both speakers off.",
            leads,
            "Start with a freshly powered Apollo. Select LINE, low gains, 48V and LINK off.",
            "Select MON, mute it red and turn it down to minimum. ALT, DIM and MONO must be off.",
            "Other sound devices will be muted. Keep this window open until disconnection finishes.",
        ].iter().enumerate() {
            let y = 195.0 + 41.0 * i as f32;
            ui.fill(Rect::new(55.0, y + 14.0, 6.0, 6.0), GREEN);
            label(ui, Rect::new(79.0, y, 834.0, 34.0), line, 16.0, TEXT, Align::Left);
        }
        label(ui, Rect::new(28.0, 427.0, 904.0, 30.0), s.message(), 15.0, AMBER, Align::Left);
        button(ui, s, Rect::new(28.0, 486.0, 168.0, 50.0), "cancel", "Back", false);
        button(ui, s, Rect::new(580.0, 486.0, 352.0, 50.0), "connect", "Speakers off, connect Apollo", true);
        return;
    }
    let (title, tint) = match s.phase() {
        "closed" => ("Apollo disconnected", GREEN),
        "error" => ("Session stopped", AMBER),
        "hold" => ("Keep the Apollo connected", RED),
        "interrupt" => ("Audio interrupted", RED),
        "lost" => ("Session manager disconnected", RED),
        "finish" => ("Stop audio and turn off both speakers", AMBER),
        "stopping" => ("Disconnecting Apollo", TEXT),
        "ready" => ("Waiting for live panel data", AMBER),
        "select" => ("Select Apollo in Sound Settings", TEXT),
        "waiting" => ("Waiting for the desktop session", DIM),
        _ => ("Connecting Apollo", TEXT),
    };
    label(ui, Rect::new(28.0, 191.0, 904.0, 56.0), title, 29.0, tint, Align::Center);
    let msg = match s.phase() {
        "lost" => "Switch speakers off and mute MON at minimum. Leave Apollo connected.",
        "ready" => "Keep speakers off until the live readings appear.",
        "finish" => "Wait for disconnection before touching cables or switching off the Apollo.",
        "select" => "Choose the Apollo for output and input.",
        _ => s.message(),
    };
    label(ui, Rect::new(28.0, 263.0, 904.0, 46.0), msg, 16.0, TEXT, Align::Center);
    if s.phase() == "ready" {
        button(ui, s, Rect::new(761.0, 502.0, 171.0, 44.0), "stop", "Disconnect", false);
    } else if matches!(s.phase(), "select" | "finish" | "interrupt") {
        transport(ui, s);
    }
}

pub fn transport(ui: &mut Ui, s: &Desktop) {
    let r = |x, w| Rect::new(x, 502.0, w, 44.0);
    if matches!(s.phase(), "finish" | "interrupt") {
        // A double-click on Disconnect must never confirm physical power-off.
        if s.phase() == "finish" {
            label(ui, r(324.0, 608.0), s.message(), 15.0, AMBER, Align::Left);
        }
        let text = if s.recording() { "Saved and stopped" } else { "Both speakers are off" };
        button(ui, s, r(28.0, 272.0), "off", text, true);
        return;
    }
    if let Some((level, muted)) = s.volume().filter(|_| s.phase() == "ready" && !s.recording()) {
        label(ui, r(28.0, 124.0), &format!("Desktop {level}%"), 14.0, TEXT, Align::Left);
        button(ui, s, r(154.0, 41.0), "down", "−", false);
        button(ui, s, r(200.0, 41.0), "up", "+", false);
        button(ui, s, r(246.0, 102.0), if muted { "unmute" } else { "mute" },
               if muted { "Unmute" } else { "Mute" }, muted);
        label(ui, r(360.0, 390.0), s.message(), 14.0, DIM, Align::Left);
    } else {
        label(ui, r(28.0, 520.0), s.message(), 15.0, TEXT, Align::Left);
        button(ui, s, r(556.0, 192.0), "sound", "Sound Settings", true);
    }
    button(ui, s, r(761.0, 171.0), "stop", "Disconnect", false);
}
