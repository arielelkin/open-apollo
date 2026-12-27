//! Only a live, identified session displays the mixer.
//! Render device and routing state, never free-form instructions from the owner.
use super::*;
use engine_model::{Desktop, DesktopInput};
use rack::{Control, ControlId};

fn desktop_action(s: &Desktop, action: &str) -> ControlId {
    ControlId { strip: s.id().into(), control: Control::Desktop(action.into()) }
}

fn button(ui: &mut Ui, s: &Desktop, r: Rect, action: &str, text: &str) {
    ui.fill(r, LINE);
    label(ui, r, text, 15.0, TEXT, Align::Center);
    ui.hit(r, desktop_action(s, action), HitKind::Tap);
}

fn disabled(ui: &mut Ui, r: Rect, text: &str) {
    ui.fill(r, CARD);
    label(ui, r, text, 15.0, DIM, Align::Center);
}

pub fn status(s: &Desktop, live: bool) -> &'static str {
    match s.phase() {
        "detected" if s.detail() == Some("inactive") => "Apollo detected · Audio inactive",
        "detected" if s.detail() == Some("power") => "Waiting for Apollo power cycle",
        "detected" => "Apollo detected",
        "starting" => "Starting audio…",
        "select" => "Audio routing",
        "ready" if live => match s.detail() {
            Some("sink_above") => "OS output above 100%",
            Some("other_sink") => "App on muted output",
            Some("other_source") => "App on muted input",
            _ if s.volume().is_some_and(|(_, muted)| muted)
                && (s.input().is_some() || s.detail().is_none()) => "OS output muted",
            Some("sink_partial") => "One OS output at 0%",
            // Older owners report input state only in the header.
            _ if s.input().is_some() => "Connected",
            Some("source_unassigned") => "OS input unassigned",
            Some("source_muted") => "OS input muted",
            Some("source_zero") => "OS input at 0%",
            Some("source_partial") => "One OS input at 0%",
            _ => "Connected",
        },
        "observer" if live => "Connected · Read only",
        "ready" | "observer" => "Waiting for audio data",
        "finish" if !s.can_disconnect() => "Disconnect pending",
        "finish" => "Confirmation pending",
        "stopping" if live => "Disconnecting…",
        "stopping" => "Closing audio…",
        "closed" if s.detail() == Some("muted") => "Disconnected · Other devices left muted",
        "closed" => "Disconnected",
        "error" => match s.detail() {
            Some("busy") => "System audio in use",
            Some("declined") => "Driver installation cancelled",
            Some("service") => "Driver service unavailable",
            Some("update") => "Driver update required",
            Some("mixer") => "Mixer already in use",
            _ => "Audio unavailable",
        },
        "hold" => "Driver active",
        "interrupt" => "Audio interrupted",
        "lost" => "Connection lost",
        _ => "No Apollo connected",
    }
}

pub fn header(ui: &mut Ui, s: &Desktop, width: f32) {
    let tint = if matches!(s.phase(), "ready" | "observer") { GREEN } else { DIM };
    if matches!(s.phase(), "select" | "ready") {
        let (input, output) = s.default_routes();
        for (x, label_text, selected) in [(0.0, "OS input", input), (160.0, "OS output", output)] {
            let x = width * 0.5 - 108.0 + x;
            let (value, color) = match selected {
                Some(true) => ("Apollo", GREEN),
                Some(false) => ("Not selected", DIM),
                None => ("—", DIM),
            };
            ui.fill(Rect::new(x, 20.0, 1.0, 38.0), LINE);
            label(ui, Rect::new(x + 18.0, 14.0, 136.0, 23.0), label_text, 12.0, DIM, Align::Left);
            label(ui, Rect::new(x + 18.0, 35.0, 136.0, 28.0), value, 16.0, color, Align::Left);
        }
    }
    let right = width - 270.0;
    if let Some(rate) = s.sample_rate() {
        label(ui, Rect::new(right, 14.0, 242.0, 23.0),
              &format!("{} kHz", rate as f64 / 1000.0), 12.0, DIM, Align::Right);
    }
    label(ui, Rect::new(right, 35.0, 242.0, 28.0), status(s, true), 16.0, tint, Align::Right);
}

pub fn readout(ui: &mut Ui, s: &Desktop, hardware: &str) {
    let mut r = Rect::new(358.0, 502.0, 394.0, 44.0);
    if let Some(input) = s.input() {
        let text = match input {
            DesktopInput::Unassigned => "OS input unassigned".into(),
            DesktopInput::Muted => "OS input muted".into(),
            DesktopInput::Levels { left, right } => format!("OS input   L {left}%   R {right}%"),
        };
        r.h *= 0.5;
        label(ui, r, &text, 14.0, TEXT, Align::Center);
        r.y += r.h;
    }
    label(ui, r, hardware, 14.0, DIM, Align::Center);
}

pub fn transport(ui: &mut Ui, s: &Desktop, live: bool) {
    let r = |x, w| Rect::new(x, 502.0, w, 44.0);
    if matches!(s.phase(), "finish" | "interrupt") {
        // This space is never used by volume, routing or connection buttons.
        // An interruption may arrive between two clicks on those controls.
        let text = if s.recording() { "Recording stopped" } else { "Speakers off" };
        let confirm = r(358.0, 188.0);
        if s.can_disconnect() {
            button(ui, s, confirm, "off", text);
        } else {
            disabled(ui, confirm, text);
            let reason = match s.detail() {
                Some("monitor_focus") => "Waiting for MON",
                Some("monitor_live") => "MON unmuted",
                Some("monitor_level") => "MON above minimum",
                Some("monitor_effects") => "DIM or MONO on",
                Some("monitor_talkback") => "Talkback on",
                Some("monitor_inputs") => "Input routing changed",
                _ => return,
            };
            label(ui, r(28.0, 318.0), reason, 14.0, DIM, Align::Left);
        }
        return;
    }
    if s.phase() == "select" {
        let routing = match s.routes() {
            (false, false) => "System input and output unassigned",
            (false, true) => "System input unassigned",
            (true, false) => "System output unassigned",
            (true, true) => match s.detail() {
                Some("sink_above") => "System output above 100%",
                Some("sink_muted") => "System output muted",
                Some("source_muted") => "System input muted",
                Some("sink_level") => "Recording mode requires system output at 100%",
                Some("source_level") => "Recording mode requires system input at 100%",
                _ => "System audio levels",
            },
        };
        label(ui, r(28.0, 520.0), routing, 15.0, DIM, Align::Left);
    } else if s.recording() && s.phase() == "ready" {
        label(ui, r(28.0, 520.0), "Recording mode", 15.0, DIM, Align::Left);
    } else if let Some((level, muted)) = s.volume().filter(|_| s.phase() == "ready") {
        label(ui, Rect::new(28.0, 500.0, 132.0, 22.0), "OS output volume", 12.0, DIM, Align::Left);
        label(ui, Rect::new(28.0, 522.0, 132.0, 25.0), &format!("{level}%"), 17.0, TEXT, Align::Left);
        // Desktop mute is independent of panel telemetry. Allow silencing
        // during a gap without offering a level increase or unmute.
        if live {
            button(ui, s, r(163.0, 41.0), "down", "−");
            button(ui, s, r(209.0, 41.0), "up", "+");
        }
        let id = (live || !muted).then(|| desktop_action(s, if muted { "unmute" } else { "mute" }));
        mute_button(ui, r(255.0, 93.0), 0.0, Some(muted), id);
    }

    if matches!(s.phase(), "ready" | "select") {
        button(ui, s, r(761.0, 171.0), "stop", "Disconnect");
    }
}
