//! The XL filter page shares the host's 22 controls. Its sequencer and
//! per-effect bypass have no corresponding controls in that bank.
use super::*;

pub(super) const MOOG_XL: &str = "UAD Moog Multimode Filter XL";
const LAMP: &str = "I_moog_multimode_filter_xl_lamp";

fn lamp_rect(ordinal: u16, i: usize) -> Rect {
    let (x, y) = if ordinal == 7 { (165 + 27 * i, 339) } else { (634 + 24 * (i % 2), 307 + 32 * (i / 2)) };
    Rect::new(x as f32, y as f32, 20., 25.)
}

pub(super) fn dynamic(dst: Rect) -> bool {
    (0..4).any(|i| dst == lamp_rect(7, i) || dst == lamp_rect(23, i))
}

pub(super) fn prepare(spec: &mut PluginSpec) -> Option<()> {
    if spec.effect_name != MOOG_XL
        || spec.schema != 2
        || spec.background.as_deref() != Some("moog_multimode_filter_xl_8156")
        || (spec.size.w, spec.size.h) != (912., 503.)
        || spec.states.as_ref()?.get("edit") != Some(&0.)
    {
        return None;
    }
    // Keep only the main page and the inactive sequencer footer. The spec
    // also includes redundant slope overlays and reset button backgrounds.
    spec.elements.retain(|e| {
        if e.id.starts_with("g-p23_")
            || matches!(e.id.as_str(), "image-44-internal149" | "image-45-internal148" | "I-edit-zone")
            || e.id.starts_with("P-step-row-")
        {
            return false;
        }
        matches!(e.kind, Knob | Switch | Zone | Image | Filmstrip)
            && e.visibility.as_ref().is_none_or(|v| {
                v.params.is_empty()
                    && v.states.as_ref().is_some_and(|s| s == &["edit"])
                    && v.table.iter().any(|r| r.key == [0.] && r.opacity == Some(1.))
            })
    });
    for e in &mut spec.elements {
        e.visibility = None;
        // Image draws the first frame by clipping. The catalog caches full
        // strips, so give these static layers their actual frame counts.
        if e.kind == Image {
            e.kind = Filmstrip;
            e.frames = Some(match e.sprite.as_deref()? {
                "moog_multimode_filter_xl_8165_4" => 4,
                "moog_multimode_filter_xl_8163_11" | LAMP => 2,
                _ => return None,
            });
        }
    }
    Some(())
}

// A single destination can light several lamps. Validate the spec's full
// table against the named slots before using it as a live layer.
fn check_lamps(spec: &PluginSpec, ordinal: u16, labels: &[String]) -> Option<()> {
    for (i, name) in ["Amt", "Rate", "Cut", "Res"].iter().enumerate() {
        let lamp = spec.elements.iter().find(|e| e.kind == Filmstrip && e.rect() == lamp_rect(ordinal, i))?;
        let src = lamp.frame_source.as_ref()?;
        let rows = src.table.as_ref()?;
        if lamp.sprite.as_deref() != Some(LAMP)
            || lamp.frame_count() != 2
            || src.kind != FrameSourceKind::Table
            || src.params.as_deref() != Some(&[ordinal])
            || rows.len() != labels.len()
            || lamp.reverse == Some(true)
        {
            return None;
        }
        for (j, (row, label)) in rows.iter().zip(labels).enumerate() {
            let on = if ordinal == 7 { label.contains(*name) } else { i == j };
            if row.key.len() != 1
                || (row.key[0] - j as f64 / (labels.len() - 1) as f64).abs() > 0.000001
                || row.frame != Some(i32::from(on))
            {
                return None;
            }
        }
    }
    Some(())
}

