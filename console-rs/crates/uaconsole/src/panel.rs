//! Front-panel view for the shared observer. Uses the same window, fonts,
//! mixer model and headless driver as the full Console, with no artwork.
use std::sync::Arc;

use engine_model::{EngineMixer, PanelControl, PanelOutput, PanelSurface};
use houston::{Appearance, ImageCache, Rect, Resources, Rgba};
use rack::{Align, Assets, HitKind, MixerModel, Ui, ViewState, WindowLayout};
use ua_engine::{InputStrip, MeterReading, tapers};
#[cfg(test)]
use ua_engine::Value;

use crate::overlay::{OverlayStack, PlaceholderHook};
mod cache;
mod desktop;
mod keyboard;
mod knob;
mod meters;
mod outputs;
pub(crate) use cache::{PanelBase, PanelCache};
pub use keyboard::Keyboard;
pub use meters::Meters;

const WIDTH: f32 = 960.0;
const HEIGHT: f32 = 508.0;
const SUPERVISED_HEIGHT: f32 = 570.0;
const BASE: Rgba = Rgba::rgb8(17, 22, 28);
const CARD: Rgba = Rgba::rgb8(29, 36, 44);
const LINE: Rgba = Rgba::rgb8(54, 65, 77);
const TEXT: Rgba = Rgba::rgb8(238, 242, 245);
const DIM: Rgba = Rgba::rgb8(160, 176, 190);
const GREEN: Rgba = Rgba::rgb8(97, 227, 181);
const AMBER: Rgba = Rgba::rgb8(255, 202, 109);
const RED: Rgba = Rgba::rgb8(255, 123, 123);
const MUTE_FILL: Rgba = Rgba::rgb8(194, 45, 62);

