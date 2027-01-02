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
    // A missing final send readback describes uncertainty, not the
    // reason audio stopped. Keep it separate from the session state.
    match s.phase() {
        _ if s.attached() && s.close_pending() => "Closing Console…",
        "hold" => "Audio stopped",
        "lost" => "Connection lost",
        "ready" | "select" | "starting" if s.close_pending() => "Closing audio…",
        "detected" if s.detail() == Some("inactive") => "Apollo detected · Audio inactive",
        "detected" if s.detail() == Some("power") => "Waiting for Apollo power cycle",
        "detected" => "Apollo detected",
        "starting" => "Starting audio…",
        "select" => "Audio routing",
        "ready" if live && s.attached() => "CLI session",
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
            Some("direct") => "Audio stopped",
            Some("busy") => "System audio in use",
            Some("declined") => "Driver installation cancelled",
            Some("service") => "Driver service unavailable",
            Some("update") => "Driver update required",
            Some("mixer") => "Mixer already in use",
            _ => "Audio unavailable",
        },
        "interrupt" => "Audio interrupted",
        _ => "No Apollo connected",
    }
}

pub fn preference(ui: &mut Ui, s: &Desktop, width: f32, center: f32) {
    if s.phase() != "absent" { return; }
    if let Some(title) = s.daw_title() {
        let x = width * 0.5;
        let y = center + 78.0;
        let (hint, tint) = if s.daw_unavailable() {
            ("Unavailable · Tracking only", AMBER)
        } else {
            ("DAW insert on next connection", DIM)
        };
        label(ui, Rect::new(x - 135.0, y - 10.0, 270.0, 20.0), hint, 13.0, tint, Align::Center);
        label(ui, Rect::new(x - 135.0, y + 11.0, 270.0, 24.0), title, 16.0, TEXT, Align::Center);
        button(ui, s, Rect::new(x - 211.0, y - 5.0, 76.0, 36.0), "insert-prev", "Previous");
        button(ui, s, Rect::new(x + 135.0, y - 5.0, 76.0, 36.0), "insert-next", "Next");
        return;
    }
    let Some(enabled) = s.legacy_1176() else { return; };
    let r = Rect::new(width * 0.5 - 76.0, center + 76.0, 152.0, 36.0);
    let id = desktop_action(s, "legacy1176");
    switch(ui, r, "1176 for DAWs", Some(enabled), GREEN, Button { id: Some(id), available: true });
}

pub fn header(ui: &mut Ui, s: &Desktop, controls: Option<&str>) {
    let tint = if matches!(s.phase(), "ready" | "observer") { GREEN } else { DIM };
    let problem = controls.filter(|msg| matches!(*msg,
        "Change unconfirmed" | "Change declined" | "Controls unavailable" | "Setting changed again"));
    let (state, mut tint) = match problem {
        Some(message) if s.phase() == "ready" && !s.close_pending() && !s.recording() => (message, AMBER),
        _ => (status(s, true), tint),
    };
    let mut summary = match s.sample_rate() {
        Some(rate) => format!("{state}   ·   {} kHz", rate as f64 / 1000.0),
        None => state.into(),
    };
    if s.phase() == "ready" {
        if let Some(title) = s.daw_title() {
            summary.push_str("   ·   ");
            summary.push_str(title.strip_prefix("Teletronix ").unwrap_or(title));
            if !s.daw_active() {
                summary.push_str(if s.daw_unavailable() { " unavailable" } else { " stopped" });
                tint = AMBER;
            }
        } else {
            match s.legacy_1176() {
                Some(true) => summary.push_str("   ·   1176"),
                Some(false) => {
                    summary.push_str("   ·   1176 stopped");
                    tint = AMBER;
                }
                None => {}
            }
        }
    }
    label(ui, Rect::new(73.0, 42.0, 380.0, 21.0), &summary, 14.0, tint, Align::Left);
}

