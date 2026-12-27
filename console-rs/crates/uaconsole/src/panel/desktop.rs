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
        "ready" if live => "Connected",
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

pub fn header(ui: &mut Ui, s: &Desktop) {
    let tint = if matches!(s.phase(), "ready" | "observer") { GREEN } else { DIM };
    let state = status(s, true);
    let summary = match s.sample_rate() {
        Some(rate) => format!("{state}   ·   {} kHz", rate as f64 / 1000.0),
        None => state.into(),
    };
    label(ui, Rect::new(73.0, 42.0, 270.0, 21.0), &summary, 14.0, tint, Align::Left);
}

fn route(ui: &mut Ui, r: Rect, title: &str, selected: Option<bool>) {
    let (value, tint) = match selected {
        Some(true) => ("Apollo", GREEN),
        Some(false) => ("Not selected", DIM),
        None => ("—", DIM),
    };
    label(ui, r, title, 12.0, DIM, Align::Left);
    label(ui, r, value, 14.0, tint, Align::Right);
}

fn routing_issue(s: &Desktop) -> Option<&'static str> {
    if s.phase() == "select" {
        return Some(match s.routes() {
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
        });
    }
    match s.detail() {
        Some("other_sink") => Some("App on another output"),
        Some("other_source") => Some("App on another input"),
        Some("sink_above") => Some("OS output above 100%"),
        // Legacy owners did not supply per-channel levels.
        Some("sink_partial") if s.output_levels().is_none_or(|(l, r)| l == r) => Some("One OS output at 0%"),
        _ if s.input().is_some() => None,
        Some("source_unassigned") => Some("OS input unassigned"),
        Some("source_muted") => Some("OS input muted"),
        Some("source_zero") => Some("OS input at 0%"),
        Some("source_partial") => Some("One OS input at 0%"),
        _ => None,
    }
}

/// Keep the OS routes and their software levels in one panel. Only the
/// published default output accepts requests. MON and HP are independent.
pub fn system_audio(ui: &mut Ui, s: &Desktop, width: f32, live: bool) {
    if !matches!(s.phase(), "select" | "ready") { return; }
    let x = width - 614.0;
    let issue = routing_issue(s);
    let (top, second) = if issue.is_some() { (6.0, 27.0) } else { (14.0, 39.0) };
    ui.fill(Rect::new(x, 6.0, 586.0, 65.0), CARD);
    let r = |dx, y, w| Rect::new(x + dx, y, w, 22.0);
    let (input, output) = s.default_routes();
    ui.fill(Rect::new(x + 195.0, top + 2.0, 1.0, second - top + 18.0), LINE);
    route(ui, r(14.0, top, 167.0), "OS input", input);
    route(ui, r(210.0, top, 182.0), "OS output", output);

    let input_text = match s.input() {
        Some(DesktopInput::Levels { left, right }) => format!("L {left}%     R {right}%"),
        Some(DesktopInput::Muted) => "Muted".to_owned(),
        _ => String::new(),
    };
    label(ui, r(14.0, second, 167.0), &input_text, 14.0, TEXT, Align::Left);
    if let Some(reason) = issue {
        label(ui, r(14.0, 48.0, 380.0), reason, 13.0, AMBER, Align::Left);
    }
    if s.phase() != "ready" || s.recording() || output != Some(true) { return; }
    let Some((_, muted)) = s.volume() else { return };
    if let Some((left, right)) = s.output_levels() {
        let level = if left == right { format!("{left}%") } else { format!("L {left}% R {right}%") };
        let level_row = r(210.0, second, 182.0);
        label(ui, level_row, "Volume", 12.0, DIM, Align::Left);
        label(ui, level_row, &level, 14.0, if muted { DIM } else { TEXT }, Align::Right);
    }
    // Mute stays available through a gap in panel telemetry. Unmuting
    // and changing levels require live readback.
    let key = |dx, w| Rect::new(x + dx, 20.0, w, 38.0);
    if live && s.output_levels().is_some() {
        button(ui, s, key(408.0, 37.0), "down", "−");
        button(ui, s, key(450.0, 37.0), "up", "+");
    }
    let id = (live || !muted).then(|| desktop_action(s, if muted { "unmute" } else { "mute" }));
    mute_button(ui, key(492.0, 80.0), 0.0, Some(muted), id);
}

pub fn transport(ui: &mut Ui, s: &Desktop) {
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
    if s.recording() && s.phase() == "ready" {
        label(ui, r(28.0, 520.0), "Recording mode", 15.0, DIM, Align::Left);
    }
    if matches!(s.phase(), "ready" | "select") {
        button(ui, s, r(761.0, 171.0), "stop", "Disconnect");
    }
}