/// Passive hover regions. These never enter pointer or keyboard hit testing.
#[derive(Default)]
pub(crate) struct Hints(Vec<(Rect, f32, &'static str)>);

impl Hints {
    fn add(&mut self, button: Rect, strip_x: f32, status: &str) {
        let text = match status {
            "mute-mon" => "Mute MON to switch",
            "park-mon" => "Mute MON at minimum",
            "lower-hp" => "Set HP to minimum",
            "monitoring" => "Input monitoring is active",
            "48v" => "Stored 48V is on",
            "linked" => "Stereo link is active",
            "hi-z" => "Hi-Z is connected",
            "gain" => "Check preamp gain",
            "effects" => "Check monitor switches",
            "focus" => "Select MON on the Twin",
            "peer-mic" => "Other input is on MIC",
            "pad-on-line" => "PAD requires MIC",
            "unavailable" => "Control unavailable",
            _ => return,
        };
        self.0.push((button, strip_x, text));
    }

    pub fn at(&self, (x, y): (f32, f32)) -> Option<(f32, &'static str)> {
        self.0.iter().find(|(r, ..)| r.contains(x, y)).map(|&(_, x, text)| (x, text))
    }

    pub fn draw(&self, cursor: (f32, f32), list: &mut rack::DrawList) {
        let Some((x, text)) = self.at(cursor) else { return };
        // The unused margin below this strip keeps meters and 48V visible.
        list.push(rack::Draw::Text {
            text: text.into(), rect: Rect::new(x - 14.0, 484.0, 206.0, 24.0),
            style: Ui::plain_style("DejaVu Sans", 12.0, false, TEXT), align: Align::Center,
        });
    }
}

pub fn assets() -> Assets {
    // No installation is probed, even for headless frames.
    let resources = Resources { root: "/nonexistent/uaconsole-panel".into(), console_version: None };
    let images = Arc::new(ImageCache::new(resources.clone()));
    Assets::from_parts(resources, Appearance::default(), images)
}

pub fn observer(model: &dyn MixerModel) -> Option<&EngineMixer> {
    model.as_any()?.downcast_ref::<EngineMixer>().filter(|m| m.panel_only())
}

/// Drop all unsent positions. This never undoes a submitted movement.
pub fn cancel_drag(model: &mut dyn MixerModel, interaction: &mut rack::Interaction) -> bool {
    let panel = model.as_any_mut().and_then(|m| m.downcast_mut::<EngineMixer>());
    let Some(panel) = panel.filter(|m| m.panel_only()) else { return false };
    let dragging = interaction.is_dragging();
    if dragging { interaction.pointer_up(); }
    panel.cancel_panel_drag() || dragging
}

pub fn overlays(assets: &Assets, model: &dyn MixerModel) -> OverlayStack {
    if observer(model).is_some() {
        OverlayStack::new(Box::new(PlaceholderHook))
    } else {
        OverlayStack::new(Box::new(crate::plugin::PluginUiHook::new(&assets.images)))
    }
}

const INPUT_WIDTH: f32 = 220.0;
const OUTPUT_WIDTH: f32 = 232.0;

fn output_width(panel: &PanelSurface) -> f32 {
    // A control room spans two columns to fit its row of switches.
    let switches = panel.outputs.iter().filter(|o| o.report.has_switches()).count();
    let rows = switches.max(usize::from(panel.talkback || panel.alt));
    panel.outputs.len().max(2 * rows) as f32 * OUTPUT_WIDTH
}

fn body_width(panel: &PanelSurface) -> f32 {
    panel.inputs.len() as f32 * INPUT_WIDTH + output_width(panel)
}

pub fn layout(panel: &PanelSurface, desktop: bool) -> WindowLayout {
    let mut l = WindowLayout::new(&ViewState::default(), 0, 0);
    l.width = WIDTH.max(body_width(panel) + 56.0);
    l.height = if desktop { HEIGHT } else { SUPERVISED_HEIGHT };
    l
}

fn label(ui: &mut Ui, r: Rect, text: &str, size: f32, color: Rgba, align: Align) {
    let style = Ui::plain_style("DejaVu Sans", size, size >= 19.0 || size <= 12.0, color);
    ui.text(text, style, r, align);
}

fn meter(ui: &mut Ui, area: Rect, r: MeterReading) {
    let Rect { x, y, w, h } = area;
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
        ui.fill(Rect::new(x + 5.0 * i as f32, y + 3.0, 3.0, h - 6.0), if lit { color } else { LINE });
    }
    label(ui, Rect::new(x + w - 56.0, y, 56.0, h), &text, 14.0,
          if r.clip { RED } else { TEXT }, Align::Right);
}

// A brief withdrawal during another control's readback changes only
// hit testing. It must not repaint the whole mixer as unsupported.
#[derive(Clone, Default)]
struct Button {
    id: Option<rack::ControlId>,
    available: bool,
}

impl Button {
    fn new(mixer: &EngineMixer, kind: PanelControl) -> Self {
        let id = mixer.panel_control(kind);
        Self { available: id.is_some() || mixer.panel_was_enabled(kind), id }
    }
}

// Keep the full row as the pointer and keyboard target, including any
// caption to the left. Only a confirmed state can name the next action.
fn mute_button(ui: &mut Ui, row: Rect, caption_width: f32, muted: Option<bool>, Button { id, available }: Button) {
    let button = row.inset(caption_width, 0.0, 0.0, 0.0);
    let Some(muted) = muted else {
        label(ui, button, "—", 12.0, DIM, Align::Center);
        return;
    };
    let (title, fill, text) = if muted {
        ("UNMUTE", MUTE_FILL, Rgba::WHITE)
    } else {
        ("MUTE", BASE, if available { TEXT } else { DIM })
    };
    ui.fill(button, if !muted && available { LINE } else { fill });
    label(ui, button, title, 12.0, text, Align::Center);
    if let Some(id) = id { ui.hit(row, id, HitKind::Tap); }
}

// Only a confirmed true state gets the active fill. Missing readback
// must stay distinct from a confirmed inactive switch.
fn switch(ui: &mut Ui, r: Rect, name: &str, state: Option<bool>, on: Rgba, Button { id, available }: Button) {
    let (fill, tint) = match state {
        Some(true) => (on, BASE),
        Some(false) if available => (LINE, TEXT),
        _ => (BASE, DIM),
    };
    ui.fill(r, fill);
    let unknown = format!("{name}  —");
    label(ui, r, if state.is_some() { name } else { &unknown }, 13.0, tint, Align::Center);
    if let (Some(id), Some(_)) = (id, state) { ui.hit(r, id, HitKind::Tap); }
}

fn input<'a>(ui: &mut Ui<'a>, bars: Option<&mut Ui<'a>>, mixer: &EngineMixer,
             strip: &InputStrip, x: f32, focus: bool, meters: &mut Meters, hints: &mut Hints) {
    let index = strip.index;
    let w = 178.0;
    ui.fill(Rect::new(x - 14.0, 78.0, w + 28.0, 406.0), CARD);
    if focus { ui.fill(Rect::new(x - 14.0, 78.0, w + 28.0, 3.0), GREEN); }
    let title = format!("INPUT  {}", index.saturating_add(1));
    label(ui, Rect::new(x, 92.0, w, 24.0), &title, 12.0, if focus { GREEN } else { DIM }, Align::Left);
    let flag = |path: &str| mixer.panel_flag(path);
    let source = mixer.panel_source(strip).unwrap_or_else(|| "—".into());
    let status = mixer.panel_relay_status(index).filter(|_| !mixer.panel_change_pending());
    // Reserve the same rows across strips, even when a switch is absent.
    // Register the source before gain to preserve the keyboard tab order.
    let row = |j| Rect::new(x, 277.0 + 32.0 * j as f32, w, 27.0);
    if strip.preamp.as_ref().is_some_and(|p| p.has_hi_z) || mixer.panel_reports(&strip.io_type_path()) {
        let selector = row(0);
        let mic_line = strip.preamp.is_some() && ["Mic", "Line"].into_iter()
            .all(|kind| strip.io_type_choices.iter().any(|choice| choice == kind));
        if mic_line && matches!(source.as_str(), "MIC" | "LINE") {
            // A MicLine grant changes the current source. Only its opposite
            // segment may consume it, including via keyboard navigation.
            let target = Button::new(mixer, PanelControl::MicLine(index));
            let half = (selector.w - 4.0) * 0.5;
            for (dx, name) in [(0.0, "MIC"), (half + 4.0, "LINE")] {
                let r = Rect::new(selector.x + dx, selector.y, half, selector.h);
                let active = source == name;
                let id = if active { Button::default() } else { target.clone() };
                if !active && !id.available {
                    if let Some(reason) = status { hints.add(r, x, reason); }
                }
                switch(ui, r, name, Some(active), GREEN, id);
            }
        } else {
            label(ui, selector, &source, 16.0, TEXT, Align::Center);
        }
    }
    if let Some(p) = strip.preamp.as_ref().filter(|p| mixer.panel_reports(&p.gain_db())) {
        let gain = mixer.panel_number(&p.gain_db());
        knob::draw(ui, mixer, PanelControl::Gain(index), Rect::new(x + 33.0, 120.0, 112.0, 112.0), gain, focus);
    } else {
        label(ui, Rect::new(x, 155.0, w, 34.0), &strip.name, 17.0, TEXT, Align::Center);
    }
    let meter_ui = bars.unwrap_or(ui);
    for (i, path) in strip.meters.iter().enumerate() {
        let (y, h) = if strip.is_stereo() { (234.0 + 21.0 * i as f32, 19.0) } else { (239.0, 24.0) };
        meter(meter_ui, Rect::new(x, y, w, h), meters.read(mixer, path));
    }
    // Stored phantom state remains visible when the source is LINE or HI-Z.
    if let Some(p) = strip.preamp.as_ref().filter(|p| mixer.panel_reports(&p.phantom())) {
        switch(ui, row(1), "48V", flag(&p.phantom()), AMBER, Button::default());
    }
    let cell = |i, j| Rect { x: x + 98.0 * i as f32, w: if i == 0 { 92.0 } else { 80.0 }, ..row(j) };
    if mixer.panel_reports(&strip.stereo()) {
        switch(ui, cell(0, 2), "Stereo link", flag(&strip.stereo()), GREEN,
               strip.preamp.as_ref().map(|_| Button::new(mixer, PanelControl::Link)).unwrap_or_default());
    }
    if let Some(p) = &strip.preamp {
        if mixer.panel_reports(&p.phase()) {
            switch(ui, cell(1, 2), "Ø Inv", flag(&p.phase()), GREEN, Button::new(mixer, PanelControl::Phase(index)));
        }
        if mixer.panel_reports(&p.low_cut()) {
            switch(ui, cell(0, 3), "Low cut", flag(&p.low_cut()), GREEN, Button::new(mixer, PanelControl::LowCut(index)));
        }
        if mixer.panel_reports(&p.pad()) {
            let mic = source == "MIC";
            let pad = mic.then(|| Button::new(mixer, PanelControl::MicPad(index))).unwrap_or_default();
            if !pad.available {
                if let Some(reason) = status {
                    hints.add(cell(1, 3), x, if mic { reason } else { "pad-on-line" });
                }
            }
            // A stored MIC pad can still be set while LINE is active.
            switch(ui, cell(1, 3), if mic { "Pad" } else { "Mic pad" }, flag(&p.pad()), GREEN, pad);
        }
    }
    if !mixer.panel_reports(&format!("{}/DirectMonitor", strip.base)) { return; }
    if let Some((monitor, muted)) = mixer.panel_input_mix(index) {
        switch(ui, Rect::new(x, 406.0, w, 32.0), "Input monitoring", Some(monitor), GREEN,
               Button::new(mixer, PanelControl::InputMonitoring(index)));
        mute_button(ui, Rect::new(x, 444.0, w, 32.0), 0.0, Some(muted),
                    Button::new(mixer, PanelControl::InputMute(index)));
        return;
    }
    let active = mixer.panel_input_monitor(index);
    let id = mixer.panel_input_action(index);
    switch(ui, Rect::new(x, 422.0, w, 42.0), "Input monitoring", active, GREEN,
           Button { available: id.is_some() || mixer.panel_was_enabled(PanelControl::Direct(index)), id });
}

