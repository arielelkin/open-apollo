//! Shared, code-drawn encoders. One 2x raster per control, replaced only on
//! a change of position, focus or interaction state.
use super::*;
use houston::ImageData;
use std::f32::consts::PI;

#[derive(Clone, Copy)]
struct Position {
    pointer: f64,
    ring: f64,
}

fn position(kind: PanelControl, db: f64) -> Position {
    // The white pointer follows vertical motion. Only the outer indicator
    // follows the device taper, which can map several levels to one angle.
    Position { pointer: kind.encoder(db).0, ring: kind.ring_position(db) }
}

fn face(size: u32, position: Option<Position>, output: bool, focus: bool, enabled: bool, muted: bool) -> ImageData {
    let n = size * 2;
    let r = size as f32;
    let sweep = 0.75 * PI;
    let to_angle = |v: f64| (2.0 * v as f32 - 1.0) * sweep;
    let stop = to_angle(position.map_or(0.0, |p| p.ring));
    let (sin, cos) = to_angle(position.map_or(0.0, |p| p.pointer)).sin_cos();
    let arc = if output { 0.88..0.96 } else { 0.86..0.94 };
    let clear = Rgba::rgb8(0, 0, 0).with_alpha(0.0);
    let accent = if muted { RED } else if focus { GREEN } else if enabled { TEXT } else { DIM };
    let mut rgba = Vec::with_capacity((n * n * 4) as usize);
    for row in 0..n {
        let y = (row as f32 + 0.5) / r - 1.0;
        for col in 0..n {
            let x = (col as f32 + 0.5) / r - 1.0;
            let radius = x.hypot(y);
            let angle = x.atan2(-y);
            let color = if radius < 0.79 {
                let along = x * sin - y * cos;
                let across = x * cos + y * sin;
                if position.is_some() && along > 0.56 && across.abs() < 0.032 {
                    TEXT
                } else if radius > 0.75 {
                    LINE
                } else {
                    let light = (12.0 - 11.0 * y) as u8;
                    Rgba::rgb8(17 + light, 24 + light, 33 + light)
                }
            } else if arc.contains(&radius) && angle.abs() <= sweep {
                // Separate the output LED arc from the continuous pointer.
                let gap = output && ((angle + sweep) * 27.0 / sweep).fract() < 0.18;
                if gap { clear } else if position.is_some() && angle <= stop { accent } else { LINE }
            } else {
                clear
            };
            for v in [color.r, color.g, color.b, color.a] {
                rgba.push((255.0 * v).round() as u8);
            }
        }
    }
    ImageData { width: n, height: n, rgba }
}

fn readout(kind: PanelControl, db: f64) -> String {
    match kind {
        PanelControl::Gain(_) => format!("{db:.0} dB"),
        // The headphone encoder reports its minimum, not a mute state.
        PanelControl::Headphones(_) if db <= tapers::monitor::MIN_DB => "MIN".into(),
        _ => tapers::format_monitor_db(db),
    }
}

pub(super) fn draw(ui: &mut Ui, mixer: &EngineMixer, kind: PanelControl, r: Rect, db: Option<f64>, focus: bool) {
    let input = matches!(kind, PanelControl::Gain(_));
    let action = mixer.panel_control(kind);
    let preview = mixer.panel_preview(kind);
    let shown = preview.or(db);
    let enabled = action.is_some() || preview.is_some() || mixer.panel_was_enabled(kind);
    let position = shown.map(|db| position(kind, db));
    let muted = kind == PanelControl::Level && mixer.store().topology().monitor.as_ref()
        .and_then(|output| mixer.panel_value(&output.mute())).and_then(Value::as_bool) == Some(true);
    let fingerprint = ((r.w as u64) << 32) + position.map_or(0, |p| (p.pointer * 10000.0).round() as u64 + 1) * 8
        + u64::from(muted) * 4
        + u64::from(focus) * 2 + u64::from(enabled);
    if let Some(key) = ui.assets.images.put_raster(&format!("panel/{kind:?}"), fingerprint, || {
        Some(face(r.w as u32, position, !input, focus, enabled, muted))
    }) {
        ui.image(&key, r, None, None, 1.0);
    }
    let value = shown.map_or_else(|| "—".into(), |db| readout(kind, db));
    let text = Rect::new(r.x, r.y + r.h * 0.5 - 13.0, r.w, 26.0);
    let color = if preview.is_some() { AMBER } else if enabled { TEXT } else { DIM };
    let size = if input { 15.0 } else if r.w < 130.0 { 14.0 } else { 16.0 };
    label(ui, text, &value, size, color, Align::Center);
    if let (Some(id), Some(db)) = (action, db) {
        let (value, steps) = kind.encoder(db);
        ui.hit(r, id, HitKind::Encoder { value, steps, span: 300.0 });
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn output_pointers_move_uniformly_while_outer_rings_track_the_taper() {
        for kind in [PanelControl::Level, PanelControl::Headphones(1)] {
            for (raw, step) in [(0, 0), (1, 1), (42, 2), (72, 3), (131, 13),
                                (140, 15), (148, 17), (156, 19), (192, 54)] {
                let db = (raw as f64 - 192.0) / 2.0;
                assert!((position(kind, db).ring - step as f64 / 54.0).abs() < 0.002);
            }
            for raw in 0..=192 {
                let db = (raw as f64 - 192.0) / 2.0;
                assert!(position(kind, db).ring <= position(kind, db + 0.5).ring);
                assert_eq!(position(kind, db).pointer, raw as f64 / 192.0);
                assert_eq!(kind.encoder(db), (raw as f64 / 192.0, 192));
            }
        }
        let gain = PanelControl::Gain(0);
        assert_eq!(position(gain, 37.0).ring, position(gain, 37.0).pointer);
    }

    #[test]
    fn minimum_headphone_level_is_not_a_mute_receipt() {
        assert_eq!(readout(PanelControl::Headphones(1), -96.0), "MIN");
        assert_eq!(readout(PanelControl::Headphones(1), -95.5), "-95.5 dB");
        assert_eq!(readout(PanelControl::Level, -96.0), "-INF");
    }
}
