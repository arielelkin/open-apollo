//! Oxford's DLLs store separate plates, switches, meters and knob layers.
//! The labels are normally drawn by the plug-in. Keep host-only annotations
//! local to these two faces and preserve the published control order.
use super::*;
use std::fmt::Write;

pub(super) const INFLATOR: &str = "UAD Oxford Inflator";
pub(super) const ENVOLUTION: &str = "UAD Oxford Envolution";

// Only the large control and readout masks belong to the host banks.
// Other grey fragments are for unbound controls or individual scale marks.
const ENV_MASKS: &[&str] = &[
    "R-grey0", "R-grey1", "R-grey2", "R-grey4", "R-grey5", "R-grey13", "R-grey14", "R-grey15", "R-grey16", "R-grey18",
    "R-grey32", "R-grey33", "R-grey34", "R-grey35", "R-grey45", "R-grey46", "R-grey47", "R-grey52", "R-bypass",
];
const INF_MASKS: &[&str] = &["R-effect-out", "R-effect-out-0", "R-bypass"];

// Horizontal centre and SVG baseline in original plate coordinates.
const INF_LABELS: &[(f32, f32, f32, &str, &str)] = &[
    (223., 18., 15., "#ffffff", "Oxford Inflator"),
    (54., 43., 10., "#ffffff", "INFLATOR"),
    (70., 68., 10., "#ffffff", "INPUT"),
    (223., 43., 10., "#ffffff", "EFFECT"),
    (376., 68., 10., "#ffffff", "OUTPUT"),
    (223., 270., 8., "#13243f", "CLIP 0dB"),
    (223., 301., 8., "#13243f", "BAND"),
    (223., 310., 8., "#13243f", "SPLIT"),
    (223., 341., 8., "#13243f", "IN"),
    (176., 68., 8., "#13243f", "Effect"),
    (271., 68., 8., "#13243f", "Curve"),
];

/// Keep the full window's meters, readouts and overlays. Only the imported
/// Inflator with bare toggle zones needs the catalog's switch art and legends.
pub(crate) fn window_spec(spec: Arc<PluginSpec>) -> Arc<PluginSpec> {
    if spec.effect_name != INFLATOR
        || !spec.elements.iter().any(|e| e.kind == Zone && matches!(e.id.as_str(), "effect-in" | "power"))
    {
        return spec;
    }
    // A compatible full spec may use a different mask or bank. Keep its
    // normal availability checks even if this adapter cannot add switches.
    adapt_inflator(spec.clone()).unwrap_or(spec)
}

fn adapt_inflator(mut spec: Arc<PluginSpec>) -> Option<Arc<PluginSpec>> {
    let mut catalog = (*spec).clone();
    prepare(&mut catalog)?;
    bindings(&catalog, INFLATOR)?;
    let elements = &mut Arc::make_mut(&mut spec).elements;
    for id in ["effect-in", "power"] {
        let switch = catalog.elements.iter().find(|e| e.id == id)?;
        *elements.iter_mut().find(|e| e.id == id)? = switch.clone();
    }
    // Put IN above the unlit effect face, but below the global bypass tint.
    let bypass = elements.iter().position(|e| e.id == "R-bypass")?;
    for (i, &(x, y, size, color, label)) in INF_LABELS.iter().enumerate() {
        let center = y - size * 0.35;
        if elements.iter().any(|e| e.kind == ElementKind::Text && e.rect().contains(x, center)) {
            continue;
        }
        let width = size * label.len() as f32;
        let text = serde_json::from_value(serde_json::json!({
            "id": format!("inflator-label-{i}"), "kind": "text",
            "x": x - width / 2., "y": center - size / 2., "w": width, "h": size,
            "text": {"string": label, "size": size, "color": color, "weight": "bold"}
        }))
        .ok()?;
        elements.insert(bypass, text);
    }
    Some(spec)
}

