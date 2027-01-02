//! Older owners report five positions. Only a complete extended snapshot
//! enables the channel strip, including its dynamics and routing controls.
use super::*;

pub(super) fn draw(
    ui: &mut Ui,
    face: Rect,
    target: &Arc<str>,
    fx: InputEditor,
    positions: [u32; 5],
    active: Option<usize>,
    artwork: Option<&plugin_ui::neve::NevePanel>,
) {
    if let Some(panel) = artwork {
        let mut values = positions.map(|v| v as f32 / 32768.);
        values[4] = positions[4] as f32;
        panel.build_power(ui, face, target, values, active.map_or(-1, |i| i as i32), !fx.bypassed);
        return;
    }
    let scale = face.w / SIZE.0 as f32;
    let r = |x: f32, y: f32, w: f32, h: f32| Rect::new(face.x + x * scale, face.y + y * scale, w * scale, h * scale);
    ui.fill(face, BASE);
    label(ui, r(24., 8., 365., 42.), fx.effect.title(), 22. * scale, TEXT, Align::Left);
    label(ui, r(410., 8., 385., 42.), "FOUR-BAND EQ   ·   GAIN POSITION", 12. * scale, DIM, Align::Right);
    ui.fill(r(24., 54., 772., 1.), LINE);
    for (i, (band, description)) in
        [("LF", "147 Hz"), ("LMF", "691 Hz"), ("HMF", "2.90 kHz"), ("HF", "6.98 kHz")].into_iter().enumerate()
    {
        let x = 20. + i as f32 * 156.;
        let value = positions[i] as f64 / 32768.;
        let preview = active == Some(i);
        ui.fill(r(x, 70., 148., 193.), CARD);
        label(ui, r(x, 76., 148., 25.), band, 17. * scale, TEXT, Align::Center);
        let ring = r(x + 15., 102., 118., 118.);
        let fingerprint = u64::from(positions[i]) * 4 + u64::from(fx.reason.is_none() && !fx.bypassed) * 2 + u64::from(positions[4]);
        // A fixed bank of four shared encoder images across all channels and editions.
        if let Some(key) = ui.assets.images.put_raster(&format!("panel/88rs/{i}"), fingerprint, || {
            Some(knob::face(118, Some(value), positions[4] == 1, fx.reason.is_none() && !fx.bypassed, false))
        }) {
            ui.image(&key, ring, None, None, 1.);
        }
        let text = if positions[i] == 16384 { "0%".to_string() } else { format!("{:+.1}%", (value - 0.5) * 200.) };
        label(ui, ring, &text, 15. * scale, if preview { AMBER } else { TEXT }, Align::Center);
        label(ui, r(x, 226., 148., 23.), description, 11. * scale, DIM, Align::Center);
        ui.hit(
            ring,
            ControlId { strip: target.clone(), control: Control::PluginParam(i as u16) },
            HitKind::Knob { value, span: 300., reset: Some(0.5) },
        );
    }
    label(ui, r(657., 81., 137., 38.), "EQ", 18. * scale, TEXT, Align::Center);
    for (step, name) in [(0, "OUT"), (1, "IN")] {
        let id = ControlId { strip: target.clone(), control: Control::PluginStep(4, step) };
        switch(
            ui,
            r(665., 128. + step as f32 * 48., 121., 40.),
            name,
            Some(positions[4] == step as u32),
            if step == 1 { GREEN } else { DIM },
            Button { id: Some(id), available: !fx.bypassed && fx.reason.is_none() },
        );
    }
}

pub(super) const STRIP_SIZE: (u32, u32) = (934, 424);

// Keep the host order independent of the two editions' artwork ordinals.
// Each column has a real text hit target even on a small or artwork-free display.
const GROUPS: [(&str, &[usize]); 3] = [
    ("DYNAMICS", &[5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19]),
    ("EQUALIZER", &[4, 0, 28, 29, 30, 1, 31, 32, 2, 33, 34, 3, 35, 36, 37]),
    ("FILTERS & ROUTING", &[20, 21, 22, 23, 24, 25, 26, 27, 38]),
];

