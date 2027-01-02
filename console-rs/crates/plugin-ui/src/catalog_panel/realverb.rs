//! RealVerb-Pro has separate mono and stereo plates. Only the two positioning
//! sliders, diffusion handle and two resonance readouts belong to the host bank.
use super::*;

pub(super) const REALVERB: &str = "UAD RealVerb-Pro";
const MIX: Rect = Rect::new(340., 238., 128., 11.);
const DISTANCE: Rect = Rect::new(316., 274., 180., 11.);
const STRIP: Rect = Rect::new(246., 430., 16., 68.);
const HANDLE: Rect = Rect::new(250., 433., 9., 61.);
const LF: Rect = Rect::new(25., 322., 44., 12.);
const HF: Rect = Rect::new(217., 322., 44., 12.);

pub(super) fn prepare(spec: &mut PluginSpec, stereo: bool) -> Option<()> {
    if spec.schema != 2
        || spec.effect_name != REALVERB
        || spec.background.as_deref() != Some("realverb_pro_1501")
        || (spec.size.w, spec.size.h) != (525., 523.)
        || spec.mono_size.is_some()
    {
        return None;
    }
    *spec.states.as_mut()?.get_mut("channels")? = if stereo { 2. } else { 1. };
    if stereo {
        let panel = spec.elements.iter().find(|e| e.id == "I-panel")?;
        if panel.kind != Image
            || panel.rect() != bounds(REALVERB)
            || panel.sprite.as_deref() != Some("I_realverb_pro_panel")
        {
            return None;
        }
        spec.background = panel.sprite.clone();
    }
    // Both plates already contain the unbound controls. Leave these dimmed
    // and don't request meters or preset labels without a source.
    spec.elements.retain(|e| {
        matches!(
            e.id.as_str(),
            "I-knob-27"
                | "I-knob-28"
                | "I-drag-27"
                | "I-drag-28"
                | "I-drag-21"
                | "I-drag-11"
                | "I-drag-13"
                | "P-diffusion-strip"
                | "P-diffusion-box"
        )
    });
    spec.meter_sources = None;
    spec.parameters.retain(|p| matches!(p.index, 11 | 13 | 21 | 27 | 28));
    let mut images = spec.elements.iter().filter(|e| e.kind == Image);
    let strip = images.next()?;
    let handle = images.next()?;
    if spec.elements.len() != 9
        || strip.rect() != STRIP
        || handle.rect() != HANDLE
        || strip.sprite.as_deref() != Some("P_realverb_pro_diffusion_strip")
        || handle.sprite.as_deref() != Some("P_realverb_pro_diffusion_box")
        || spec.elements.iter().any(|e| {
            e.visibility.is_some()
                || e.visible_when.is_some()
                || e.frame_source.is_some()
                || e.reverse == Some(true)
                || e.opacity.unwrap_or(1.) != 1.
                || (e.move_by.is_some() && e.id != "P-diffusion-box")
        })
    {
        return None;
    }
    let movement = handle.move_by.as_ref()?;
    let y = movement.y.as_ref()?;
    let law = y.law.as_ref()?;
    (movement.x.is_none()
        && y.param == Some(21)
        && law.kind == "linear"
        && law.min == Some(0.)
        && law.max == Some(-54.))
    .then_some(())
}

pub(super) fn bindings(spec: &PluginSpec) -> Option<Vec<Control>> {
    let bank = host_bank(REALVERB)?;
    if bank.ordinals != [27, 28, 21, 11, 13] || bank.maxima != [32768; 5] {
        return None;
    }
    let mut controls = Vec::new();
    for (i, (rect, frames, sprite)) in [
        (MIX, 119, Some("I_realverb_pro_knob27")),
        (DISTANCE, 171, Some("I_realverb_pro_knob28")),
        (Rect::new(250., 433., 9., 60.), 1, None),
        (LF, 1, None),
        (HF, 1, None),
    ]
    .into_iter()
    .enumerate()
    {
        let ordinal = bank.ordinals[i];
        let kind = if sprite.is_some() { Knob } else { Zone };
        let e = spec.elements.iter().find(|e| e.kind == kind && e.param == Some(ordinal))?;
        if spec.parameter(ordinal)?.name != *bank.labels.get(i)?
            || spec.step_labels(ordinal).is_some()
            || !bank.steps.get(i)?.is_empty()
            || e.kind != kind
            || e.rect() != rect
            || e.frame_count() != frames
            || e.sprite.as_deref() != sprite
            || (kind == Zone && e.gesture.as_deref() != Some("drag"))
            || (kind == Knob && e.drag.as_deref() != Some("horizontal"))
        {
            return None;
        }
        controls.push(Control { rect, ordinal, kind });
    }
    Some(controls)
}