pub(super) fn bindings(spec: &PluginSpec) -> Option<Vec<Control>> {
    let bank = host_bank(MOOG_XL)?;
    let mut controls = Vec::new();
    for (i, &ordinal) in bank.ordinals.iter().enumerate() {
        let steps = bank.steps.get(i)?;
        let labels = spec.step_labels(ordinal).unwrap_or_default();
        if spec.parameter(ordinal)?.name != *bank.labels.get(i)?
            || labels.iter().map(|s| s.trim()).ne(steps.iter().map(String::as_str))
            || (!steps.is_empty() && *bank.maxima.get(i)? as usize + 1 != steps.len())
        {
            return None;
        }
        let (kind, rect) = if matches!(ordinal, 7 | 23) {
            check_lamps(spec, ordinal, steps)?;
            let id = if ordinal == 7 { "I-envdest-cycle" } else { "I-slope-cycle" };
            let zone = spec.elements.iter().find(|e| e.id == id && e.kind == Zone)?;
            let action = zone.action.as_ref()?;
            if action.kind != ActionKind::Toggle
                || action.param != Some(ordinal)
                || !spec.elements.iter().any(|e| {
                    e.rect() == zone.rect()
                        && e.kind == Filmstrip
                        && e.sprite.as_deref() == Some("moog_multimode_filter_xl_8165_4")
                })
            {
                return None;
            }
            (Zone, zone.rect())
        } else {
            let kind = if steps.len() == 2 { Switch } else { Knob };
            let mut candidates = spec.elements.iter().filter(|e| e.param == Some(ordinal) && e.kind == kind);
            let e = candidates.next()?;
            let frames = if steps.is_empty() { 101 } else { steps.len() as u32 };
            if candidates.next().is_some()
                || e.frame_count() != frames
                || e.reverse == Some(true)
                || e.frame_source.is_some()
                || e.visible_when.is_some()
                || e.opacity.unwrap_or(1.) != 1.
            {
                return None;
            }
            (kind, e.rect())
        };
        if !(rect.x >= 0.
            && rect.y >= 0.
            && rect.w > 0.
            && rect.h > 0.
            && rect.max_x() <= spec.size.w
            && rect.max_y() <= spec.size.h)
        {
            return None;
        }
        controls.push(Control { ordinal, rect, kind });
    }
    Some(controls)
}

pub(super) fn buttons(spec: &PluginSpec, buttons: &mut Vec<(Rect, usize, Option<f32>)>) -> Option<()> {
    let slot = host_bank(MOOG_XL)?.ordinals.iter().position(|&k| k == 23)?;
    for i in 0..4 {
        let rect = lamp_rect(23, i);
        let zone = spec.elements.iter().find(|e| e.kind == Zone && e.rect() == rect)?;
        let action = zone.action.as_ref()?;
        let step = i as f64 / 3.;
        if action.kind != ActionKind::Set || action.param != Some(23) || (action.value? - step).abs() > 0.000001 {
            return None;
        }
        buttons.push((rect, slot, Some(step as f32)));
    }
    Some(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn xl_mono_and_stereo_have_the_same_bank() {
        let bank = host_bank(MOOG_XL).unwrap();
        assert_eq!(bank.ordinals, [21, 22, 23, 24, 25, 26, 0, 1, 27, 28, 3, 4, 5, 6, 7, 9, 11, 13, 15, 16, 17, 18]);
        for key in ["moogxl", "moogxlst"] {
            assert_eq!(title(key), Some(MOOG_XL));
        }
        assert_eq!(title("moogxlstst"), None);
        assert_eq!(bounds(MOOG_XL), Rect::new(0., 0., 912., 503.));
    }

    #[test]
    #[ignore = "requires imported XL art and spec"]
    fn installed_moog_xl_binds_controls_and_lamps() {
        let lib = PluginSpecLibrary::locate().unwrap();
        let panel = CatalogPanel::load(&lib, "moogxlst").unwrap();
        assert_eq!(panel.control_count(), 22);
        let mut values = vec![0.; 22];
        for (i, control) in panel.controls.iter().enumerate() {
            let (x, y) = control.rect.center();
            assert_eq!(panel.hit_values(x, y, &values).unwrap().0, i as i32);
        }
        for (x, y) in [(82., 310.), (357., 108.), (82., 455.), (157., 455.), (831., 350.)] {
            assert_eq!(panel.hit_values(x, y, &values), None);
            assert_eq!(panel.power_hit(x, y), None);
        }
        assert_eq!(panel.power_hit(82., 361.), Some(-1.));
        for (index, count, x, y) in [(2, 4, 656., 284.), (14, 15, 215., 310.)] {
            let mut hashes = std::collections::HashSet::new();
            for step in 0..count {
                values[index] = step as f32 / (count - 1) as f32;
                let next = ((step + 1) % count) as f32 / (count - 1) as f32;
                assert_eq!(panel.hit_values(x, y, &values), Some((index as i32, next)));
                let image = panel.render(&values, -1);
                let mut hash = DefaultHasher::new();
                for i in 0..4 {
                    let r = lamp_rect(panel.controls[index].ordinal, i);
                    let (cx, cy) = r.center();
                    let p = ((2. * cy) as usize * image.width as usize + (2. * cx) as usize) * 4;
                    image.rgba[p..p + 4].hash(&mut hash);
                    if index == 2 {
                        assert_eq!(panel.hit_values(cx, cy, &values), Some((2, i as f32 / 3.)));
                    }
                }
                assert!(hashes.insert(hash.finish()), "duplicate lamp state at {index}/{step}");
            }
        }
        let mut spec = lib.spec_for_effect(MOOG_XL).unwrap();
        let spec = Arc::make_mut(&mut spec);
        prepare(spec).unwrap();
        spec.elements.retain(|e| e.id != "I-envdest-lamp-rate");
        assert!(bindings(spec).is_none());
    }
}