pub(super) fn prepare(spec: &mut PluginSpec) -> Option<()> {
    let effect = spec.effect_name.as_str();
    let (background, power, prefix) = match effect {
        INFLATOR => ("R_Oxford-Inflator_bg", 7, "R_Oxford-Inflator"),
        ENVOLUTION => ("R_Oxford-Envolution_bg", 30, "R_Oxford-Envolution"),
        _ => return None,
    };
    let b = bounds(effect);
    if spec.schema != 2
        || spec.background.as_deref() != Some(background)
        || (spec.size.w, spec.size.h) != (b.w, b.h)
        || spec.parameter(power)?.name != "Power Bypass"
    {
        return None;
    }
    let bank = host_bank(effect)?;
    let mut retained = Vec::new();
    for &p in bank.ordinals.iter().chain([&power]) {
        let zone = match (effect, p) {
            (_, k) if k == power => Some(("power", "power")),
            (INFLATOR, 4) => Some(("effect-in", "in")),
            (ENVOLUTION, 12) => Some(("trn-byp", "trn-byp")),
            (ENVOLUTION, 24) => Some(("sus-byp", "sus-byp")),
            (ENVOLUTION, 25) => Some(("diff", "diff")),
            _ => None,
        };
        let mut matches = spec.elements.iter().filter(|e| {
            if let Some((id, _)) = zone { e.id == id } else { e.param == Some(p) && matches!(e.kind, Knob | Switch) }
        });
        let mut e = matches.next()?.clone();
        if matches.next().is_some() {
            return None;
        }
        if let Some((_, suffix)) = zone {
            let sprite = format!("{prefix}_{suffix}");
            match e.kind {
                Zone => {
                    let action = e.action.take()?;
                    if action.kind != ActionKind::Toggle || action.param != Some(p) {
                        return None;
                    }
                    e.param = Some(p);
                    e.kind = Switch;
                    e.sprite = Some(sprite);
                    e.frames = Some(2);
                }
                Switch if effect == INFLATOR && e.param == Some(p)
                    && e.sprite.as_ref() == Some(&sprite) && e.frame_count() == 2 && e.action.is_none() => {}
                _ => return None,
            }
            if effect == ENVOLUTION && p != power {
                // Three-state lamp strips also have a disabled frame. Only
                // the two active states are host parameters.
                let lamp = spec.elements.iter().find(|l| l.sprite == e.sprite && l.kind == Filmstrip)?;
                if lamp.frame_count() != 3 {
                    return None;
                }
                e.x = lamp.x;
                e.y = lamp.y;
                e.w = lamp.w;
                e.h = lamp.h;
                e.frames = Some(3);
                e.frame_source = lamp.frame_source.clone();
            }
        }
        // The two native Tilt pages overlap. Present both host banks in
        // the display aperture, without exposing unsupported page actions.
        if effect == ENVOLUTION && matches!(p, 7 | 8 | 19 | 20) {
            e.visibility = None;
            let col = if p < 19 { 0. } else { 190. };
            if matches!(p, 8 | 20) {
                e.x = 110. + col;
                e.y = 236.;
                e.w = Some(21.);
                e.h = Some(21.);
                e.frames = Some(33);
                let section = if p == 8 { "trn" } else { "sus" };
                e.sprite = Some(format!("{prefix}_{section}_tilt"));
            } else {
                e.x = 190. + col;
                e.y = 240.;
            }
        }
        retained.push(e);
    }
    // Preserve painter order and the original visibility tables. The power
    // bit is set by NativeSwitch. Sonnox bypass (29) stays at its IN default.
    let masks = if effect == INFLATOR { INF_MASKS } else { ENV_MASKS };
    for &id in masks {
        let mask = spec.elements.iter().find(|e| e.id == id)?;
        if mask.kind != Image || mask.visibility.is_none() || mask.param.is_some() {
            return None;
        }
        retained.push(mask.clone());
    }
    spec.elements = retained;
    Some(())
}

