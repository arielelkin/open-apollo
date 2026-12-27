//! Shared, code-drawn encoders. One 2x raster per control, replaced only on
//! a change of position, focus or interaction state.
use super::*;
use houston::ImageData;
use std::f32::consts::PI;

fn face(size: u32, position: Option<f64>, focus: bool, enabled: bool, muted: bool) -> ImageData {
    let n = size * 2;
    let r = size as f32;
    let sweep = 0.75 * PI;
    let stop = (2.0 * position.unwrap_or(0.0) as f32 - 1.0) * sweep;
    let (sin, cos) = stop.sin_cos();
    let accent = if muted { RED } else if focus { GREEN } else if enabled { BLUE } else { DIM };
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
                    if enabled { BLUE } else { LINE }
                } else {
                    let light = (12.0 - 11.0 * y) as u8;
                    Rgba::rgb8(17 + light, 24 + light, 33 + light)
                }
            } else if (0.86..0.94).contains(&radius) && angle.abs() <= sweep {
                if position.is_some() && angle <= stop { accent } else { LINE }
            } else {
                Rgba::rgb8(0, 0, 0).with_alpha(0.0)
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
    let position = preview.or(db).map(|db| kind.ring_position(db));
    let muted = kind == PanelControl::Level && mixer.store().topology().monitor.as_ref()
        .and_then(|output| mixer.panel_value(&output.mute())).and_then(Value::as_bool) == Some(true);
    let fingerprint = position.map_or(0, |v| (v * 10000.0).round() as u64 + 1) * 8
        + u64::from(muted) * 4
        + u64::from(focus) * 2 + u64::from(action.is_some());
    if let Some(key) = ui.assets.images.put_raster(&format!("panel/{kind:?}"), fingerprint, || {
        Some(face(r.w as u32, position, focus, action.is_some(), muted))
    }) {
        ui.image(&key, r, None, None, 1.0);
    }
    let value = db.map_or_else(|| "—".into(), |db| readout(kind, db));
    let inactive = if action.is_none() { mixer.panel_inactive_caption(kind) } else { None };
    let secondary = if let Some(target) = preview {
        Some((format!("Target {}", readout(kind, target)), AMBER))
    } else if let Some(caption) = inactive {
        Some((caption.into(), DIM))
    } else if let PanelControl::Gain(i) = kind {
        Some(match mixer.panel_gain_limit(i) {
            Some(max) => (format!("Max {max} dB"), BLUE),
            None => ("GAIN".to_owned(), DIM),
        })
    } else if kind == PanelControl::Level && mixer.panel_monitor_lower_only() {
        Some(("Lower only".into(), BLUE))
    } else if matches!(kind, PanelControl::Headphones(_)) && db.is_some() {
        Some(if action.is_none() {
            ("Read only".into(), DIM)
        } else if let Some(limit) = mixer.panel_hp_raise_limit_db() {
            (format!("Up to {}", tapers::format_monitor_db(limit)), BLUE)
        } else {
            ("Lower only".into(), BLUE)
        })
    } else {
        None
    };
    let y = r.y + r.h * 0.5;
    let text = Rect::new(r.x, y - if secondary.is_some() { 22.0 } else { 13.0 }, r.w, 26.0);
    label(ui, text, &value, if input { 15.0 } else { 16.0 }, TEXT, Align::Center);
    if let Some((caption, tint)) = secondary {
        label(ui, Rect::new(r.x, y + 3.0, r.w, 19.0), &caption, 10.0, tint, Align::Center);
    }
    if let (Some(id), Some(db)) = (action, db) {
        let (value, steps) = kind.encoder(db);
        ui.hit(r, id, HitKind::Encoder { value, steps, span: 300.0 });
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn output_rings_track_the_taper_without_rescaling_gestures() {
        for kind in [PanelControl::Level, PanelControl::Headphones(1)] {
            for (raw, step) in [(0, 0), (1, 1), (42, 2), (72, 3), (131, 13),
                                (140, 15), (148, 17), (156, 19), (192, 54)] {
                let db = (raw as f64 - 192.0) / 2.0;
                assert!((kind.ring_position(db) - step as f64 / 54.0).abs() < 0.002);
            }
            for raw in 0..=192 {
                let db = (raw as f64 - 192.0) / 2.0;
                assert!(kind.ring_position(db) <= kind.ring_position(db + 0.5));
                assert_eq!(kind.encoder(db), (raw as f64 / 192.0, 192));
            }
        }
        let gain = PanelControl::Gain(0);
        assert_eq!(gain.ring_position(37.0), gain.encoder(37.0).0);
    }

    #[test]
    fn minimum_headphone_level_is_not_a_mute_receipt() {
        assert_eq!(readout(PanelControl::Headphones(1), -96.0), "MIN");
        assert_eq!(readout(PanelControl::Headphones(1), -95.5), "-95.5 dB");
        assert_eq!(readout(PanelControl::Level, -96.0), "-INF");
    }
}
