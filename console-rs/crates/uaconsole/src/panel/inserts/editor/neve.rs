//! Only the four confirmed band gains and EQ In/Out are exposed here.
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
        panel.build(ui, face, target, values, active.map_or(-1, |i| i as i32));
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
        let fingerprint = u64::from(positions[i]) * 4 + u64::from(fx.enabled()) * 2 + u64::from(positions[4]);
        // A fixed bank of four shared encoder images across all channels and editions.
        if let Some(key) = ui.assets.images.put_raster(&format!("panel/88rs/{i}"), fingerprint, || {
            Some(knob::face(118, Some(value), positions[4] == 1, fx.enabled(), false))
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
            Button { id: Some(id), available: fx.enabled() },
        );
    }
}
