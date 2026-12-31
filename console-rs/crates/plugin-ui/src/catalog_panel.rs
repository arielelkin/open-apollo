//! Optional shared face for optical and FET compressors and selected EQs. The host
//! keeps its own controls and parameter handling even when artwork is present.
use crate::artwork::{assets, blit};
use crate::params::clamp01;
use crate::spec::ElementKind::{Filmstrip, Knob, Shape, Switch, Zone};
use crate::spec::{ActionKind, ElementKind, FrameSourceKind};
use crate::{MockParams, ParamSource, PluginPanel, PluginSpec, PluginSpecLibrary};
use houston::{ImageData, Rect};
use rack::{Assets, Draw, Ui};
use std::hash::{DefaultHasher, Hash, Hasher};
use std::sync::{Arc, LazyLock};
use tiny_skia::{Color, Paint, PathBuilder, Pixmap, Stroke, Transform};

const OPTICAL: Rect = Rect::new(0., 0., 950., 263.);
const FET: Rect = Rect::new(0., 0., 950., 175.);
const FET_LEGACY: Rect = Rect::new(0., 0., 950., 172.);
const LN: &str = "UAD UA 1176LN Legacy";
const SE: &str = "UAD UA 1176SE Legacy";
const LA2A: &str = "UAD Teletronix LA-2A Legacy";
const REVA: &str = "UAD UA 1176 Rev A";
const AE: &str = "UAD UA 1176AE";
const GRAY: &str = "UAD Teletronix LA-2A Gray";
const SILVER: &str = "UAD Teletronix LA-2A Silver";
const LA2: &str = "UAD Teletronix LA-2";

const EQP: &str = "UAD Pultec EQP-1A Legacy";
const PRO: &str = "UAD Pultec-Pro Legacy";
const MAAG: &str = "UAD Maag EQ4";
const HELIOS: &str = "UAD Helios Type 69 Legacy";

#[derive(serde::Deserialize)]
struct Equalizer {
    title: String,
    labels: Vec<String>,
    ordinals: Vec<u16>,
    steps: Vec<Vec<String>>,
    maxima: Vec<u32>,
}

// Both channel layouts expose the same bank in host order.
fn equalizer(effect: &str) -> Option<&'static Equalizer> {
    static BANKS: LazyLock<Vec<Equalizer>> = LazyLock::new(|| {
        let catalog: serde_json::Value = serde_json::from_str(include_str!("../../../../vst3/classics.json")).unwrap();
        ["eqp", "pultecpro", "maag", "helios"]
            .into_iter()
            .map(|key| serde_json::from_value(catalog[key].clone()).unwrap())
            .collect()
    });
    BANKS.iter().find(|eq| eq.title == effect)
}

fn title(key: &str) -> Option<&'static str> {
    match key {
        "eqp" | "eqpst" => Some(EQP),
        "pultecpro" | "pultecprost" => Some(PRO),
        "maag" | "maagst" => Some(MAAG),
        "helios" | "heliosst" => Some(HELIOS),
        LA2A | "la2a" | "la2ast" => Some(LA2A),
        // The mono Legacy instance uses its own metered renderer.
        LN | "lnst" => Some(LN),
        SE | "1176se" | "1176sest" => Some(SE),
        REVA | "reva" | "revast" => Some(REVA),
        AE | "ae" | "aest" => Some(AE),
        GRAY | "gray" | "grayst" => Some(GRAY),
        SILVER | "silver" | "silverst" => Some(SILVER),
        LA2 | "la2" | "la2st" => Some(LA2),
        _ => None,
    }
}

fn bounds(effect: &str) -> Rect {
    match effect {
        EQP => Rect::new(0., 0., 950., 264.),
        PRO => Rect::new(0., 0., 950., 454.),
        MAAG => Rect::new(0., 0., 545., 136.),
        HELIOS => Rect::new(0., 0., 545., 110.),
        SE | LN => FET_LEGACY,
        REVA | AE => FET,
        _ => OPTICAL,
    }
}

struct Control {
    rect: Rect,
    ordinal: u16,
    kind: ElementKind,
}