// The value boxes are independent vertical drag targets for the same
// parameters as the two horizontal tracks.
pub(super) fn readouts(spec: &PluginSpec, buttons: &mut Vec<(Rect, usize, Option<f32>)>) -> Option<()> {
    for (index, (ordinal, y)) in [(27, 222.), (28, 258.)].into_iter().enumerate() {
        let target = spec.elements.iter().find(|e| e.kind == Zone && e.param == Some(ordinal))?;
        if target.rect() != Rect::new(457., y, 38., 12.) || target.gesture.as_deref() != Some("drag") {
            return None;
        }
        buttons.push((target.rect(), index, None));
    }
    Some(())
}

// The marker travels through 54 points. Its transparent padding can put
// the sprite's centre outside the drag zone even while the handle is in it.
pub(super) fn dynamic(dst: Rect) -> bool {
    dst == MIX
        || dst == DISTANCE
        || dst == STRIP
        || (dst.x == HANDLE.x && dst.w == HANDLE.w && dst.h == HANDLE.h && (379. ..=433.).contains(&dst.y))
}

pub(super) fn paint(out: &mut Pixmap, _spec: &PluginSpec, params: &MockParams, powered: bool) {
    use std::fmt::Write;
    // The host supplies normalized values only. Avoid inventing a dB law.
    let color = if powered { "#ffffff" } else { "#b0b0b0" };
    let mut svg = format!(
        r#"<svg xmlns="http://www.w3.org/2000/svg" width="525" height="523" font-family="sans-serif" font-weight="bold" font-size="9" text-anchor="middle" fill="{color}">"#
    );
    for (ordinal, x, y) in [(27, 476, 231), (28, 476, 267), (11, 47, 331), (13, 239, 331)] {
        if let Some(value) = params.value(ordinal) {
            let percent = value * 100.;
            let _ = write!(svg, r#"<text x="{x}" y="{y}">{percent:.0}%</text>"#);
        }
    }
    svg.push_str("</svg>");
    if let Ok(tree) = resvg::usvg::Tree::from_str(&svg, &crate::artwork::fonts()) {
        resvg::render(&tree, Transform::from_scale(2., 2.), &mut out.as_mut());
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn diffusion_follows_the_entire_strip_without_targeting_the_graph() {
        for y in [379., 406., 433.] {
            assert!(dynamic(Rect::new(250., y, 9., 61.)));
        }
        assert!(dynamic(STRIP));
        assert!(!dynamic(Rect::new(250., 378., 9., 61.)));
        assert!(!dynamic(Rect::new(246., 430., 236., 68.)));
        assert!(!dynamic(LF));
        assert!(!dynamic(HF));
    }

    #[test]
    #[ignore = "requires the local RealVerb-Pro spec and regenerated artwork"]
    fn installed_realverb_moves_a_single_diffusion_marker_in_both_layouts() {
        let lib = PluginSpecLibrary::locate().unwrap();
        for key in ["realverb", "realverbst"] {
            let face = CatalogPanel::load(&lib, key).expect(key);
            assert_eq!(face.control_count(), 5);
            for (i, y, travel) in [(0, 238., 118.), (1, 274., 170.)] {
                assert_eq!(face.horizontal_span(405., y + 5.), Some(travel));
                assert_eq!(face.hit_values(405., y + 5., &[0.; 5]), Some((i, -1.)));
                assert_eq!(face.horizontal_span(476., y - 10.), None);
                assert_eq!(face.hit_values(476., y - 10., &[0.; 5]), Some((i, -1.)));
            }
            for (value, top) in [(0., 487), (1., 433), (0.5, 460), (0., 487)] {
                let pixels = face.render(&[0., 0., value, 0., 0.], -1);
                for y in [433, 460, 487] {
                    let i = (2 * y * pixels.width as usize + 509) * 4;
                    let rgb = &pixels.rgba[i..i + 3];
                    assert_eq!(rgb[1] > 170 && rgb[0] < 130 && rgb[2] < 155, y == top, "{key} {value} {y}");
                }
            }
        }
    }
}
