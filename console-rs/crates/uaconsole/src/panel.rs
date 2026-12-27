//! Front-panel view for the shared observer. Uses the same window, fonts,
//! mixer model and headless driver as the full Console, with no artwork.
use std::sync::Arc;

use engine_model::{EngineMixer, PanelControl};
use houston::{Appearance, ImageCache, Rect, Resources, Rgba};
use rack::{Align, Assets, HitKind, MixerModel, Ui, ViewState, WindowLayout};
use ua_engine::{MeterReading, Value, tapers};

use crate::overlay::{OverlayStack, PlaceholderHook};
mod cache;
mod desktop;
mod keyboard;
mod knob;
mod meters;
pub(crate) use cache::{PanelBase, PanelCache};
pub use keyboard::Keyboard;
pub use meters::Meters;

const WIDTH: f32 = 960.0;
const HEIGHT: f32 = 570.0;
const BASE: Rgba = Rgba::rgb8(17, 22, 28);
const CARD: Rgba = Rgba::rgb8(29, 36, 44);
const LINE: Rgba = Rgba::rgb8(54, 65, 77);
const TEXT: Rgba = Rgba::rgb8(238, 242, 245);
const DIM: Rgba = Rgba::rgb8(160, 176, 190);
const BLUE: Rgba = Rgba::rgb8(118, 195, 255);
const GREEN: Rgba = Rgba::rgb8(97, 227, 181);
const AMBER: Rgba = Rgba::rgb8(255, 202, 109);
const RED: Rgba = Rgba::rgb8(255, 123, 123);
const MUTE_FILL: Rgba = Rgba::rgb8(194, 45, 62);

pub fn assets() -> Assets {
    // No installation is probed, even for headless frames.
    let resources = Resources { root: "/nonexistent/uaconsole-panel".into(), console_version: None };
    let images = Arc::new(ImageCache::new(resources.clone()));
    Assets::from_parts(resources, Appearance::default(), images)
}

pub fn observer(model: &dyn MixerModel) -> Option<&EngineMixer> {
    model.as_any()?.downcast_ref::<EngineMixer>().filter(|m| m.panel_only())
}

/// Drop both the gesture and its proposed target. Forwarding GestureEnd
/// here would submit the preview as if the user had released the knob.
pub fn cancel_drag(model: &mut dyn MixerModel, interaction: &mut rack::Interaction) -> bool {
    if !interaction.is_dragging() { return false; }
    let panel = model.as_any_mut().and_then(|m| m.downcast_mut::<EngineMixer>());
    let Some(panel) = panel.filter(|m| m.panel_only()) else { return false };
    interaction.pointer_up();
    panel.cancel_panel_drag();
    true
}

pub fn overlays(assets: &Assets, model: &dyn MixerModel) -> OverlayStack {
    if observer(model).is_some() {
        OverlayStack::new(Box::new(PlaceholderHook))
    } else {
        OverlayStack::new(Box::new(crate::plugin::PluginUiHook::new(&assets.images)))
    }
}

pub fn layout() -> WindowLayout {
    let mut l = WindowLayout::new(&ViewState::default(), 0, 0);
    l.width = WIDTH;
    l.height = HEIGHT;
    l
}

fn label(ui: &mut Ui, r: Rect, text: &str, size: f32, color: Rgba, align: Align) {
    let style = Ui::plain_style("DejaVu Sans", size, size >= 19.0 || size <= 12.0, color);
    ui.text(text, style, r, align);
}

fn meter(ui: &mut Ui, x: f32, y: f32, w: f32, r: MeterReading) {
    // The observer also clears missing readings to the meter floor.
    // Avoid claiming that a missing reading proves silence.
    let text = if r.clip {
        "CLIP".to_owned()
    } else if r.level_db > MeterReading::FLOOR {
        format!("{:.1}", r.level_db)
    } else {
        "—".to_owned()
    };
    let n = ((w - 58.0) / 5.0).floor() as i32;
    for i in 0..n {
        let db = -60.0 + 60.0 * (i + 1) as f32 / n as f32;
        let color = if db > -1.0 { RED } else if db > -12.0 { AMBER } else { GREEN };
        let lit = r.level_db >= db || (r.peak_db >= db && r.peak_db < db + 60.0 / n as f32);
        ui.fill(Rect::new(x + 5.0 * i as f32, y + 3.0, 3.0, 18.0), if lit { color } else { LINE });
    }
    label(ui, Rect::new(x + w - 56.0, y, 56.0, 24.0), &text, 14.0,
          if r.clip { RED } else { TEXT }, Align::Right);
}

