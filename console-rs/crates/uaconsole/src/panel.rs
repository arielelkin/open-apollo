//! Front-panel view for the shared observer. Uses the same window, fonts,
//! mixer model and headless driver as the full Console, with no artwork.
use std::sync::Arc;

use engine_model::EngineMixer;
use houston::{Appearance, ImageCache, Rect, Resources, Rgba};
use rack::{Align, Assets, HitKind, MixerModel, Ui, ViewState, WindowLayout};
use ua_engine::{MeterPaths, MeterReading, Store, Value, tapers};

use crate::overlay::{OverlayStack, PlaceholderHook};
mod desktop;

const WIDTH: f32 = 960.0;
const HEIGHT: f32 = 570.0;
const BASE: Rgba = Rgba::rgb8(17, 22, 28);
const CARD: Rgba = Rgba::rgb8(29, 36, 44);
const LINE: Rgba = Rgba::rgb8(54, 65, 77);
const TEXT: Rgba = Rgba::rgb8(238, 242, 245);
const DIM: Rgba = Rgba::rgb8(160, 176, 190);
const GREEN: Rgba = Rgba::rgb8(97, 227, 181);
const AMBER: Rgba = Rgba::rgb8(255, 202, 109);
const RED: Rgba = Rgba::rgb8(255, 123, 123);

pub fn assets() -> Assets {
    // No installation is probed, even for headless frames.
    let resources = Resources { root: "/nonexistent/uaconsole-panel".into(), console_version: None };
    let images = Arc::new(ImageCache::new(resources.clone()));
    Assets::from_parts(resources, Appearance::default(), images)
}