pub(super) fn bindings(spec: &PluginSpec, effect: &str) -> Option<Vec<Control>> {
    let bank = host_bank(effect)?;
    let b = bounds(effect);
    if spec.effect_name != effect || spec.elements.iter().filter(|e| e.kind != Image).count() != bank.ordinals.len() + 1
    {
        return None;
    }
    bank.ordinals
        .iter()
        .enumerate()
        .map(|(i, &ordinal)| {
            let e = spec.elements.get(i)?;
            let rect = e.rect();
            let steps = bank.steps.get(i)?;
            let kind = if steps.is_empty() { Knob } else { Switch };
            let frames = match (effect, ordinal) {
                (ENVOLUTION, 12 | 24 | 25) => 3,
                _ if kind == Switch => 2,
                _ => 33,
            };
            if spec.parameter(ordinal)?.name != *bank.labels.get(i)?
                || spec.step_labels(ordinal).unwrap_or_default() != steps.as_slice()
                || e.param != Some(ordinal)
                || e.kind != kind
                || e.frame_count() != frames
                || !(rect.x >= 0.
                    && rect.y >= 0.
                    && rect.w > 0.
                    && rect.h > 0.
                    && rect.max_x() <= b.w
                    && rect.max_y() <= b.h)
            {
                return None;
            }
            Some(Control { ordinal, rect, kind })
        })
        .collect()
}

// PluginPanel emits only visible images. The imported mask supplies both
// the exact tint and alpha, including the two different global bypasses.
fn overlays(out: &mut Pixmap, spec: &PluginSpec, ui: &Ui<'_>, before_text: bool) {
    for draw in &ui.list.items {
        let Draw::Image { key, dst, frame: None, .. } = draw else { continue };
        if let Some(mask) = spec.elements.iter().find(|e| e.kind == Image && e.rect() == *dst)
            && mask.id.starts_with("R-effect-out") == before_text
            && let Some(image) = ui.assets.images.get(key)
        {
            blit(out, &image, *dst, None, Transform::from_scale(2., 2.));
        }
    }
}