// The renderer rounds each edge to a pixel. At half scale a one-point
// outline can disappear, taking the only cue that a control is enabled.
fn control_face(ui: &mut Ui, r: Rect, enabled: bool, fill: Rgba) -> Rect {
    let edge = if enabled { 2.0 } else { 1.0 };
    let inner = r.inset(edge, edge, edge, edge);
    ui.fill(r, if enabled { BLUE } else { LINE });
    ui.fill(inner, fill);
    inner
}

// Keep the full row as the pointer and keyboard target, including any
// caption to the left. Only a confirmed state can name the next action.
fn mute_button(ui: &mut Ui, row: Rect, caption_width: f32, muted: Option<bool>, id: Option<rack::ControlId>) {
    let button = row.inset(caption_width, 0.0, 0.0, 0.0);
    let Some(muted) = muted else {
        label(ui, button, "—", 12.0, DIM, Align::Center);
        return;
    };
    let (title, fill, text) = if muted {
        ("UNMUTE", MUTE_FILL, Rgba::WHITE)
    } else {
        ("MUTE", BASE, if id.is_some() { TEXT } else { DIM })
    };
    control_face(ui, button, id.is_some(), fill);
    label(ui, button, title, 12.0, text, Align::Center);
    if let Some(id) = id { ui.hit(row, id, HitKind::Tap); }
}

// Only controls carrying an owner-issued action get a blue outline and a hit.
// State always follows live readback, including while a request is pending.
fn switch_face(ui: &mut Ui, r: Rect, state: Option<bool>, on: Rgba, enabled: bool) -> (&'static str, Rgba) {
    let (value, tint) = match state {
        Some(true) => ("ON", on),
        Some(false) => ("OFF", DIM),
        None => ("—", DIM),
    };
    let inner = control_face(ui, r, enabled, BASE);
    if state == Some(true) {
        ui.fill(inner, on.with_alpha(0.13));
    }
    (value, tint)
}

fn switch(ui: &mut Ui, r: Rect, name: &str, state: Option<bool>, on: Rgba, id: Option<rack::ControlId>) {
    let (value, tint) = switch_face(ui, r, state, on, id.is_some());
    label(ui, Rect::new(r.x + 7.0, r.y, r.w - 14.0, r.h), name, 13.0, TEXT, Align::Left);
    label(ui, Rect::new(r.x, r.y, r.w - 7.0, r.h), value, 11.0, tint, Align::Right);
    if let Some(id) = id { ui.hit(r, id, HitKind::Tap); }
}

// LINE and HI-Z can still report the stored microphone settings.
fn mic_flag(ui: &mut Ui, r: Rect, name: &str, state: Option<bool>, on: Rgba) {
    let (value, tint) = switch_face(ui, r, state, on, false);
    let text = r.inset(4.0, 0.0, 4.0, 0.0);
    ui.text(name, Ui::plain_style("DejaVu Sans", 11.0, false, TEXT), text, Align::Left);
    label(ui, text, value, 11.0, tint, Align::Right);
}

