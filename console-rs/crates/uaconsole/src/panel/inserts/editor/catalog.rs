//! Only controls confirmed by the owner are shown. The same normalized
//! gestures handle continuous values and multi-position rotary selectors.
use super::*;

pub(super) fn size(count: usize, area: Rect) -> (u32, u32) {
    let width = (area.w - 24.).clamp(1., 924.);
    let height = face_height(area).clamp(1., 520.);
    let columns = columns(count, width, 138.);
    let rows = count.div_ceil(columns);
    let width = width.min((columns as f32 * 178.).max(530.));
    let height = height.min(52. + rows as f32 * 168.);
    (width as u32, height as u32)
}

fn columns(count: usize, width: f32, cell_width: f32) -> usize {
    let max = (width / cell_width).floor().max(1.) as usize;
    let rows = count.div_ceil(max);
    count.div_ceil(rows)
}

fn all_button_width(fx: InputEditor, width: f32) -> f32 {
    if matches!(fx.effect, InputEffect::Catalog("1176se" | "1176sest")) { (width / 6.).min(72.) } else { 0. }
}

fn readout(fx: InputEditor, width: f32) -> (usize, f32) {
    let width = width - 6.;
    let count = fx.positions.len();
    let cols = columns(count, width - all_button_width(fx, width), 64.);
    let height = (44. * count.div_ceil(cols) as f32).max(64.);
    (cols, height)
}

pub(super) fn artwork_size(panel: &CatalogPanel, fx: InputEditor, area: Rect) -> Option<(f32, f32)> {
    let (native_w, native_h) = panel.size();
    let w = (area.w - 24.).clamp(0., native_w as f32);
    let (_, readout) = readout(fx, w);
    // Keep the labels full width when the window height limits the artwork.
    let h = (native_h as f32 * w / native_w as f32).min(face_height(area) - readout);
    (h >= 48.).then_some((w, h + readout))
}