fn bindings(spec: &PluginSpec, effect: &str) -> Option<Vec<Control>> {
    let bounds = bounds(effect);
    let background = match effect {
        EQP => "pultec_eqp_1a_legacy_1400",
        PRO => "pultec_pro_legacy_2000",
        MAAG => "maag_eq4__BACKGROUND",
        HELIOS => "helios_type_69_legacy_5100",
        LA2A => "teletronix_la_2a_legacy_1100",
        LN => "I_ua_1176ln_legacy_bg",
        SE => "I_ua_1176se_legacy_bg",
        REVA => "UA_1176RevA_panel",
        AE => "UA_1176AE_panel",
        GRAY => "UA_LA-2A-GRAY_panel",
        SILVER => "UA_LA-2A-SILVER_panel",
        LA2 => "UA_LA-2_panel",
        _ => return None,
    };
    if spec.effect_name != effect
        || spec.schema != 2
        || spec.background.as_deref() != Some(background)
        || (spec.size.w, spec.size.h) != (bounds.w, bounds.h)
    {
        return None;
    }
    let eq = equalizer(effect);
    let mut expected = vec![("Peak Reduct", Knob), ("Gain", Knob)];
    if let Some(eq) = eq {
        expected.clear();
        for (i, label) in eq.labels.iter().enumerate() {
            let steps = eq.steps.get(i)?;
            let ordinal = *eq.ordinals.get(i)?;
            let actual = spec.step_labels(ordinal).unwrap_or_default();
            // The six Maag gain selectors encode their detents in the sprite alone.
            if !(effect == MAAG && (1..=6).contains(&ordinal) && actual.is_empty()) {
                if actual.len() != steps.len()
                    || actual.iter().zip(steps).any(|(a, b)| {
                        if matches!(effect, EQP | PRO) {
                            a.replace(" CPS", " Hz").replace(" KCS", " kHz") != *b
                        } else {
                            a != b
                        }
                    })
                {
                    return None;
                }
            }
            expected.push((label.as_str(), if steps.len() == 2 { Switch } else { Knob }));
        }
    } else if matches!(effect, REVA | AE | SE | LN) {
        expected = vec![("Input", Knob), ("Output", Knob), ("Attack", Knob), ("Release", Knob)];
    } else if effect == LA2 {
        expected.push(("Emphasis", Knob));
    } else {
        expected.push(("Comp/Limit", Switch));
        if spec.step_labels(2)? != ["Comp", "Limit"] {
            return None;
        }
        if effect != LA2A {
            expected.push(("Emphasis", Zone));
            if !spec.elements.iter().any(|e| e.kind == Shape && e.rotate.as_ref().and_then(|r| r.param) == Some(3)) {
                return None;
            }
        }
    }
    let mut controls = Vec::new();
    for (i, (name, kind)) in expected.into_iter().enumerate() {
        let k = eq.map_or(i as u16, |eq| eq.ordinals[i]);
        if spec.parameter(k)?.name != name {
            return None;
        }
        let mut matches = spec.elements.iter().filter(|e| {
            e.param == Some(k)
                && e.kind == kind
                && e.opacity != Some(0.)
                && (kind != Zone || e.gesture.as_deref() == Some("drag"))
        });
        let e = matches.next()?;
        let r = e.rect();
        if matches.next().is_some()
            || !bounds.contains(r.x, r.y)
            || r.max_x() > bounds.w
            || r.max_y() > bounds.h
            || r.w < 1.
            || r.h < 1.
            || (kind != Zone && (e.sprite.is_none() || e.frame_count() < 2))
            || (kind == Switch && e.frame_count() != 2)
        {
            return None;
        }
        if let Some(eq) = eq
            && !eq.steps[i].is_empty()
            && (e.frame_count() as usize != eq.steps[i].len() || *eq.maxima.get(i)? != e.frame_count() - 1)
        {
            return None;
        }
        controls.push(Control { rect: r, ordinal: k, kind });
    }
    if matches!(effect, REVA | AE | SE | LN) {
        let ratio = spec.parameter(4)?;
        let steps = ratio.steps.as_ref()?;
        if ratio.name != "Ratio" {
            return None;
        }
        let film_id = if matches!(effect, SE | LN) {
            if steps != &["4:1", "8:1", "12:1", "20:1", "ALL"] {
                return None;
            }
            "filmstrip-7-ratio-bank"
        } else {
            let labels = if effect == AE {
                ["None", "2:1", "4:1", "8:1", "20:1"]
            } else {
                ["None", "4:1", "8:1", "12:1", "20:1"]
            };
            if steps.len() != 11 || steps[..5] != labels {
                return None;
            }
            let pairs = [(1, 2), (2, 3), (3, 4), (1, 3), (2, 4), (1, 4)];
            for (step, (a, b)) in steps[5..].iter().zip(pairs) {
                if step != &format!("{}+{}", labels[a], labels[b]) {
                    return None;
                }
            }
            "ratio_buttons-film"
        };
        let film = spec.elements.iter().find(|e| e.kind == Filmstrip && e.id == film_id)?;
        let source = film.frame_source.as_ref()?;
        if film.rect().x < 0.
            || film.rect().y < 0.
            || film.rect().max_x() > bounds.w
            || film.rect().max_y() > bounds.h
            || source.kind != FrameSourceKind::Table
            || source.params.as_deref() != Some(&[4])
            || !source.table.as_ref()?.iter().enumerate().all(|(i, row)| {
                row.key == [i as f64 / (steps.len() - 1) as f64]
                    && row.frame.is_some_and(|f| f >= 0 && (f as u32) < film.frame_count())
            })
            || source.table.as_ref()?.len() != steps.len()
        {
            return None;
        }
        controls.push(Control { rect: film.rect(), ordinal: 4, kind: Filmstrip });
    }
    Some(controls)
}