fn input<'a>(ui: &mut Ui<'a>, bars: Option<&mut Ui<'a>>, mixer: &EngineMixer,
             index: usize, x: f32, focus: bool, meters: &mut Meters) {
    let store = mixer.store();
    let w = 178.0;
    ui.fill(Rect::new(x - 14.0, 78.0, w + 28.0, 406.0), CARD);
    if focus { ui.fill(Rect::new(x - 14.0, 78.0, w + 28.0, 3.0), GREEN); }
    let title = format!("INPUT  {}", index + 1);
    label(ui, Rect::new(x, 92.0, w, 24.0), &title, 12.0, if focus { GREEN } else { DIM }, Align::Left);
    let channel = store.topology().all_inputs.iter().find(|s| s.index == index);
    let Some((strip, p)) = channel.and_then(|s| Some((s, s.preamp.as_ref()?))) else {
        meters.read(index, store, None);
        label(ui, Rect::new(x, 155.0, w, 34.0), "Unavailable", 17.0, DIM, Align::Left);
        return;
    };
    let source = match mixer.panel_value(&p.hi_z()).and_then(Value::as_bool) {
        Some(true) => "HI-Z".into(),
        None if p.has_hi_z => "—".into(),
        _ => mixer.panel_value(&strip.io_type_path()).and_then(Value::as_str)
            .unwrap_or("—").to_uppercase(),
    };
    let selector = Rect::new(x + 92.0, 88.0, w - 92.0, 32.0);
    if let Some(id) = mixer.panel_control(PanelControl::MicLine(index)) {
        control_face(ui, selector, true, BASE);
        ui.hit(selector, id, HitKind::Tap);
    }
    label(ui, selector, &source, 16.0, TEXT, Align::Center);
    let gain = mixer.panel_value(&p.gain_db()).and_then(Value::as_f64);
    knob::draw(ui, mixer, PanelControl::Gain(index), Rect::new(x + 33.0, 120.0, 112.0, 112.0), gain, focus);
    meter(bars.unwrap_or(ui), x, 239.0, w, meters.read(index, store, strip.meters.first()));
    let state = |path: String| mixer.panel_value(&path).and_then(Value::as_bool);
    let cell = |i, j| Rect::new(x + 98.0 * i as f32, 277.0 + 43.0 * j as f32,
                                 if i == 0 { 92.0 } else { 80.0 }, 36.0);
    if source == "MIC" {
        switch(ui, cell(0, 0), "48 V", state(p.phantom()), AMBER, None);
        switch(ui, cell(1, 0), "Pad", state(p.pad()), GREEN, mixer.panel_control(PanelControl::MicPad(index)));
    } else {
        mic_flag(ui, cell(0, 0), "Mic 48 V", state(p.phantom()), AMBER);
        mic_flag(ui, cell(1, 0), "Mic pad", state(p.pad()), GREEN);
    }
    switch(ui, cell(0, 1), "Low cut", state(p.low_cut()), GREEN, mixer.panel_control(PanelControl::LowCut(index)));
    switch(ui, cell(1, 1), "Ø Inv", state(p.phase()), GREEN, mixer.panel_control(PanelControl::Phase(index)));
    switch(ui, Rect::new(x, 363.0, w, 36.0), "Stereo link", state(strip.stereo()), GREEN,
           mixer.panel_control(PanelControl::Link));
    // Muting this send leaves the recording path alone.
    let (state, color, muted) = match mixer.panel_input_monitor(index) {
        Some("on") => ("ON", GREEN, Some(false)),
        Some("off") => ("OFF", DIM, Some(true)),
        Some("changing") => ("…", AMBER, None),
        _ => ("—", DIM, None),
    };
    label(ui, Rect::new(x, 422.0, 70.0, 22.0), "Monitor", 14.0, TEXT, Align::Left);
    label(ui, Rect::new(x, 444.0, 70.0, 20.0), state, 12.0, color, Align::Left);
    mute_button(ui, Rect::new(x, 422.0, w, 42.0), 78.0, muted, mixer.panel_input_action(index));
}

fn mark(ui: &mut Ui, x: f32, y: f32, scale: f32, color: Rgba) {
    for (i, h) in [12.0, 28.0, 20.0, 34.0, 14.0].iter().enumerate() {
        ui.fill(Rect::new(x + i as f32 * 6.0 * scale, y - h * scale * 0.5,
                          3.0 * scale, *h * scale), color);
    }
}