pub(super) fn draw(
    ui: &mut Ui,
    face: Rect,
    target: &Arc<str>,
    fx: InputEditor,
    positions: InputPositions,
    active: Option<usize>,
    artwork: Option<&CatalogPanel>,
    art_only: bool,
) -> Option<Rect> {
    let mut power = None;
    ui.fill(face, BASE);
    let control = |i: usize, step: Option<f32>| {
        let maximum = fx.effect.maximum(i);
        let value = positions[i] as f64 / maximum as f64;
        let (control, kind) = if let Some(step) = step {
            (Control::PluginStep(i as u16, fx.effect.quantize(i, step.into()) as u16), HitKind::Tap)
        } else if maximum == 1 {
            (Control::PluginStep(i as u16, 1 - positions[i] as u16), HitKind::Tap)
        } else {
            let reset = Some(fx.effect.default_position(i) as f64 / maximum as f64);
            (Control::PluginParam(i as u16), HitKind::Knob { value, span: 300., reset })
        };
        (ControlId { strip: target.clone(), control }, kind)
    };
    let (grid, cols) = if let Some(panel) = artwork {
        let (cols, readout) = readout(fx, face.w);
        let art = if art_only { face } else { face.inset(0., 0., 0., readout) };
        let values = positions.iter().enumerate()
            .map(|(i, &v)| v as f32 / fx.effect.maximum(i) as f32)
            .collect::<Vec<_>>();
        let regions = panel.build_with_steps_power(ui, art, &values, active.map_or(-1, |i| i as i32), !fx.bypassed);
        power = panel.power_rect(art, !fx.bypassed);
        let (w, h) = panel.size();
        let scale = (art.w / w as f32).min(art.h / h as f32);
        let plate = art.centered(w as f32 * scale, h as f32 * scale);
        for (rect, i, step) in regions {
            if i < positions.len() {
                let (id, mut kind) = control(i, step);
                let (x, y) = rect.center();
                if let HitKind::Knob { value, reset, .. } = kind
                    && let Some(span) = panel.horizontal_span((x - plate.x) / scale, (y - plate.y) / scale)
                {
                    kind = HitKind::Horizontal { value, span: span * scale, reset };
                }
                ui.hit(rect, id, kind);
            }
        }
        if art_only { return power; }
        // Keep all confirmed choices available, including combinations
        // without a dedicated button on the face.
        let mut row = face.inset(3., art.h, 3., 0.);
        let width = all_button_width(fx, row.w);
        if width > 0. {
            // The four printed ratio buttons have no separate ALL position.
            let all = row.inset(row.w - width + 3., 2., 3., 2.);
            ui.fill(all, if positions[4] == 4 { AMBER } else { LINE });
            fit_label(ui, all, "ALL", 14., if positions[4] == 4 { BASE } else { TEXT }, Align::Center);
            let (id, kind) = control(4, Some(1.));
            ui.hit(all, id, kind);
            row.w -= width;
        }
        (row, cols)
    } else {
        let heading_height = if face.h < 210. { 24. } else { 40. };
        let heading = Rect { h: heading_height, ..face }.inset(12., 0., 12., 0.);
        fit_label(ui, heading, fx.effect.title(), 18., TEXT, Align::Left);
        (face.inset(6., heading_height, 6., 6.), columns(positions.len(), face.w, 138.))
    };
    let rows = positions.len().div_ceil(cols);
    let w = grid.w / cols as f32;
    let h = grid.h / rows as f32;
    let gap = if h < 20. { 0.5 } else { 2. };
    let spec = fx.effect.catalog();
    for (i, &v) in positions.iter().enumerate() {
        let cell = Rect::new(grid.x + (i % cols) as f32 * w, grid.y + (i / cols) as f32 * h, w, h)
            .inset(3., gap, 3., gap);
        let maximum = fx.effect.maximum(i);
        let value = v as f64 / maximum as f64;
        let toggle = maximum == 1;
        let accent = if active == Some(i) { AMBER } else if toggle && v == 0 { DIM } else { GREEN };
        ui.fill(cell, if toggle && v != 0 { LINE } else { CARD });
        let name = spec["labels"][i].as_str().unwrap();
        let text = spec["steps"][i][v as usize].as_str().map_or_else(|| format!("{:.1}%", value * 100.), str::to_owned);
        let compact = artwork.is_none() && cell.h < 55.;
        let padding = if artwork.is_some() { 4. } else { 7. };
        let inner = cell.inset(padding, 0., padding, 0.);
        let (caption, readout, align) = if compact {
            let split = inner.w * 0.63;
            (Rect { w: split, ..inner }, inner.inset(split, 0., 0., 0.), Align::Left)
        } else {
            let height = (cell.h * 0.38).min(28.);
            (Rect { h: height, ..inner }, Rect { y: inner.max_y() - height, h: height, ..inner }, Align::Center)
        };
        fit_label(ui, caption, name, 14., TEXT, align);
        fit_label(ui, readout, &text, 14., accent, if compact { Align::Right } else { Align::Center });
        if cell.h >= 103. && !toggle {
            let size = (cell.h - 56.).min(cell.w - 8.);
            // A fixed bank shared by all titles. Position, not the title,
            // determines the raster so resizing never grows the cache.
            let fingerprint = value.to_bits();
            if let Some(key) = ui.assets.images.put_raster(&format!("panel/catalog/{i}"), fingerprint, || {
                Some(knob::face(108, Some(value), true, true, false))
            }) {
                ui.image(&key, cell.centered(size, size), None, None, 1.);
            }
        } else if toggle && cell.h >= 55. {
            let track = cell.centered(40., 16.);
            ui.fill(track, BASE);
            ui.fill(track.inset(if v == 1 { 21. } else { 3. }, 3., if v == 1 { 3. } else { 21. }, 3.), accent);
        } else {
            ui.fill(Rect::new(cell.x, cell.max_y() - gap, cell.w * value as f32, gap), accent);
        }
        let (id, kind) = control(i, None);
        ui.hit(cell, id, kind);
    }
    power
}
