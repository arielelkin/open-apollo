//! Shared, code-drawn encoders. One 2x raster per control, replaced only on
//! a change of position, focus or interaction state.
use super::*;
use houston::ImageData;
use std::f32::consts::PI;

pub(super) fn face(size: u32, position: Option<f64>, focus: bool, enabled: bool, muted: bool) -> ImageData {
    let n = size * 2;
    let r = size as f32;
    let sweep = 0.75 * PI;
    let stop = (2.0 * position.unwrap_or(0.0) as f32 - 1.0) * sweep;
    let (sin, cos) = stop.sin_cos();
    let arc = 0.88..0.96;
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
                let gap = ((angle + sweep) * 27.0 / sweep).fract() < 0.18;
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
        PanelControl::Headphones(_) => tapers::format_headphone_db(db),
        _ => tapers::format_monitor_db(db),
    }
}

pub(super) fn draw(ui: &mut Ui, mixer: &EngineMixer, kind: PanelControl, r: Rect, db: Option<f64>, focus: bool) {
    let input = matches!(kind, PanelControl::Gain(_));
    let custom = match kind {
        PanelControl::Gain(index) => mixer.surface_gain_custom_text(index),
        _ => None,
    };
    let action = mixer.surface_control(kind);
    // A custom readout has no standard dB position or encoder.
    let db = db.filter(|_| custom.is_none());
    let preview = mixer.panel_preview(kind).filter(|_| custom.is_none());
    let shown = preview.or(db);
    let enabled = action.is_some() || preview.is_some() || mixer.panel_was_enabled(kind);
    // Both indicators follow the device taper. Only gestures use the linear encoder.
    let position = shown.map(|db| mixer.surface_ring_position(kind, db));
    let muted = kind == PanelControl::Level && mixer.surface_device()
        .and_then(|device| mixer.store().topology_for_device(device))
        .and_then(|t| t.monitor.as_ref())
        .and_then(|output| mixer.surface_flag(&output.mute())) == Some(true);
    let fingerprint = ((r.w as u64) << 32) + position.map_or(0, |p| (p * 10000.0).round() as u64 + 1) * 8
        + u64::from(muted) * 4
        + u64::from(focus) * 2 + u64::from(enabled);
    if let Some(key) = ui.assets.images.put_raster(&format!("panel/{kind:?}"), fingerprint, || {
        Some(face(r.w as u32, position, focus, enabled, muted))
    }) {
        ui.image(&key, r, None, None, 1.0);
    }
    let value = match (custom, shown) {
        (Some(text), _) => text.to_owned(),
        (None, Some(db)) => readout(kind, db),
        (None, None) => "—".into(),
    };
    let text = Rect::new(r.x, r.y + r.h * 0.5 - 13.0, r.w, 26.0);
    let color = if preview.is_some() { AMBER } else if enabled { TEXT } else { DIM };
    let size = if input { 15.0 } else if r.w < 130.0 { 14.0 } else { 16.0 };
    label(ui, text, &value, size, color, Align::Center);
    if mixer.panel_turning(kind) {
        for edge in keyboard::outline(r) { ui.fill(edge, AMBER); }
    }
    if let (Some(id), Some(db)) = (action, db) {
        let (value, steps) = mixer.surface_encoder(kind, db);
        ui.hit(r, id, HitKind::Encoder { value, steps, span: 300.0 });
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stock_gain_cards_use_custom_text_without_a_standard_position() {
        use rack::Draw;
        use ua_engine::{Snapshot, Store, Tree};

        let cases = [
            (0, Some(Value::from(10.0)), Value::from("---"), "10 dB", false),
            (1, Some(Value::from(21.0)), Value::Null, "21 dB", false),
            (2, Some(Value::Null), Value::from("---"), "—", false),
            (3, Some(Value::from(43.0)), Value::from("Step  4"), "Step  4", true),
            (4, None, Value::from("2.5 ×"), "2.5 ×", true),
        ];
        let mut tree = Tree::new();
        tree.set_value("/devices/7/DeviceTypeID", "Apollo x8p".into());
        for (index, db, custom, _, _) in &cases {
            let base = format!("/devices/7/inputs/{index}");
            tree.set_value(&format!("{base}/IOType"), "Mic".into());
            tree.set_value(&format!("{base}/Stereo"), false.into());
            if let Some(db) = db {
                tree.set_value(&format!("{base}/preamps/0/Gain"), db.clone());
            }
            tree.set_value(&format!("{base}/preamps/0/PreampGainCustomDisplayText"), custom.clone());
        }
        let mut mixer = EngineMixer::new(Store::from_snapshot(Snapshot::new(tree, Default::default())));
        mixer.select_panel_device(7);
        let assets = assets();
        assert_eq!(mixer.panel_surface().inputs.len(), cases.len());
        for (strip, card) in input_cards(mixer.panel_surface(), true) {
            let (_, _, _, expected, custom) = &cases[strip.index];
            let mut ui = Ui::new(&assets);
            super::super::input(&mut ui, None, &mixer, strip, card, false, false, &mut Meters::default(), &mut vec![]);
            let (key, dial) = ui.list.items.iter().find_map(|draw| match draw {
                Draw::Image { key, dst, .. } => Some((key, dst)),
                _ => None,
            }).unwrap();
            assert_eq!(ui.list.text_in(*dial).as_deref(), Some(*expected));
            if *custom {
                let raster = assets.images.get(key).unwrap();
                assert_eq!(raster.rgba, face(dial.w as u32, None, false, false, false).rgba);
            }
            assert!(ui.hits.is_empty());
        }
    }

    #[test]
    fn observer_gain_dial_keeps_its_db_readout() {
        use ua_engine::{Snapshot, Store, Tree};

        let mut tree = Tree::new();
        tree.set_value("/devices/0/PanelReadOnly", true.into());
        tree.set_value("/devices/0/inputs/0/preamps/0/PreampGainCustomDisplayText", "Step 4".into());
        let mixer = EngineMixer::new(Store::from_snapshot(Snapshot::new(tree, Default::default())));
        let assets = assets();
        let mut ui = Ui::new(&assets);
        let dial = Rect::new(0.0, 0.0, 112.0, 112.0);
        draw(&mut ui, &mixer, PanelControl::Gain(0), dial, Some(37.0), false);
        assert_eq!(ui.list.text_in(dial).as_deref(), Some("37 dB"));
    }

    #[test]
    fn dash_tracks_the_end_of_the_segmented_ring() {
        use PanelControl::{Gain, Headphones, Level};
        for (kind, size) in [(Level, 154), (Headphones(1), 116), (Gain(0), 112), (Gain(1), 112)] {
            let levels = match kind {
                Gain(_) => [10.0, 21.0, 29.0, 37.0, 55.0, 65.0],
                _ => [-96.0, -48.0, -34.0, -22.0, -10.0, 0.0],
            };
            for db in levels {
                let position = kind.ring_position(db);
                let image = face(size, Some(position), true, true, false);
                let sample = |radius: f32, segment: f32| {
                    let angle = (segment / 54.0 - 0.5) * 1.5 * PI;
                    let x = (size as f32 * (1.0 + radius * angle.sin())) as usize;
                    let y = (size as f32 * (1.0 - radius * angle.cos())) as usize;
                    let i = (y * image.width as usize + x) * 4;
                    &image.rgba[i..i + 4]
                };
                let end = position as f32 * 54.0;
                let slot = end.floor();
                let rgba = |c: Rgba| [c.r, c.g, c.b, c.a].map(|v| (v * 255.0).round() as u8);
                assert_eq!(sample(0.67, end), rgba(TEXT), "dash {kind:?} {db}");
                // Check the whole segments beside the tip and the midpoint of a gap.
                if slot > 0.0 {
                    assert_eq!(sample(0.92, slot - 0.5), rgba(GREEN), "lit {kind:?} {db}");
                    assert_eq!(sample(0.92, slot - 0.91)[3], 0, "gap {kind:?} {db}");
                }
                if slot < 53.0 {
                    assert_eq!(sample(0.92, slot + 1.5), rgba(LINE), "dark {kind:?} {db}");
                }
            }
        }
    }

    #[test]
    fn output_angles_follow_the_taper_while_gestures_keep_half_db_steps() {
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