pub(super) fn strip(
    ui: &mut Ui,
    face: Rect,
    target: &Arc<str>,
    fx: InputEditor,
    packet: u32,
    positions: InputPositions,
    active: Option<usize>,
    artwork: Option<&plugin_ui::neve::NeveStripPanel>,
    art_only: bool,
) -> Option<Rect> {
    let mut power = None;
    ui.fill(face, BASE);
    let scale = face.h / STRIP_SIZE.1 as f32;
    let catalog = fx.effect.catalog();
    let control = |i: usize| {
        let max = fx.effect.maximum(i);
        let value = positions[i] as f64 / max as f64;
        let (control, kind) = if max == 1 {
            (Control::PluginStep(i as u16, 1 - positions[i] as u16), HitKind::Tap)
        } else {
            let reset = Some(fx.effect.default_position(i) as f64 / max as f64);
            (Control::PluginParam(i as u16), HitKind::Knob { value, span: 300., reset })
        };
        (ControlId { strip: target.clone(), control }, kind)
    };

    let mut left = face.x;
    // Reserve room for the three named columns before sizing the artwork.
    let text_width = 82. * GROUPS.len() as f32;
    let art_width = if art_only { face.w } else { (277. * scale).min(face.w * 0.3).min(face.w - text_width) };
    if let Some(panel) = artwork.filter(|_| art_width > 0.) {
        let art = Rect { w: art_width, ..face };
        let values = positions
            .iter()
            .enumerate()
            .map(|(i, &v)| (catalog["ordinals"][i].as_u64().unwrap() as u16, v as f64 / fx.effect.maximum(i) as f64))
            .collect::<Vec<_>>();
        if let Some(regions) = panel.build_meter(ui, art, &values, !fx.bypassed, packet) {
            power = panel.power_rect(art);
            for (rect, i) in regions {
                let (id, kind) = control(i);
                ui.hit(rect, id, kind);
            }
            if art_only { return power; }
            left = art.max_x();
        }
    }

    let col = (face.max_x() - left) / 3.;
    let padding = scale.min(col / 200.);
    let font = (20. * scale).min(13.);
    let readout = (font * 4.5).min(col * 0.35);
    for (column, (title, indices)) in GROUPS.iter().enumerate() {
        let x = left + col * column as f32 + 5. * padding;
        let w = col - 10. * padding;
        let row = |j| Rect::new(x, face.y + (4. + 26. * j as f32) * scale, w, 24. * scale);
        fit_label(ui, row(0).inset(7. * padding, 0., 0., 0.), title, font.min(12.), GREEN, Align::Left);
        for (j, &i) in indices.iter().enumerate() {
            let Some(&v) = positions.get(i) else { continue };
            let cell = row(j + 1);
            let name = catalog["labels"][i].as_str().unwrap();
            let switch = fx.effect.maximum(i) == 1;
            let highlight = switch && v == 1;
            let color = if active == Some(i) {
                AMBER
            } else if highlight {
                GREEN
            } else {
                TEXT
            };
            ui.fill(cell, if highlight { LINE } else { CARD });
            fit_label(ui, cell.inset(7. * padding, 0., readout, 0.), name, font, TEXT, Align::Left);
            let text = if switch {
                catalog["steps"][i][v as usize].as_str().unwrap().to_string()
            } else {
                let value = v as f32 / 32768.;
                let track = Rect::new(cell.x, cell.max_y() - 2. * scale, cell.w * value, 2. * scale);
                ui.fill(track, if active == Some(i) { AMBER } else { GREEN.with_alpha(0.65) });
                format!("{:.1}%", value * 100.)
            };
            fit_label(ui, cell.inset(w - readout, 0., 7. * padding, 0.), &text, font, color, Align::Right);
            let (id, kind) = control(i);
            ui.hit(cell, id, kind);
        }
        if column == 2 && fx.neve_meter {
            if packet == 0 {
                fit_label(ui, row(12), "Meters unavailable", font, DIM, Align::Center);
                continue;
            }
            let legacy = fx.effect == InputEffect::Neve88Legacy;
            let [comp, gate, output, lamp] = plugin_ui::neve::meter_frames(packet, legacy);
            for (j, (name, value)) in [("Comp", comp), ("Gate", gate), ("Output", output)].into_iter().enumerate() {
                if legacy && j == 2 { break; }
                let rect = row(11 + j);
                let label = Rect { w: rect.w.min(172.) * 0.4, ..rect };
                fit_label(ui, label, name, font, TEXT, Align::Left);
                let rail = rect.inset(label.w, rect.h * 0.3, 0., rect.h * 0.3);
                ui.fill(rail, LINE);
                ui.fill(Rect { w: rail.w * value as f32 / 27., ..rail }, if j == 2 { GREEN } else { AMBER });
            }
            if lamp == 1 { ui.fill(row(10).inset(0., 8. * scale, 0., 8. * scale), RED); }
        } else if column == 2 {
            for (j, hint) in ["Values show knob positions.", "Drag up or down to adjust.", "Double-click to reset."]
                .iter()
                .enumerate()
            {
                fit_label(ui, row(12 + j), hint, font, DIM, Align::Center);
            }
        }
    }
    power
}