fn route(ui: &mut Ui, r: Rect, title: &str, selected: Option<bool>, muted: bool) {
    let (value, tint) = match selected {
        Some(true) if muted => ("Apollo · Muted", DIM),
        Some(true) => ("Apollo", GREEN),
        Some(false) => ("Not selected", DIM),
        None => ("—", DIM),
    };
    field(ui, r, title, value, tint);
}

/// The shared graph can confirm defaults independently. It has no OS
/// volume, mute or negative selection report.
pub(super) fn shared_audio(ui: &mut Ui, defaults: rack::model::OsDefaults, width: f32) {
    let x = width - 492.0;
    ui.fill(Rect::new(x, 6.0, 464.0, 65.0), CARD);
    ui.fill(Rect::new(x + 232.0, 18.0, 1.0, 40.0), LINE);
    route(ui, Rect::new(x, 18.0, 232.0, 40.0), "OS default input", defaults.input.then_some(true), false);
    route(ui, Rect::new(x + 232.0, 18.0, 232.0, 40.0), "OS default output", defaults.output.then_some(true), false);
}

fn field(ui: &mut Ui, r: Rect, title: &str, value: &str, tint: Rgba) {
    label(ui, Rect::new(r.x, r.y, r.w, 18.0), title, 12.0, DIM, Align::Center);
    label(ui, Rect::new(r.x, r.y + 19.0, r.w, 21.0), value, 14.0, tint, Align::Center);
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
        _ if matches!(s.input(), Some(DesktopInput::Muted | DesktopInput::Unassigned)) => None,
        Some("source_unassigned") => Some("OS input unassigned"),
        Some("source_muted") => Some("OS input muted"),
        Some("source_zero") => Some("OS input at 0%"),
        Some("source_partial") => Some("One OS input at 0%"),
        _ => None,
    }
}

/// System levels are read-only here. MON and HP control the hardware.
pub fn system_audio(ui: &mut Ui, s: &Desktop, width: f32) {
    if !matches!(s.phase(), "select" | "ready") { return; }
    let x = width - 492.0;
    let issue = routing_issue(s);
    let top = if issue.is_some() { 8.0 } else { 18.0 };
    ui.fill(Rect::new(x, 6.0, 464.0, 65.0), CARD);
    let (input, output) = s.default_routes();
    let volume = if s.phase() == "ready" && !s.recording() {
        s.volume().zip(s.output_levels())
    } else { None };
    let w = 464.0 / if volume.is_some() { 3.0 } else { 2.0 };
    let cell = |i: f32| Rect::new(x + i * w, top, w, 40.0);
    ui.fill(Rect::new(x + w, top, 1.0, 40.0), LINE);
    route(ui, cell(0.0), "OS input", input, s.input() == Some(DesktopInput::Muted));
    route(ui, cell(1.0), "OS output", output, false);
    if let Some(((_, muted), (left, right))) = volume {
        ui.fill(Rect::new(x + 2.0 * w, top, 1.0, 40.0), LINE);
        let level = if left == right { format!("{left}%") } else { format!("L {left}% R {right}%") };
        field(ui, cell(2.0), if muted { "OS volume · Muted" } else { "OS volume" },
              &level, if muted { DIM } else { TEXT });
    }
    if let Some(reason) = issue {
        label(ui, Rect::new(x + 8.0, 48.0, 448.0, 21.0), reason, 13.0, AMBER, Align::Center);
    }
}

/// A session owner that still needs confirmation gets the vacant header
/// space. An ordinary connected session has no transport controls.
pub fn confirmation(ui: &mut Ui, s: &Desktop, width: f32) {
    if matches!(s.phase(), "finish" | "interrupt") {
        let text = if s.recording() { "Recording stopped" } else { "Speakers off" };
        let confirm = Rect::new(width - 216.0, 16.0, 188.0, 44.0);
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
            label(ui, Rect::new(width - 492.0, 16.0, 258.0, 44.0), reason, 14.0, DIM, Align::Right);
        }
    }
}