fn strips<'a>(ui: &mut Ui<'a>, mut bars: Option<&mut Ui<'a>>, mixer: &EngineMixer,
              panel: &PanelSurface, meters: &mut Meters, hints: &mut Hints) {
    let selected = mixer.panel_selection();
    meters.begin(mixer.store().tree_revision(), std::time::Instant::now());
    let mut x = (layout(panel, mixer.desktop().is_some()).width - body_width(panel)) * 0.5;
    for strip in &panel.inputs {
        let active = selected == Some(strip.base.as_str());
        input(ui, bars.as_deref_mut(), mixer, strip, x + 14.0, active, meters, hints);
        x += INPUT_WIDTH;
    }
    outputs::draw(ui, bars, mixer, panel, x, selected, meters);
}

fn mark(ui: &mut Ui, x: f32, y: f32, scale: f32, color: Rgba) {
    for (i, h) in [12.0, 28.0, 20.0, 34.0, 14.0].iter().enumerate() {
        ui.fill(Rect::new(x + i as f32 * 6.0 * scale, y - h * scale * 0.5,
                          3.0 * scale, *h * scale), color);
    }
}

pub fn draw<'a>(ui: &mut Ui<'a>, bars: Option<&mut Ui<'a>>, mixer: &EngineMixer,
                panel: &PanelSurface, meters: &mut Meters, hints: &mut Hints) {
    let session = mixer.desktop();
    let window = layout(panel, session.is_some());
    let width = window.width;
    ui.fill(Rect::new(0.0, 0.0, width, window.height), BASE);
    // A listener on the local port alone does not identify this session.
    let live = session.is_none_or(|s| matches!(s.phase(),
        "observer" | "ready" | "select" | "finish" | "interrupt" | "stopping"))
        && mixer.panel_live();
    let control = mixer.panel_monitor_status();
    if !live {
        meters.reset();
        let center = window.height * 0.5;
        let state = session.map(|s| desktop::status(s, false))
            .or(control).unwrap_or("No Apollo connected");
        mark(ui, width * 0.5 - 27.0, center - 44.0, 2.0, GREEN);
        label(ui, Rect::new(28.0, center + 14.0, width - 56.0, 45.0), state, 23.0, TEXT, Align::Center);
        if let Some(s) = session {
            // Keep route status and orderly shutdown available if telemetry stops.
            desktop::system_audio(ui, s, width);
            desktop::confirmation(ui, s, width);
        }
        return;
    }
    mark(ui, 28.0, 39.0, 1.0, GREEN);
    let name = panel.name.as_deref().filter(|name| !name.is_empty())
        .unwrap_or("Open Apollo Console");
    let name_rect = if session.is_some() { Rect::new(73.0, 10.0, 290.0, 33.0) }
                    else { Rect::new(73.0, 19.0, 340.0, 40.0) };
    label(ui, name_rect, name, 23.0, TEXT, Align::Left);
    if let Some(s) = session {
        desktop::header(ui, s, control);
        desktop::system_audio(ui, s, width);
    } else {
        label(ui, Rect::new(width - 276.0, 22.0, 246.0, 34.0),
              if mixer.panel_runtime() { "LIVE    /    LOCAL" }
              else if control.is_some() { "LIVE    /    SUPERVISED" } else { "LIVE    /    READ ONLY" },
              12.0, GREEN, Align::Right);
    }
    strips(ui, bars, mixer, panel, meters, hints);
    if let Some(s) = session {
        desktop::confirmation(ui, s, width);
    } else if let Some(status) = control {
        label(ui, Rect::new(28.0, 508.0, 548.0, 32.0), status, 15.0, TEXT, Align::Left);
        if let Some((id, action)) = mixer.panel_monitor_action() {
            let r = Rect::new(604.0, 501.0, 328.0, 46.0);
            ui.fill(r, GREEN);
            label(ui, r, action, 16.0, BASE, Align::Center);
            ui.hit(r, id, HitKind::Tap);
        }
    } else {
        label(ui, Rect::new(28.0, 508.0, width - 56.0, 32.0),
              "Meters in dBFS",
              14.0, DIM, Align::Left);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use rack::{Control, ControlId, Draw};

    #[test]
    fn stereo_meters_fit_between_gain_and_switches() {
        use ua_engine::{MeterPaths, Property, Snapshot, Store, Tree};
        let assets = assets();
        let mut tree = Tree::new();
        tree.set_value("/devices/0/PanelReadOnly", true.into());
        let mut report = Property::with_value(Value::Null);
        report.extra.insert("panel_readback".into(), true.into());
        let base = "/devices/0/inputs/0";
        for key in ["IOType", "Stereo", "preamps/0/Gain", "preamps/0/48V", "preamps/0/Phase",
                    "preamps/0/LowCut", "preamps/0/Pad", "meters/0/MeterLevel", "meters/1/MeterLevel"] {
            tree.set_property(&format!("{base}/{key}"), report.clone());
        }
        let mixer = EngineMixer::new(Store::from_snapshot(Snapshot::new(tree, Default::default())));
        // A backend with a single gain for the pair. The Twin itself keeps
        // the two physical preamp strips separate even while linked.
        let mut strip = mixer.panel_surface().inputs[0].clone();
        strip.right_index = Some(1);
        strip.meters.push(MeterPaths::new(format!("{base}/meters/1")));
        let mut ui = Ui::new(&assets);
        let mut bars = Ui::new(&assets);
        input(&mut ui, Some(&mut bars), &mixer, &strip, 42.0, false, &mut Meters::default(), &mut Hints::default());
        // A missing source reading occupies the same row as MIC/LINE.
        let caption = |name: &str| ui.list.items.iter().find_map(|draw| match draw {
            Draw::Text { text, rect, .. } if rect.y >= 232.0 && text.starts_with(name) => Some(*rect),
            _ => None,
        }).unwrap();
        let source = caption("—");
        let phantom = caption("48V");
        let (link, phase) = (caption("Stereo link"), caption("Ø Inv"));
        let (cut, pad) = (caption("Low cut"), caption("Mic pad"));
        assert!(source.max_y() < phantom.y && phantom.max_y() < link.y);
        assert!(link.y == phase.y && link.max_x() < phase.x);
        assert!(cut.y == pad.y && cut.max_x() < pad.x);
        assert!(link.max_y() < cut.y && cut.max_y() < 406.0);
        assert!(ui.hits.is_empty());
        let mut lanes = Vec::new();
        for item in &bars.list.items {
            let rect = match item {
                Draw::Text { rect, .. } => { lanes.push(*rect); rect }
                Draw::Fill { rect, .. } => rect,
                _ => continue,
            };
            assert!(rect.y >= 232.0 && rect.max_y() < source.y, "{rect:?}");
        }
        assert_eq!(lanes.len(), 2);
        assert!(lanes[0].max_y() <= lanes[1].y);
    }

    #[test]
    fn strip_layout_tracks_physical_indices_and_individual_capabilities() {
        use ua_engine::{Property, Snapshot, Store, Tree};

        let assets = assets();
        for (indices, monitor, headphones) in [
            (&[0, 1][..], true, 1),
            (&[0, 2, 4, 6, 8, 10, 12, 14][..], true, 2),
            (&[4][..], false, 0),
            (&[][..], true, 0),
            (&[][..], false, 2),
        ] {
            let mut tree = Tree::new();
            tree.set_value("/devices/0/PanelReadOnly", true.into());
            let mut report = Property::with_value(Value::Null);
            report.extra.insert("panel_readback".into(), true.into());
            for &n in indices {
                let base = format!("/devices/0/inputs/{n}");
                tree.set_property(&format!("{base}/preamps/0/Gain"), report.clone());
                tree.set_property(&format!("{base}/meters/0/MeterLevel"), report.clone());
                tree.set_value(&format!("{base}/preamps/0/Phase"), true.into());
                if n == 4 { tree.set_property(&format!("{base}/preamps/0/LowCut"), report.clone()); }
            }
            if monitor {
                tree.set_value("/devices/0/outputs/21/CRMonitorLevelTapered", 0.5.into());
                for key in ["CRMonitorLevel", "Mute", "meters/0/MeterLevel", "meters/1/MeterLevel"] {
                    tree.set_property(&format!("/devices/0/outputs/21/{key}"), report.clone());
                }
            }
            for n in 0..headphones {
                let base = format!("/devices/0/outputs/{}", 22 + n);
                tree.set_value(&format!("{base}/IOType"), "Headphone".into());
                tree.set_property(&format!("{base}/CRMonitorLevel"), report.clone());
            }
            let mixer = EngineMixer::new(Store::from_snapshot(Snapshot::new(tree, Default::default())));
            let panel = mixer.panel_surface();
            let width = layout(panel, true).size().0;
            let mut ui = Ui::new(&assets);
            strips(&mut ui, None, &mixer, panel, &mut Meters::default(), &mut Hints::default());
            assert!(ui.hits.is_empty());
            let mut titles = Vec::new();
            let mut knobs = Vec::new();
            for draw in &ui.list.items {
                let rect = match draw {
                    Draw::Text { text, rect, .. } => { titles.push(text.as_str()); rect }
                    Draw::Image { dst, .. } => { knobs.push(*dst); dst }
                    Draw::Fill { rect, .. } => rect,
                    _ => continue,
                };
                assert!(rect.x >= 0.0 && rect.max_x() <= width && rect.max_y() <= HEIGHT, "{rect:?}");
            }
            assert_eq!(knobs.len(), indices.len() + headphones + usize::from(monitor));
            for (i, a) in knobs.iter().enumerate() {
                for b in &knobs[i + 1..] {
                    assert!(a.max_x() <= b.x || a.max_y() <= b.y, "{a:?} overlaps {b:?}");
                }
            }
            for n in indices { assert!(titles.contains(&format!("INPUT  {}", n + 1).as_str())); }
            assert_eq!(titles.contains(&"MONITOR  L / R"), monitor);
            assert_eq!(titles.contains(&"HEADPHONES 2"), headphones == 2);
            assert_eq!(titles.contains(&"Low cut  —"), indices.contains(&4));
            for absent in ["Ø Inv", "Stereo link", "Talkback", "Dim", "Mono", "Speakers / ALT"] {
                assert!(!titles.iter().any(|title| title.starts_with(absent)));
            }
            if indices.len() == 2 {
                assert_eq!(width, 960.0);
                assert_eq!([knobs[0].x, knobs[1].x], [75.0, 295.0]);
                let (mon, hp) = (knobs[2], knobs[3]);
                assert_eq!(mon.center().0, 700.0);
                assert!(mon.w > hp.w && mon.max_y() <= hp.y);
                assert!(mon.contains(700.0, 190.0) && hp.contains(846.0, 423.0));
            }
        }
    }

    #[test]
    fn control_room_groups_reported_status_and_stays_clear_of_headphones() {
        use ua_engine::{Property, Snapshot, Store, Tree};
        let assets = assets();
        let mut tree = Tree::new();
        tree.set_value("/devices/0/PanelReadOnly", true.into());
        tree.set_value("/devices/0/outputs/21/CRMonitorLevelTapered", 0.5.into());
        tree.set_value("/devices/0/outputs/22/IOType", "Headphone".into());
        let mut report = Property::with_value(Value::Null);
        report.extra.insert("panel_readback".into(), true.into());
        for path in ["/devices/0/outputs/21/CRMonitorLevel", "/devices/0/outputs/22/CRMonitorLevel",
                     "/devices/0/outputs/21/Mute", "/devices/0/outputs/21/DimOn",
                     "/devices/0/outputs/21/MixToMono",
                     "/devices/0/AltMonSelection", "/TalkbackOn"] {
            tree.set_property(path, report.clone());
        }
        let mixer = EngineMixer::new(Store::from_snapshot(Snapshot::new(tree, Default::default())));
        let mut ui = Ui::new(&assets);
        strips(&mut ui, None, &mixer, mixer.panel_surface(), &mut Meters::default(), &mut Hints::default());
        assert!(ui.hits.is_empty());
        let caption = |name: &str| ui.list.items.iter().find_map(|draw| match draw {
            Draw::Text { text, rect, .. } if text.starts_with(name) => Some(*rect),
            _ => None,
        }).unwrap();
        let header = caption("Control room");
        let speakers = caption("Speakers / ALT");
        let hp = caption("HEADPHONES");
        assert!(header.max_y() <= speakers.y && header.max_x() <= hp.x);
        for name in ["Dim", "Talkback", "Mono"] {
            let button = caption(name);
            assert!(button.x >= header.x && button.max_x() <= header.max_x());
            assert!(speakers.max_y() <= button.y && button.max_y() <= 476.0);
        }
    }

    #[test]
    fn mute_title_and_red_fill_follow_readback_even_when_read_only() {
        let assets = assets();
        let row = Rect::new(42.0, 422.0, 178.0, 42.0);
        let id = ControlId { strip: "panel".into(), control: Control::MonitorMute };
        for enabled in [false, true] {
            for (muted, title) in [(None, "—"), (Some(false), "MUTE"), (Some(true), "UNMUTE")] {
                let mut ui = Ui::new(&assets);
                mute_button(&mut ui, row, 78.0, muted, Button { id: enabled.then(|| id.clone()), available: enabled });
                assert_eq!(ui.list.text_in(row).as_deref(), Some(title));
                assert_eq!(ui.hit_rect(&id), (enabled && muted.is_some()).then_some(row));
                let red = ui.list.items.iter().any(|d| matches!(d, Draw::Fill { color, .. }
                    if color.a == 1.0 && color.r > 0.7 && color.g < 0.3 && color.b < 0.3));
                assert_eq!(red, muted == Some(true));
            }
        }
    }
}