pub fn observer(model: &dyn MixerModel) -> Option<&EngineMixer> {
    model.as_any()?.downcast_ref::<EngineMixer>().filter(|m| m.panel_only())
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

fn readout(ui: &mut Ui, x: f32, y: f32, width: f32, what: &str, value: &str, color: Rgba) {
    label(ui, Rect::new(x, y, width, 22.0), what, 14.0, DIM, Align::Left);
    label(ui, Rect::new(x, y, width, 22.0), value, 15.0, color, Align::Right);
}

fn meter(ui: &mut Ui, x: f32, y: f32, w: f32, store: &Store, path: Option<&MeterPaths>) {
    let r = path.map_or(MeterReading::SILENT, |m| store.meters().reading(&m.base));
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

fn input(ui: &mut Ui, mixer: &EngineMixer, index: usize, x: f32) {
    let store = mixer.store();
    let w = 166.0;
    ui.fill(Rect::new(x - 20.0, 96.0, w + 40.0, 388.0), CARD);
    let title = format!("INPUT  {}", index + 1);
    label(ui, Rect::new(x, 115.0, w, 22.0), &title, 12.0, DIM, Align::Left);
    let channel = store.topology().all_inputs.iter().find(|s| s.index == index);
    let Some((strip, p)) = channel.and_then(|s| Some((s, s.preamp.as_ref()?))) else {
        label(ui, Rect::new(x, 155.0, w, 34.0), "Unavailable", 17.0, DIM, Align::Left);
        return;
    };
    let source = match mixer.panel_value(&p.hi_z()).and_then(Value::as_bool) {
        Some(true) => "HI-Z".into(),
        None if p.has_hi_z => "—".into(),
        _ => mixer.panel_value(&strip.io_type_path()).and_then(Value::as_str)
            .unwrap_or("—").to_uppercase(),
    };
    label(ui, Rect::new(x, 148.0, w, 40.0), &source, 26.0, TEXT, Align::Left);
    let gain = mixer.panel_value(&p.gain_db()).and_then(Value::as_f64)
        .map_or_else(|| "—".into(), |g| format!("{g:.0} dB"));
    readout(ui, x, 203.0, w, "Gain", &gain, TEXT);
    meter(ui, x, 242.0, w, store, strip.meters.first());
    ui.fill(Rect::new(x, 281.0, w, 1.0), LINE);
    for (i, (name, path)) in [("48V", p.phantom()), ("Pad", p.pad()),
                              ("Low cut", p.low_cut()), ("Phase", p.phase())].iter().enumerate() {
        let (state, color) = match mixer.panel_value(path).and_then(Value::as_bool) {
            Some(true) => ("On", if i == 0 { AMBER } else { GREEN }),
            Some(false) => ("Off", DIM),
            None => ("—", DIM),
        };
        readout(ui, x, 293.0 + i as f32 * 29.0, w, name, state, color);
    }

    // The label follows this strip's reported send, never the clicked target.
    let action = mixer.panel_input_action(index);
    let send = mixer.panel_input_monitor(index);
    let (state, color) = match send {
        Some("on") => ("ON", GREEN),
        Some("off") => ("OFF", if action.is_some() { TEXT } else { DIM }),
        Some("changing") => ("…", AMBER),
        _ => ("—", DIM),
    };
    let button = Rect::new(x, 422.0, w, 42.0);
    ui.fill(button, if action.is_some() { GREEN } else { LINE });
    ui.fill(Rect::new(x + 1.0, 423.0, w - 2.0, 40.0),
            if send == Some("on") { Rgba::rgb8(23, 51, 48) } else { BASE });
    label(ui, Rect::new(x + 12.0, 422.0, w - 60.0, 42.0), "Monitor", 15.0,
          if action.is_some() { TEXT } else { DIM }, Align::Left);
    label(ui, Rect::new(x + w - 58.0, 422.0, 46.0, 42.0), state, 12.0, color, Align::Right);
    if let Some(id) = action {
        ui.hit(button, id, HitKind::Tap);
    }
}

fn mark(ui: &mut Ui, x: f32, y: f32, scale: f32, color: Rgba) {
    for (i, h) in [12.0, 28.0, 20.0, 34.0, 14.0].iter().enumerate() {
        ui.fill(Rect::new(x + i as f32 * 6.0 * scale, y - h * scale * 0.5,
                          3.0 * scale, *h * scale), color);
    }
}

pub fn draw(ui: &mut Ui, mixer: &EngineMixer) {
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
    mark(ui, 28.0, 48.0, 1.0, GREEN);
    let name = store.topology().device_name.as_deref().filter(|name| !name.is_empty())
        .unwrap_or("Open Apollo Console");
    label(ui, Rect::new(73.0, 28.0, 525.0, 40.0), name, 23.0, TEXT, Align::Left);
    if let Some(s) = session {
        desktop::header(ui, s);
    } else {
        label(ui, Rect::new(684.0, 31.0, 246.0, 34.0),
              if control.is_some() { "LIVE    /    SUPERVISED" } else { "LIVE    /    READ ONLY" },
              12.0, GREEN, Align::Right);
    }
    input(ui, mixer, 0, 48.0);
    input(ui, mixer, 1, 268.0);
    ui.fill(Rect::new(468.0, 96.0, 464.0, 388.0), CARD);
    label(ui, Rect::new(494.0, 115.0, 300.0, 22.0), "MONITOR  L / R", 12.0, DIM, Align::Left);
    label(ui, Rect::new(494.0, 152.0, 295.0, 60.0), &mon.readout, 43.0, TEXT, Align::Left);
    let (state, color) = if mon.mute { ("MUTED", RED) } else { ("UNMUTED", GREEN) };
    ui.fill(Rect::new(796.0, 163.0, 110.0, 38.0), color.with_alpha(0.15));
    label(ui, Rect::new(796.0, 163.0, 110.0, 38.0), state, 12.0, color, Align::Center);
    if let Some(output) = &store.topology().monitor {
        for (i, side) in ["L", "R"].iter().enumerate() {
            let y = 242.0 + i as f32 * 36.0;
            label(ui, Rect::new(494.0, y, 25.0, 24.0), side, 12.0, DIM, Align::Left);
            meter(ui, 520.0, y, 386.0, store, output.meters.get(i));
        }
    }
    ui.fill(Rect::new(494.0, 330.0, 412.0, 1.0), LINE);
    let hp = store.topology().headphones.first()
        .and_then(|h| mixer.panel_value(&format!("{}/CRMonitorLevel", h.base)))
        .and_then(Value::as_f64).map_or_else(|| "—".into(), tapers::format_monitor_db);
    readout(ui, 494.0, 350.0, 412.0, "Headphones", &hp, TEXT);
    readout(ui, 494.0, 395.0, 412.0, "Mono", if mon.mono { "On" } else { "Off" }, TEXT);
    let dim = match mixer.monitor_options().dim { Some(true) => "On", Some(false) => "Off", None => "—" };
    readout(ui, 494.0, 440.0, 412.0, "Dim", dim, TEXT);
    if let Some(session) = mixer.desktop() {
        desktop::transport(ui, session, true);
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
