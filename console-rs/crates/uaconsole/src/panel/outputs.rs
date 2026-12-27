//! Output columns share a level row, with space below for the reported
//! meter pairs and switch groups. A single stereo meter can span the room.
use super::*;

pub(super) fn title(output: &PanelOutput, headphones: usize) -> String {
    match output.knob {
        Some(PanelControl::Level) => "Monitor".into(),
        Some(PanelControl::Headphones(1)) if headphones == 1 => "Headphones".into(),
        Some(PanelControl::Headphones(n)) => format!("Headphones {n}"),
        _ => output.name.clone(),
    }
}

pub(super) fn draw<'a>(ui: &mut Ui<'a>, mut bars: Option<&mut Ui<'a>>, mixer: &EngineMixer,
                       panel: &PanelSurface, x: f32, selected: Option<&str>, meters: &mut Meters) {
    let w = output_width(panel);
    if w == 0.0 { return; }
    ui.fill(Rect::new(x, 78.0, w, 406.0), CARD);

    let headphones = panel.headphones;
    let column = w / panel.outputs.len().max(1) as f32;
    for (i, output) in panel.outputs.iter().enumerate() {
        let left = x + i as f32 * column;
        let focus = selected == Some(output.base.as_str());
        if focus { ui.fill(Rect::new(left, 78.0, column, 3.0), GREEN); }
        if i != 0 { ui.fill(Rect::new(left, 101.0, 1.0, 140.0), LINE); }
        let mut name = title(output, headphones).to_uppercase();
        if output.knob == Some(PanelControl::Level) && output.meters.len() == 2 {
            name.push_str("  L / R");
        }
        label(ui, Rect::new(left, 92.0, column, 24.0), &name, 12.0, if focus { GREEN } else { DIM }, Align::Center);
        let path = format!("{}/CRMonitorLevel", output.base);
        if !mixer.panel_reports(&path) { continue; }
        let db = mixer.panel_value(&path).and_then(Value::as_f64);
        if let Some(kind) = output.knob {
            knob::draw(ui, mixer, kind, Rect::new(left + (column - 142.0) / 2.0, 120.0, 142.0, 142.0), db, focus);
        } else {
            let text = db.map_or_else(|| "—".into(), tapers::format_monitor_db);
            label(ui, Rect::new(left, 170.0, column, 32.0), &text, 18.0, TEXT, Align::Center);
        }
    }

    let metered = panel.outputs.iter().filter(|o| !o.meters.is_empty());
    let width = w / metered.clone().count().max(1) as f32;
    for (j, output) in metered.enumerate() {
        let left = x + width * j as f32;
        let text = format!("{}   ·   dBFS", title(output, headphones).to_uppercase());
        label(ui, Rect::new(left, 265.0, width, 20.0), &text, 11.0, DIM, Align::Center);
        for (i, path) in output.meters.iter().enumerate() {
            let y = 285.0 + i as f32 * 31.0;
            let side = if output.meters.len() == 1 { "" } else if i == 0 { "L" } else { "R" };
            label(ui, Rect::new(left + 22.0, y, 25.0, 24.0), side, 12.0, DIM, Align::Left);
            let area = Rect::new(left + 48.0, y, width - 70.0, 24.0);
            meter(bars.as_deref_mut().unwrap_or(ui), area, meters.read(mixer.store(), path));
        }
    }
    // A numeric or missing mute flag cannot identify the next action.
    let state = |path: &str| match mixer.panel_value(path) {
        Some(Value::Bool(value)) => Some(*value),
        _ => None,
    };
    let groups = panel.outputs.iter().filter(|o| o.switches);
    let count = groups.clone().count().max(1);
    let width = w / count as f32;
    for (i, group) in groups.map(Some).chain(std::iter::once(None)).take(count).enumerate() {
        let left = x + (i as f32 + 0.5) * width - 210.0;
        let mon = group.is_some_and(|out| out.knob == Some(PanelControl::Level));
        let action = |kind| if mon { mixer.panel_control(kind) } else { None };
        if let Some(out) = group {
            let mute = format!("{}/Mute", out.base);
            if mixer.panel_reports(&mute) {
                let name = if mon { "MON" } else { &out.name };
                label(ui, Rect::new(left, 350.0, 87.0, 40.0), name, 12.0, TEXT, Align::Left);
                mute_button(ui, Rect::new(left, 350.0, 202.0, 40.0), 89.0, state(&mute), action(PanelControl::Mute));
            }
        }
        if i == 0 && panel.alt { speakers(ui, mixer, left + 214.0); }

        let reported = |key| group.map(|out| format!("{}/{key}", out.base))
            .filter(|path| mixer.panel_reports(path));
        let dim = reported("DimOn");
        let mono = reported("MixToMono");
        let talkback = (i == 0 && panel.talkback).then_some("/TalkbackOn");
        let controls = [
            (dim.as_deref(), "Dim", AMBER, action(PanelControl::Dim)),
            (talkback, "Talkback", AMBER, None),
            (mono.as_deref(), "Mono", GREEN, action(PanelControl::Mono)),
        ];
        let n = controls.iter().filter(|c| c.0.is_some()).count();
        if n == 0 { continue; }
        let room = Rect::new(left - 8.0, 399.0, 436.0, 76.0);
        ui.fill(room, LINE);
        ui.fill(room.inset(1.0, 1.0, 1.0, 1.0), BASE);
        let section = if i == 0 { "Control room" } else { "Output controls" };
        label(ui, Rect::new(left, 401.0, 420.0, 24.0), section, 12.0, DIM, Align::Left);
        let pitch = 428.0 / n as f32;
        let mut dx = left;
        for (path, name, color, id) in controls {
            if let Some(path) = path {
                switch(ui, Rect::new(dx, 428.0, pitch - 8.0, 38.0), name, state(path), color, id);
                dx += pitch;
            }
        }
    }
}

fn speakers(ui: &mut Ui, mixer: &EngineMixer, left: f32) {
    let speakers = match mixer.panel_value("/devices/0/AltMonSelection").and_then(Value::as_i64) {
        Some(0) => "Main".into(),
        Some(n) if n > 0 => format!("ALT {n}"),
        _ => "—".into(),
    };
    let r = Rect::new(left, 350.0, 206.0, 40.0);
    control_face(ui, r, false, BASE);
    label(ui, Rect::new(r.x + 10.0, r.y, 100.0, r.h), "Speakers / ALT", 13.0, TEXT, Align::Left);
    label(ui, Rect::new(r.x + 108.0, r.y, 86.0, r.h), &speakers, 13.0, DIM, Align::Right);
}