pub(super) fn paint(out: &mut Pixmap, spec: &PluginSpec, params: &MockParams, ui: &Ui<'_>) {
    let value = |p| params.value(p).unwrap_or_default();
    let mut svg = format!(
        r##"<svg xmlns="http://www.w3.org/2000/svg" width="{}" height="{}" text-anchor="middle" font-family="sans-serif" font-weight="bold" fill="#ffffff" font-size="10">"##,
        spec.size.w, spec.size.h
    );
    if spec.effect_name == INFLATOR {
        for &(x, y, size, color, label) in INF_LABELS {
            let _ = write!(svg, r#"<text x="{x}" y="{y}" font-size="{size}" fill="{color}">{label}</text>"#);
        }
        for (x, p) in [(40, 0), (176, 1), (271, 2), (343, 3)] {
            let _ =
                write!(svg, r##"<text x="{x}" y="86" font-size="10" fill="#CFD07F">{:.1}%</text>"##, value(p) * 100.);
        }
        // The second effect-out image restores the unlit switch face.
        // Paint its IN legend on top, then apply global bypass last.
        overlays(out, spec, ui, true);
    } else {
        svg.push_str(r##"<text x="301" y="32" font-size="19">Oxford Envolution</text>
            <text x="64" y="72">TRANSIENTS</text><text x="64" y="327">SUSTAIN</text>
            <text x="530" y="70">OUTPUT</text><text x="500" y="314">MIX</text><text x="565" y="314">WARMTH</text>
            <g fill="#152640"><text x="104" y="179">B</text><text x="104" y="433">B</text><text x="501" y="427">DIFF</text></g>
            <path d="M255 209V293" stroke="#54637d"/>"##);
        for (x, y, label, p) in [
            (64, 179, "Level", 0),
            (164, 164, "Attack", 1),
            (247, 164, "Hold", 2),
            (333, 164, "Release", 3),
            (416, 164, "Sensitivity", 4),
            (64, 433, "Level", 13),
            (185, 420, "Hold", 15),
            (290, 420, "Attack", 14),
            (392, 420, "Release", 16),
            (500, 296, "Gain", 26),
            (495, 386, "", 28),
            (565, 386, "", 27),
        ] {
            if !label.is_empty() && p != 0 && p != 13 && p != 26 {
                let _ = write!(svg, r##"<text x="{x}" y="{}">{label}</text>"##, y - 80);
            }
            let _ =
                write!(svg, r##"<text x="{x}" y="{y}" font-size="10" fill="#CFD07F">{:.1}%</text>"##, value(p) * 100.);
        }
        for (x, label, p) in [(161, "TRANSIENTS", 8), (351, "SUSTAIN", 20)] {
            let slope = if value(p - 1) < 0.5 { 6 } else { 12 };
            let _ = write!(
                svg,
                r##"<text x="{x}" y="220">{label}</text><text x="{}" y="278">Tilt {:.0}%</text><text x="{}" y="278">{slope} dB/oct</text>"##,
                x - 41,
                value(p) * 100.,
                x + 37
            );
        }
    }
    svg.push_str("</svg>");
    if let Ok(tree) = resvg::usvg::Tree::from_str(&svg, &crate::artwork::fonts()) {
        resvg::render(&tree, Transform::from_scale(2., 2.), &mut out.as_mut());
    }
    overlays(out, spec, ui, false);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn oxford_exact_keys_and_host_banks() {
        for (key, name, count) in [("inflator", INFLATOR, 7), ("envolution", ENVOLUTION, 19)] {
            assert_eq!(title(key), Some(name));
            assert_eq!(title(&format!("{key}st")), Some(name));
            assert_eq!(title(&format!("{key}stst")), None);
            assert_eq!(host_bank(name).unwrap().ordinals.len(), count);
        }
    }

    #[test]
    #[ignore = "requires local Oxford specs and imported DLL artwork"]
    fn oxford_inflator_window_preserves_readouts_and_meters() {
        use crate::window::{Content, PluginWindow};
        let lib = PluginSpecLibrary::locate().unwrap();
        let original = lib.spec_for_effect(INFLATOR).unwrap();
        let window = PluginWindow::open("slot", INFLATOR, "", Some(&lib), None, false);
        let Content::Spec(panel) = window.content else { panic!("expected Inflator panel") };
        assert!(panel.missing_sprites().is_empty());
        let elements = &panel.spec.elements;
        for e in &original.elements {
            if matches!(e.id.as_str(), "effect-in" | "power") {
                let switch = elements.iter().find(|s| s.id == e.id).unwrap();
                assert_eq!(
                    (switch.kind, switch.rect(), switch.param),
                    (Switch, e.rect(), e.action.as_ref().unwrap().param)
                );
            } else {
                assert!(elements.contains(e), "{}", e.id);
            }
        }
        for &(_, _, _, _, label) in INF_LABELS {
            assert!(elements.iter().any(|e| e.text.as_ref().and_then(|t| t.string.as_deref()) == Some(label)));
        }
    }

    #[test]
    #[ignore = "requires local Oxford specs"]
    fn oxford_inflator_accepts_mixed_switches_and_preserves_unadapted_specs() {
        let lib = PluginSpecLibrary::locate().unwrap();
        let original = lib.spec_for_effect(INFLATOR).unwrap();
        let restored = window_spec(original.clone());
        for id in ["power", "effect-in"] {
            let switch = restored.elements.iter().find(|e| e.id == id).unwrap();
            assert_eq!(switch.kind, Switch);
            let mut mixed = (*original).clone();
            *mixed.elements.iter_mut().find(|e| e.id == id).unwrap() = switch.clone();
            assert_eq!(window_spec(Arc::new(mixed.clone())).elements, restored.elements);
            prepare(&mut mixed).unwrap();
            bindings(&mixed, INFLATOR).unwrap();
        }
        let mut other = (*original).clone();
        other.elements.retain(|e| e.id != "R-effect-out-0");
        let other = Arc::new(other);
        assert!(Arc::ptr_eq(&other, &window_spec(other.clone())));
    }

    #[test]
    #[ignore = "requires local Oxford specs and imported DLL artwork"]
    fn oxford_masks_follow_the_host_bank_and_preserve_panel_edges() {
        let lib = PluginSpecLibrary::locate().unwrap();
        let panel = CatalogPanel::load(&lib, "envolution").unwrap();
        let mut values = vec![0.; panel.control_count()];
        let index = |p| panel.controls.iter().position(|c| c.ordinal == p).unwrap();
        assert!(!panel.controls.iter().any(|c| c.ordinal == 29));
        assert!(panel.hit(552., 422., false).is_none());
        values[index(28)] = 1.;
        let normal = panel.render(&values, -1);
        let pixel = |im: &ImageData, x: usize, y: usize| {
            let i = (2 * y * im.width as usize + 2 * x) * 4;
            [im.rgba[i], im.rgba[i + 1], im.rgba[i + 2]]
        };
        for (p, transient, sustain) in [(12, true, false), (24, false, true), (28, true, true)] {
            let mut bypass = values.clone();
            bypass[index(p)] = if p == 28 { 0. } else { 1. };
            let shaded = panel.render(&bypass, -1);
            for (x, y, changed) in
                [(64, 125, transient), (64, 175, transient), (64, 379, sustain), (64, 429, sustain), (500, 150, false)]
            {
                assert_eq!(pixel(&normal, x, y) != pixel(&shaded, x, y), changed, "ordinal {p} at {x},{y}");
            }
        }
        let off = panel.render_power(&values, -1, false);
        assert_eq!(pixel(&normal, 1, 200), pixel(&off, 1, 200));
        assert_ne!(pixel(&normal, 3, 200), pixel(&off, 3, 200));

        let panel = CatalogPanel::load(&lib, "inflator").unwrap();
        let mut values = vec![0.; panel.control_count()];
        let out = panel.render(&values, -1);
        values[4] = 1.;
        let active = panel.render(&values, -1);
        let off = panel.render_power(&values, -1, false);
        assert_eq!(pixel(&active, 4, 200), pixel(&off, 4, 200));
        assert_ne!(pixel(&active, 5, 200), pixel(&off, 5, 200));
        assert_eq!(pixel(&active, 140, 200), pixel(&out, 140, 200));
        assert_ne!(pixel(&active, 141, 200), pixel(&out, 141, 200));
        // The restored face above the legend should be light and neutral.
        let [r, g, b] = pixel(&out, 223, 333);
        assert!(r > 90 && g > 90 && b > 90);
    }

    #[test]
    #[ignore = "requires local Oxford specs and imported DLL artwork"]
    fn oxford_installed_controls_and_power() {
        let lib = PluginSpecLibrary::locate().unwrap();
        for key in ["inflator", "inflatorst", "envolution", "envolutionst"] {
            let name = title(key).unwrap();
            let bank = host_bank(name).unwrap();
            let mut spec = (*lib.spec_for_effect(name).unwrap()).clone();
            prepare(&mut spec).unwrap();
            assert!(bindings(&spec, name).is_some());
            spec.parameters[0].name.clear();
            assert!(bindings(&spec, name).is_none());
            let panel = CatalogPanel::load(&lib, key).expect(key);
            assert_eq!(panel.controls.iter().map(|c| c.ordinal).collect::<Vec<_>>(), bank.ordinals);
            assert!(panel.power.is_some());
            let mut values = vec![0.5; bank.ordinals.len()];
            let base = panel.render_power(&values, -1, true);
            assert_ne!(base.rgba, panel.render_power(&values, -1, false).rgba);
            for (i, c) in panel.controls.iter().enumerate() {
                let (x, y) = c.rect.center();
                assert_eq!(panel.hit_values(x, y, &values).unwrap().0, i as i32);
                if !key.ends_with("st") {
                    values[i] = 0.;
                    let lo = panel.render(&values, -1);
                    values[i] = 1.;
                    let hi = panel.render(&values, -1);
                    values[i] = 0.5;
                    let differs = (2 * c.rect.y as usize..2 * c.rect.max_y() as usize).any(|row| {
                        let start = (row * lo.width as usize + 2 * c.rect.x as usize) * 4;
                        let end = start + 8 * c.rect.w as usize;
                        lo.rgba[start..end] != hi.rgba[start..end]
                    });
                    assert!(differs, "{key} control {i}");
                }
            }
        }
    }
}
