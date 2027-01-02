//! A monitor can use the full top row when the only other outputs are
//! headphone levels. Outputs with their own meters or switches keep columns.
use super::*;

pub(super) fn title(output: &PanelOutput, headphones: usize) -> String {
    match output.knob {
        Some(PanelControl::Level) => "Monitor".into(),
        Some(PanelControl::Headphones(1)) if headphones == 1 => "Headphones".into(),
        Some(PanelControl::Headphones(n)) => format!("Headphones {n}"),
        _ => output.report.name.clone(),
    }
}

const HP_WIDTH: f32 = 144.0;
const ROOM_TOP: f32 = 344.0;

pub(super) fn draw<'a>(ui: &mut Ui<'a>, mut bars: Option<&mut Ui<'a>>, mixer: &EngineMixer,
                       panel: &PanelSurface, x: f32, selected: Option<&str>, meters: &mut Meters) {
    let w = output_width(panel);
    if w == 0.0 { return; }
    ui.fill(Rect::new(x, 78.0, w, 406.0), CARD);

    let headphones = panel.headphones;
    let stacked = matches!(panel.outputs.as_slice(), [mon, rest @ ..]
        if mon.knob == Some(PanelControl::Level) && rest.iter().all(|out|
            matches!(out.knob, Some(PanelControl::Headphones(_)))
                && out.report.meters.is_empty() && !out.report.has_switches()));
    let hp_width = if stacked { headphones as f32 * HP_WIDTH } else { 0.0 };
    let column = if stacked { w } else { w / panel.outputs.len().max(1) as f32 };
    for (i, output) in panel.outputs.iter().enumerate() {
        let compact = stacked && i != 0;
        let (left, top, width, size, y) = if compact {
            (x + w - 14.0 - hp_width + (i - 1) as f32 * HP_WIDTH, ROOM_TOP, HP_WIDTH, 116.0, 365.0)
        } else {
            (x + i as f32 * column, 78.0, column, if stacked { 154.0 } else { 132.0 }, 106.0)
        };
        let focus = selected == Some(output.report.base.as_str());
        if focus { ui.fill(Rect::new(left, top, width, 3.0), GREEN); }
        if i != 0 && !compact { ui.fill(Rect::new(left, 101.0, 1.0, 126.0), LINE); }
        let mut name = title(output, headphones).to_uppercase();
        if output.knob == Some(PanelControl::Level) && output.report.meters.len() == 2 {
            name.push_str("  L / R");
        }
        let heading = Rect::new(left, top + if compact { 4.0 } else { 7.0 }, width, 18.0);
        label(ui, heading, &name, 12.0, if focus { GREEN } else { DIM }, Align::Center);
        if output.report.level.is_none() {
            if let Some(source) = mixer.surface_headphone_mix(output) {
                label(ui, Rect::new(left, y + 34., width, 16.), "SOURCE", 10., DIM, Align::Center);
                label(ui, Rect::new(left, y + 54., width, 26.), &source, 18., TEXT, Align::Center);
            }
            continue;
        }
        let db = mixer.surface_output_db(output);
        if let Some(kind) = output.knob {
            knob::draw(ui, mixer, kind, Rect::new(left + (width - size) / 2.0, y, size, size), db, focus);
        } else {
            let text = db.map_or_else(|| "—".into(), tapers::format_monitor_db);
            label(ui, Rect::new(left, 156.0, width, 32.0), &text, 18.0, TEXT, Align::Center);
        }
    }

    let metered = panel.outputs.iter().filter(|o| !o.report.meters.is_empty());
    let width = w / metered.clone().count().max(1) as f32;
    for (j, output) in metered.enumerate() {
        let left = x + width * j as f32;
        if stacked {
            label(ui, Rect::new(left + width - 70.0, 238.0, 56.0, 20.0), "dBFS", 11.0, DIM, Align::Right);
        } else {
            let text = format!("{}   ·   dBFS", title(output, headphones).to_uppercase());
            label(ui, Rect::new(left, 238.0, width, 20.0), &text, 11.0, DIM, Align::Center);
        }
        let lanes = &output.report.meters;
        for (i, path) in lanes.iter().enumerate() {
            let y = 261.0 + i as f32 * 22.0;
            let side = if lanes.len() == 1 { "" } else if i == 0 { "L" } else { "R" };
            label(ui, Rect::new(left + 14.0, y, 25.0, 19.0), side, 12.0, DIM, Align::Left);
            let area = Rect::new(left + 56.0, y, width - 70.0, 19.0);
            meter(bars.as_deref_mut().unwrap_or(ui), area, meters.read(mixer, path));
        }
    }
    // A numeric or missing mute flag cannot identify the next action.
    let state = |path: &str| mixer.surface_flag(path);
    let groups = panel.outputs.iter().filter(|o| o.report.has_switches());
    let count = groups.clone().count().max(1);
    let width = w / count as f32;
    for (i, group) in groups.map(Some).chain(std::iter::once(None)).take(count).enumerate() {
        let left = x + i as f32 * width + 14.0;
        let mon = group.is_some_and(|out| out.knob == Some(PanelControl::Level));
        let action = |kind| if mon { mixer.surface_switch(kind) } else { Button::default() };
        let report = group.map(|out| &out.report);
        if let Some(out) = report && let Some(mute) = out.mute.as_deref() {
            let name = if mon { "MON" } else { &out.name };
            let caption = if mon { 42.0 } else { 89.0 };
            let row = Rect::new(left, 306.0, width - 28.0, 30.0);
            label(ui, Rect::new(left, row.y, caption, row.h), name, 12.0, TEXT, Align::Left);
            let button = action(PanelControl::Mute);
            let muted_label = muted_label(&button, mixer, mon && mixer.panel_mute_status_only(button.available));
            mute_button(ui, row, caption, state(mute), button, muted_label);
        }

        let dim = report.and_then(|out| out.dim.as_deref());
        let mono = report.and_then(|out| out.mono.as_deref());
        let talkback = (i == 0 && panel.talkback).then_some("/TalkbackOn");
        let controls = [
            (dim, "Dim", AMBER, action(PanelControl::Dim)),
            (talkback, "Talkback", AMBER, Button::default()),
            (mono, "Mono", GREEN, action(PanelControl::Mono)),
        ];
        let n = controls.iter().filter(|c| c.0.is_some()).count();
        let alt = i == 0 && panel.alt;
        if n == 0 && !alt { continue; }
        let room = Rect::new(left, ROOM_TOP, width - 28.0 - hp_width, 132.0);
        ui.fill(room, LINE);
        ui.fill(room.inset(1.0, 1.0, 1.0, 1.0), BASE);
        let section = if i == 0 { "Control room" } else { "Output controls" };
        let content = room.inset(10.0, 0.0, 10.0, 0.0);
        label(ui, Rect::new(content.x, 350.0, content.w, 24.0), section, 12.0, DIM, Align::Left);
        if alt { speakers(ui, mixer, Rect::new(content.x, 382.0, content.w, 36.0)); }
        if n == 0 { continue; }
        let pitch = (content.w + 6.0) / n as f32;
        let mut dx = content.x;
        for (path, name, color, id) in controls {
            if let Some(path) = path {
                switch(ui, Rect::new(dx, 430.0, pitch - 6.0, 32.0), name, state(path), color, id);
                dx += pitch;
            }
        }
    }
}

fn speakers(ui: &mut Ui, mixer: &EngineMixer, r: Rect) {
    let speakers = match mixer.surface_alt_selection() {
        Some(0) => "Main".into(),
        Some(n) => format!("ALT {n}"),
        None => "—".into(),
    };
    ui.fill(r, CARD);
    label(ui, Rect::new(r.x + 10.0, r.y, r.w - 112.0, r.h), "Speakers / ALT", 13.0, TEXT, Align::Left);
    label(ui, Rect::new(r.max_x() - 96.0, r.y, 86.0, r.h), &speakers, 13.0, DIM, Align::Right);
}