pub struct CatalogPanel {
    panel: PluginPanel,
    assets: Assets,
    controls: Vec<Control>,
    base: Pixmap,
    ratio_buttons: Vec<(Rect, f32)>,
    bounds: Rect,
}

impl CatalogPanel {
    pub fn locate(effect: &str) -> Option<Self> {
        Self::load(&PluginSpecLibrary::locate()?, effect)
    }

    pub fn load(lib: &PluginSpecLibrary, effect: &str) -> Option<Self> {
        let effect = title(effect)?;
        let mut spec = lib.spec_for_effect(effect)?;
        let controls = bindings(&spec, effect)?;
        let bounds = bounds(effect);
        let mut ratio_buttons = Vec::new();
        if matches!(effect, REVA | AE | SE | LN) {
            let singles = if matches!(effect, SE | LN) { [0., 0.25, 0.5, 0.75] } else { [0.1, 0.2, 0.3, 0.4] };
            for e in spec.elements.iter().filter(|e| e.kind == Zone && e.param == Some(4)) {
                let action = e.action.as_ref()?;
                let value = action.value? as f32;
                let (x, y) = e.rect().center();
                if action.kind != ActionKind::Set
                    || action.param != Some(4)
                    || !controls[4].rect.contains(x, y)
                    || !singles.contains(&value)
                    || ratio_buttons.iter().any(|&(_, v)| v == value)
                {
                    return None;
                }
                ratio_buttons.push((e.rect(), value));
            }
            if ratio_buttons.len() != 4 {
                return None;
            }
        }
        if !lib.availability(&spec).is_ready() {
            return None;
        }
        let assets = assets(lib);
        let image = |name: &str| assets.images.get(&lib.sprite_key(name)?);
        let bg = image(spec.background.as_ref()?)?;
        if (bg.width, bg.height) != ((2. * bounds.w) as u32, (2. * bounds.h) as u32) {
            return None;
        }
        let mut base = Pixmap::new(bg.width, bg.height)?;
        base.fill(Color::from_rgba8(25, 32, 38, 255));
        let scale = Transform::from_scale(2., 2.);
        blit(&mut base, &bg, bounds, None, scale);

        // Omit the needle without a meter feed. Leave unbound controls
        // and lamp housings dimmed at their spec defaults on the backing plate.
        let face = Arc::make_mut(&mut spec);
        face.background = None;
        face.elements.retain(|e| {
            matches!(e.kind, Knob | Switch | Zone | Shape)
                || matches!(
                    e.id.as_str(),
                    "filmstrip-7-ratio-bank"
                        | "filmstrip-12-meter-bank"
                        | "ratio_buttons-film"
                        | "meter_buttons-film"
                        | "power_light-film"
                        | "power_led-film"
                )
        });
        for e in &face.elements {
            if matches!(e.kind, Knob | Switch | Filmstrip) {
                let sprite = image(e.sprite.as_ref()?)?;
                let r = e.rect();
                if sprite.width != (2. * r.w) as u32
                    || sprite.height != ((2. * r.h) as u32).checked_mul(e.frame_count())?
                    || r.w > bounds.w
                    || r.h > bounds.h
                {
                    return None;
                }
            }
        }
        let panel = PluginPanel::new(spec, lib, "optical");
        let mut ui = Ui::new(&assets);
        panel.build(&mut ui, bounds, &MockParams::from_spec(&panel.spec));
        for cmd in ui.list.items {
            if let Draw::Image { key, dst, frame, .. } = cmd
                && !key.starts_with("runtime:")
                && !controls.iter().any(|c| c.rect == dst)
            {
                blit(&mut base, assets.images.get(&key)?.as_ref(), dst, frame, scale);
            }
        }
        let mut shade = Paint::default();
        shade.set_color_rgba8(7, 14, 20, 76);
        base.fill_rect(tiny_skia::Rect::from_xywh(0., 0., bounds.w, bounds.h)?, &shade, scale, None);
        Some(Self { panel, assets, controls, base, ratio_buttons, bounds })
    }