pub fn draw<'a>(ui: &mut Ui<'a>, mut bars: Option<&mut Ui<'a>>, mixer: &EngineMixer, meters: &mut Meters) {
    ui.fill(Rect::new(0.0, 0.0, WIDTH, HEIGHT), BASE);
    let store = mixer.store();
    let mon = mixer.monitor();
    let session = mixer.desktop();
    // A listener on the local port alone does not identify this session.
    let live = session.is_none_or(|s| matches!(s.phase(),
        "observer" | "ready" | "select" | "finish" | "interrupt" | "stopping"))
        && mixer.panel_live() && !mon.readout.is_empty() && mon.readout != "OFFLINE";
    let control = mixer.panel_monitor_status();
    if !live {
        meters.reset();
        let state = session.map(|s| desktop::status(s, false))
            .or(control).unwrap_or("No Apollo connected");
        mark(ui, WIDTH * 0.5 - 27.0, 241.0, 2.0, GREEN);
        label(ui, Rect::new(28.0, 299.0, 904.0, 45.0), state, 23.0, TEXT, Align::Center);
        if let Some(s) = session {
            // Keep mute and orderly shutdown available during a session interruption.
            desktop::transport(ui, s, false);
        }
        return;
    }
    mark(ui, 28.0, 39.0, 1.0, GREEN);
    let name = store.topology().device_name.as_deref().filter(|name| !name.is_empty())
        .unwrap_or("Open Apollo Console");
    label(ui, Rect::new(73.0, 19.0, 340.0, 40.0), name, 23.0, TEXT, Align::Left);
    if let Some(s) = session {
        desktop::header(ui, s);
    } else {
        label(ui, Rect::new(684.0, 22.0, 246.0, 34.0),
              if mixer.panel_runtime() { "LIVE    /    LOCAL" }
              else if control.is_some() { "LIVE    /    SUPERVISED" } else { "LIVE    /    READ ONLY" },
              12.0, GREEN, Align::Right);
    }
    let focus = mixer.panel_value("/devices/0/FrontPanelFocus").and_then(Value::as_str);
    let target = match focus {
        Some("input1") => "Input 1",
        Some("input2") => "Input 2",
        Some("monitor") => "Monitor",
        Some("headphone") => "Headphones",
        _ => "—",
    };
    label(ui, Rect::new(414.0, 22.0, 226.0, 34.0), &format!("Hardware knob   {target}"), 14.0, DIM, Align::Center);
    meters.begin(std::time::Instant::now());
    input(ui, bars.as_deref_mut(), mixer, 0, 42.0, focus == Some("input1"), meters);
    input(ui, bars.as_deref_mut(), mixer, 1, 262.0, focus == Some("input2"), meters);
    ui.fill(Rect::new(468.0, 78.0, 464.0, 406.0), CARD);
    let hp = store.topology().headphones.first()
        .and_then(|h| mixer.panel_value(&format!("{}/CRMonitorLevel", h.base)))
        .and_then(Value::as_f64);
    let Some(output) = &store.topology().monitor else {
        meters.read(2, store, None);
        meters.read(3, store, None);
        return;
    };
    let level = mixer.panel_value(&output.level_db()).and_then(Value::as_f64);
    for (x, title, kind, db, selected) in [
        (468.0, "MONITOR  L / R", PanelControl::Level, level, focus == Some("monitor")),
        (700.0, "HEADPHONES", PanelControl::Headphones, hp, focus == Some("headphone")),
    ] {
        if selected { ui.fill(Rect::new(x, 78.0, 232.0, 3.0), GREEN); }
        label(ui, Rect::new(x, 92.0, 232.0, 24.0), title, 12.0, if selected { GREEN } else { DIM }, Align::Center);
        knob::draw(ui, mixer, kind, Rect::new(x + 45.0, 120.0, 142.0, 142.0), db, selected);
    }
    ui.fill(Rect::new(700.0, 101.0, 1.0, 140.0), LINE);
    // Both output knobs can have a keyboard focus ring down to y=265.
    label(ui, Rect::new(602.0, 265.0, 196.0, 20.0), "MONITOR   ·   dBFS", 11.0, DIM, Align::Center);
    for (i, side) in ["L", "R"].iter().enumerate() {
        let y = 285.0 + i as f32 * 31.0;
        label(ui, Rect::new(490.0, y, 25.0, 24.0), side, 12.0, DIM, Align::Left);
        meter(bars.as_deref_mut().unwrap_or(ui), 516.0, y, 394.0, meters.read(i + 2, store, output.meters.get(i)));
    }
    let muted = match mixer.panel_value(&output.mute()) {
        Some(Value::Bool(value)) => Some(*value),
        _ => None,
    };
    label(ui, Rect::new(490.0, 350.0, 36.0, 49.0), "MON", 12.0, TEXT, Align::Left);
    mute_button(ui, Rect::new(490.0, 350.0, 137.0, 49.0), 40.0, muted,
                mixer.panel_control(PanelControl::Mute));
    let state = |path: &str| mixer.panel_value(path).and_then(Value::as_bool);
    switch(ui, Rect::new(635.0, 350.0, 133.0, 49.0), "Dim", state(&output.dim()), AMBER,
           mixer.panel_control(PanelControl::Dim));
    switch(ui, Rect::new(776.0, 350.0, 134.0, 49.0), "Mono", state(&output.mono()), GREEN,
           mixer.panel_control(PanelControl::Mono));
    switch(ui, Rect::new(490.0, 422.0, 205.0, 42.0), "Talkback", state("/TalkbackOn"), AMBER, None);
    let alt = mixer.panel_value("/devices/0/AltMonSelection").and_then(Value::as_i64);
    let speakers = match alt {
        Some(0) => "Main".into(),
        Some(n @ 1..=3) => format!("ALT {n}"),
        _ => "—".into(),
    };
    let r = Rect::new(705.0, 422.0, 205.0, 42.0);
    ui.fill(r, LINE);
    ui.fill(r.inset(1.0, 1.0, 1.0, 1.0), BASE);
    label(ui, Rect::new(715.0, r.y, 100.0, r.h), "Speakers / ALT", 13.0, TEXT, Align::Left);
    label(ui, Rect::new(813.0, r.y, 86.0, r.h), &speakers, 13.0, DIM, Align::Right);
    if let Some(session) = mixer.desktop() {
        desktop::transport(ui, session, true);
        if session.phase() == "ready" && !session.recording() {
            desktop::readout(ui, session, control.unwrap_or("Hardware read only"));
        }
    } else if let Some(status) = control {
        label(ui, Rect::new(28.0, 508.0, 548.0, 32.0), status, 15.0, TEXT, Align::Left);
        if let Some((id, action)) = mixer.panel_monitor_action() {
            let r = Rect::new(604.0, 501.0, 328.0, 46.0);
            ui.fill(r, GREEN);
            label(ui, r, action, 16.0, BASE, Align::Center);
            ui.hit(r, id, HitKind::Tap);
        }
    } else {
        label(ui, Rect::new(28.0, 508.0, 904.0, 32.0),
              "Meters in dBFS",
              14.0, DIM, Align::Left);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use rack::{Control, ControlId, Draw};

    #[test]
    fn mute_title_and_red_fill_follow_readback_even_when_read_only() {
        let assets = assets();
        let row = Rect::new(42.0, 422.0, 178.0, 42.0);
        let id = ControlId { strip: "panel".into(), control: Control::MonitorMute };
        for enabled in [false, true] {
            for (muted, title) in [(None, "—"), (Some(false), "MUTE"), (Some(true), "UNMUTE")] {
                let mut ui = Ui::new(&assets);
                mute_button(&mut ui, row, 78.0, muted, enabled.then(|| id.clone()));
                assert_eq!(ui.list.text_in(row).as_deref(), Some(title));
                assert_eq!(ui.hit_rect(&id), (enabled && muted.is_some()).then_some(row));
                let red = ui.list.items.iter().any(|d| matches!(d, Draw::Fill { color, .. }
                    if color.a == 1.0 && color.r > 0.7 && color.g < 0.3 && color.b < 0.3));
                assert_eq!(red, muted == Some(true));
            }
        }
    }
}