    /// Logical points. The raster uses two pixels per point.
    pub fn size(&self) -> (u32, u32) {
        (self.bounds.w as u32, self.bounds.h as u32)
    }

    /// Number of normalized values in the host bank, including one value for a ratio bank.
    pub fn control_count(&self) -> usize {
        self.controls.len()
    }

    fn regions(&self) -> impl Iterator<Item = (Rect, usize, Option<f32>)> + '_ {
        self.controls
            .iter()
            .enumerate()
            .filter(|(_, c)| c.kind != Filmstrip)
            .map(|(i, c)| (c.rect, i, None))
            .chain(self.ratio_buttons.iter().map(|&(r, v)| (r, 4, Some(v))))
    }

    /// Returns host index and either a normalized step or -1 for host handling.
    /// Only Comp/Limit receives its current state here. Hosts toggle EQ switches
    /// using the current value at the returned index.
    pub fn hit(&self, x: f32, y: f32, limit: bool) -> Option<(i32, f32)> {
        let (_, i, step) = self.regions().find(|(r, _, _)| r.contains(x, y))?;
        let value = if self.controls[i].kind == Switch
            && matches!(self.panel.spec.effect_name.as_str(), LA2A | GRAY | SILVER)
        {
            u8::from(!limit) as f32
        } else {
            step.unwrap_or(-1.)
        };
        Some((i as i32, value))
    }

    pub fn render(&self, values: &[f32], active: i32) -> ImageData {
        let mut out = self.base.clone();
        let mut params = MockParams::from_spec(&self.panel.spec);
        for (control, &v) in self.controls.iter().zip(values) {
            params.set(control.ordinal, clamp01(v.into()));
        }
        let mut ui = Ui::new(&self.assets);
        self.panel.build(&mut ui, self.bounds, &params);
        let scale = Transform::from_scale(2., 2.);
        for cmd in ui.list.items {
            let Draw::Image { key, dst, frame, .. } = cmd else { continue };
            // The Gray/Silver screw consists of runtime shapes inside a drag zone.
            let (x, y) = dst.center();
            if self.controls.iter().any(|c| c.rect == dst || (c.kind == Zone && c.rect.contains(x, y)))
                && let Some(img) = self.assets.images.get(&key)
            {
                blit(&mut out, &img, dst, frame, scale);
            }
        }
        for (i, control) in self.controls.iter().enumerate() {
            let r = control.rect;
            let (x, y) = r.center();
            let mut paint = Paint::default();
            paint.set_color(if active == i as i32 { Color::WHITE } else { Color::from_rgba8(255, 202, 120, 255) });
            // The sprite bounds include shadows and sometimes the printed
            // scale. Keep focus outlines inside the surrounding labels.
            let path = if control.kind == Switch && matches!(self.panel.spec.effect_name.as_str(), MAAG | HELIOS) {
                let b = r.inset(3., 3., 3., 3.);
                tiny_skia::Rect::from_xywh(b.x, b.y, b.w, b.h).map(PathBuilder::from_rect)
            } else if control.kind == Filmstrip {
                let b = r.inset(9., 9., 9., 9.);
                tiny_skia::Rect::from_xywh(b.x, b.y, b.w, b.h).map(PathBuilder::from_rect)
            } else {
                let radius = if !self.ratio_buttons.is_empty() && i < 2 {
                    0.44
                } else if r.w < 40. {
                    0.46
                } else {
                    0.36
                };
                PathBuilder::from_circle(x, y, r.w * radius)
            };
            if let Some(path) = path {
                out.stroke_path(&path, &paint, &Stroke { width: 2., ..Default::default() }, scale, None);
            }
        }
        ImageData { width: out.width(), height: out.height(), rgba: out.take() }
    }

    /// Return only the approved host regions, leaving raw panel hits private.
    /// Four single-ratio buttons are defined by the FET specs. Hosts must
    /// retain a full selector (including ALL on the Legacy models) alongside this face.
    pub fn build_with_steps(
        &self,
        ui: &mut Ui,
        area: Rect,
        values: &[f32],
        active: i32,
    ) -> Vec<(Rect, usize, Option<f32>)> {
        let s = (area.w / self.bounds.w).min(area.h / self.bounds.h);
        let face = area.centered(self.bounds.w * s, self.bounds.h * s);
        let mut hash = DefaultHasher::new();
        self.panel.spec.effect_name.hash(&mut hash);
        active.hash(&mut hash);
        for v in values {
            v.to_bits().hash(&mut hash);
        }
        if let Some(key) =
            ui.assets.images.put_raster("panel/optical/art", hash.finish(), || Some(self.render(values, active)))
        {
            ui.image(&key, face, None, None, 1.);
        }
        self.regions()
            .map(|(r, i, step)| {
                let step = if self.controls[i].kind == Switch {
                    Some(u8::from(!values.get(i).is_some_and(|v| *v >= 0.5)) as f32)
                } else {
                    step
                };
                (Rect::new(face.x + r.x * s, face.y + r.y * s, r.w * s, r.h * s), i, step)
            })
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn equalizers_require_exact_keys_and_matching_selector_order() {
        for (mono, stereo, name) in [
            ("eqp", "eqpst", EQP),
            ("maag", "maagst", MAAG),
            ("helios", "heliosst", HELIOS),
            ("pultecpro", "pultecprost", PRO),
        ] {
            assert_eq!(title(mono), Some(name));
            assert_eq!(title(stereo), Some(name));
            assert_eq!(title(name), None);
            assert_eq!(title(&format!("{stereo}st")), None);
            assert!(equalizer(name).is_some());
        }
        let mut spec = json!({"schema":2, "effectName":EQP, "namePattern":"EQP", "background":"pultec_eqp_1a_legacy_1400",
            "size":{"w":950,"h":264}, "parameters":[], "elements":[]});
        for (i, name) in [(0, "LF Boost"), (2, "Low Freq"), (4, "HF Boost")] {
            spec["parameters"].as_array_mut().unwrap().push(json!({"index":i,"name":name}));
            spec["elements"].as_array_mut().unwrap().push(json!({"id":name,"param":i,"kind":"knob",
                "x":i*30,"y":1,"w":20,"h":20,"sprite":"dial","frames":4}));
        }
        spec["parameters"][1]["steps"] = json!(["20 CPS", "30 CPS", "60 CPS", "100 CPS"]);
        let mut spec = PluginSpec::from_json(&spec.to_string()).unwrap();
        assert_eq!(bindings(&spec, EQP).unwrap().iter().map(|c| c.ordinal).collect::<Vec<_>>(), [0, 2, 4]);
        spec.parameters[1].steps.as_mut().unwrap().swap(0, 1);
        assert!(bindings(&spec, EQP).is_none());
        spec.parameters[1].steps.as_mut().unwrap().swap(0, 1);
        spec.parameters[2].name = "HF Atten".into();
        assert!(bindings(&spec, EQP).is_none());
    }

    #[test]
    #[ignore = "requires local EQ specs and generated artwork"]
    fn installed_equalizers_bind_only_host_controls_at_both_scales() {
        let lib = PluginSpecLibrary::locate().unwrap();
        let cache = assets(&lib);
        for key in ["eqp", "eqpst", "maag", "maagst", "helios", "heliosst", "pultecpro", "pultecprost"] {
            let panel = CatalogPanel::load(&lib, key).expect(key);
            let eq = equalizer(title(key).unwrap()).unwrap();
            let (w, h) = panel.size();
            let area = Rect::new(31., 13., w as f32 / 2., h as f32 / 2.);
            let mut ui = Ui::new(&cache);
            let n = eq.labels.len();
            assert_eq!(panel.control_count(), n);
            let regions = panel.build_with_steps(&mut ui, area, &vec![0.; n], -1);
            let high = panel.build_with_steps(&mut ui, area, &vec![1.; n], -1);
            assert!(ui.hits.is_empty());
            assert_eq!(regions.len(), n);
            for (r, i, step) in regions {
                let (x, y) = r.center();
                for limit in [false, true] {
                    assert_eq!(
                        panel.hit((x - area.x) * 2., (y - area.y) * 2., limit),
                        Some((i as i32, -1.)),
                        "{key} {i}"
                    );
                }
                let binary = eq.maxima[i] == 1;
                assert_eq!(step, binary.then_some(1.));
                assert_eq!(high[i].2, binary.then_some(0.));
                if key.ends_with("st") {
                    continue;
                }
                let mut frames = std::collections::HashSet::new();
                let last = eq.steps[i].len().max(2) - 1;
                for step in 0..=last {
                    let mut values = vec![0.; n];
                    values[i] = step as f32 / last as f32;
                    let image = panel.render(&values, -1);
                    assert_eq!((image.width, image.height), (w * 2, h * 2));
                    let mut hash = DefaultHasher::new();
                    let rect = panel.controls[i].rect;
                    for row in (rect.y * 2.) as usize..(rect.max_y() * 2.) as usize {
                        let p = (row * image.width as usize + (2. * rect.x) as usize) * 4;
                        image.rgba[p..p + (8. * rect.w) as usize].hash(&mut hash);
                    }
                    frames.insert(hash.finish());
                }
                assert_eq!(frames.len(), last + 1, "{key} {}", eq.labels[i]);
            }
            for e in &panel.panel.spec.elements {
                if e.param.is_some_and(|k| !eq.ordinals.contains(&k)) {
                    let (x, y) = e.rect().center();
                    assert_eq!(panel.hit(x, y, false), None, "{key} {}", e.id);
                }
            }
        }
    }

    #[test]
    fn exact_title_and_host_order_are_required() {
        for (mono, stereo, name) in [
            ("1176se", "1176sest", SE),
            ("la2a", "la2ast", LA2A),
            ("reva", "revast", REVA),
            ("ae", "aest", AE),
            ("gray", "grayst", GRAY),
            ("silver", "silverst", SILVER),
            ("la2", "la2st", LA2),
        ] {
            assert_eq!(title(mono), Some(name));
            assert_eq!(title(stereo), Some(name));
            assert_eq!(title(name), Some(name));
        }
        assert_eq!(title("lnst"), Some(LN));
        assert_eq!(title(LN), Some(LN));
        for key in ["1176", "la2ast-other", "1176s", "grayst-other", ""] {
            assert_eq!(title(key), None);
        }
        let mut spec = json!({"schema":2,"effectName":LA2,"namePattern":"LA-2","background":"UA_LA-2_panel",
            "size":{"w":950,"h":263},"parameters":[],"elements":[]});
        for (i, name) in ["Peak Reduct", "Gain", "Emphasis"].iter().enumerate() {
            spec["parameters"].as_array_mut().unwrap().push(json!({"index":i,"name":name}));
            spec["elements"].as_array_mut().unwrap().push(json!({"id":name,"param":i,"kind":"knob",
                "x":i*30,"y":1,"w":20,"h":20,"sprite":"dial","frames":2}));
        }
        let mut spec = PluginSpec::from_json(&spec.to_string()).unwrap();
        assert_eq!(bindings(&spec, LA2).unwrap().len(), 3);
        assert!(bindings(&spec, GRAY).is_none());
        spec.parameters[2].name = "Comp/Limit".into();
        assert!(bindings(&spec, LA2).is_none());
        spec.parameters[2].name = "Emphasis".into();
        spec.elements[2].param = Some(3);
        assert!(bindings(&spec, LA2).is_none());
    }

    #[test]
    #[ignore = "requires local optical specs and generated artwork"]
    fn installed_optical_faces_match_at_both_host_scales() {
        let lib = PluginSpecLibrary::locate().unwrap();
        let cache = assets(&lib);
        for (name, count) in [("grayst", 4), ("silver", 4), ("la2st", 3), ("la2ast", 3)] {
            let panel = CatalogPanel::load(&lib, name).expect(name);
            let area = Rect::new(27., 10., 475., 160.);
            let mut ui = Ui::new(&cache);
            let regions = panel.build_with_steps(&mut ui, area, &[0.; 4], -1);
            assert!(ui.hits.is_empty());
            assert_eq!(regions.len(), count);
            let idle = cache.images.get("runtime:panel/optical/art").unwrap();
            assert_eq!((idle.width, idle.height), (1900, 526));
            for (r, i, step) in regions {
                let (x, y) = r.center();
                let x = (x - area.x) * 2.;
                let y = (y - area.centered(475., 131.5).y) * 2.;
                let toggle = i == 2 && name != "la2st";
                assert_eq!(step, toggle.then_some(1.));
                assert_eq!(panel.hit(x, y, false), Some((i as i32, if toggle { 1. } else { -1. })));
                assert_eq!(panel.hit(x, y, true), Some((i as i32, if toggle { 0. } else { -1. })));
                let mut values = [0.; 4];
                values[i] = 1.;
                let changed = panel.render(&values, -1);
                let r = panel.controls[i].rect;
                assert!(
                    ((2. * r.y) as usize..(2. * r.max_y()) as usize).any(|row| {
                        let p = (row * 1900 + (2. * r.x) as usize) * 4;
                        let q = p + (8. * r.w) as usize;
                        idle.rgba[p..q] != changed.rgba[p..q]
                    }),
                    "{name} control {i} must change its own artwork"
                );
            }
            for (x, y) in [(475., 110.), (474., 197.), (800., 175.), (800., 80.)] {
                assert!(panel.hit(x, y, false).is_none());
            }
        }
    }

    #[test]
    #[ignore = "requires local Rev A, AE and Legacy specs and generated artwork"]
    fn installed_fet_faces_preserve_all_ratio_frames() {
        let lib = PluginSpecLibrary::locate().unwrap();
        let cache = assets(&lib);
        for name in ["reva", "ae", "1176se", "lnst"] {
            let panel = CatalogPanel::load(&lib, name).expect(name);
            let mut ui = Ui::new(&cache);
            let regions = panel.build_with_steps(&mut ui, panel.bounds, &[0.; 5], -1);
            assert!(ui.hits.is_empty());
            assert_eq!(regions.len(), 8);
            for (r, i, step) in regions {
                let (x, y) = r.center();
                assert_eq!(panel.hit(x, y, false), Some((i as i32, step.unwrap_or(-1.))));
                assert_eq!(step.is_some(), i == 4);
            }
            let legacy = matches!(name, "1176se" | "lnst");
            assert_eq!(panel.hit(597., 40., false), Some((4, if legacy { 0.75 } else { 0.4 })));
            assert_eq!(panel.hit(597., 129., false), Some((4, if legacy { 0. } else { 0.1 })));
            assert_eq!(panel.hit(833., 40., false), None);
            assert_eq!(panel.hit(231., 49., false), None);
            let mut frames = std::collections::HashSet::new();
            let last = if legacy { 4 } else { 10 };
            for step in 0..=last {
                let image = panel.render(&[0., 0., 0., 0., step as f32 / last as f32], -1);
                let mut hash = DefaultHasher::new();
                for row in 26..312 {
                    let p = (row * 1900 + 1150) * 4;
                    image.rgba[p..p + 360].hash(&mut hash);
                }
                frames.insert(hash.finish());
            }
            assert_eq!(frames.len(), last + 1, "{name} display must track combined ratios");
        }
    }
}
