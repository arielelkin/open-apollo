//! Optional owner-imported faces for the shared plug-in catalog. The host
//! keeps its own controls and parameter handling even when artwork is present.
use crate::artwork::{PanelRaster, Sprite, SpriteCache, assets, blit};
use crate::native_switch::NativeSwitch;
use crate::params::clamp01;
use crate::spec::ElementKind::{Button, Filmstrip, Image, Knob, Menu, Shape, Switch, Zone};
use crate::spec::{ActionKind, ElementKind, FrameSourceKind};
use crate::{MockParams, ParamSource, PluginPanel, PluginSpec, PluginSpecLibrary};
use houston::{ImageData, Rect};
use rack::{Assets, Draw, Ui};
use std::hash::{DefaultHasher, Hash, Hasher};
use std::sync::{Arc, LazyLock};
use tiny_skia::{Color, Paint, PathBuilder, Pixmap, Stroke, Transform};

mod moog_xl;
mod oxford;
mod realverb;
use moog_xl::MOOG_XL;
use oxford::{ENVOLUTION, INFLATOR};
pub use oxford::window_spec;
use realverb::REALVERB;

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

const UA610B: &str = "UAD UA 610-B";
const SUBSYNTH: &str = "UAD bx_subsynth";
const MOOG: &str = "UAD Moog Multimode Filter";
const MOOG_SE: &str = "UAD Moog Multimode Filter SE";
const CS1: &str = "UAD CS-1";
const CS1_STRIP: Rect = Rect::new(0., -320., 540., 668.);
const RAW: &str = "UAD Raw";
const AMPEG: &str = "UAD Ampeg SVTVR Classic";

#[derive(serde::Deserialize)]
struct HostBank {
    title: String,
    labels: Vec<String>,
    ordinals: Vec<u16>,
    steps: Vec<Vec<String>>,
    maxima: Vec<u32>,
}

// Read the same host order used by the desktop and DAW editors.
fn host_bank(effect: &str) -> Option<&'static HostBank> {
    static BANKS: LazyLock<Vec<HostBank>> = LazyLock::new(|| {
        let catalog: serde_json::Value = serde_json::from_str(include_str!("../../../../vst3/classics.json")).unwrap();
        [
            "eqp",
            "pultecpro",
            "maag",
            "helios",
            "raw",
            "ampeg",
            "ua610b",
            "subsynth",
            "moog",
            "moogse",
            "moogxl",
            "envolution",
            "inflator",
            "realverb",
            "cs1",
        ]
        .into_iter()
        .map(|key| serde_json::from_value(catalog[key].clone()).unwrap())
        .collect()
    });
    BANKS.iter().find(|bank| bank.title == effect)
}

fn title(key: &str) -> Option<&'static str> {
    match key {
        "ua610b" | "ua610bst" => Some(UA610B),
        "subsynth" | "subsynthst" => Some(SUBSYNTH),
        "moog" | "moogst" => Some(MOOG),
        "moogse" | "moogsest" => Some(MOOG_SE),
        "moogxl" | "moogxlst" => Some(MOOG_XL),
        "envolution" | "envolutionst" => Some(ENVOLUTION),
        "inflator" | "inflatorst" => Some(INFLATOR),
        "realverb" | "realverbst" => Some(REALVERB),
        "cs1" | "cs1st" => Some(CS1),
        "raw" | "rawst" => Some(RAW),
        "ampeg" | "ampegst" => Some(AMPEG),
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
        UA610B => Rect::new(0., 0., 284., 700.),
        SUBSYNTH => Rect::new(0., 0., 595., 481.),
        MOOG | MOOG_SE => Rect::new(0., 0., 720., 270.),
        MOOG_XL => Rect::new(0., 0., 912., 503.),
        ENVOLUTION => Rect::new(0., 0., 602., 449.),
        INFLATOR => Rect::new(0., 0., 447., 370.),
        REALVERB => Rect::new(0., 0., 525., 523.),
        CS1 => Rect::new(0., 0., 540., 162.),
        RAW => Rect::new(0., 0., 520., 440.),
        AMPEG => Rect::new(0., 0., 940., 458.),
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

// These panels store their backing plate as an image. Strip the optional
// toolbar, keeping all control coordinates relative to the plate.
fn backing_plate(spec: &mut PluginSpec, effect: &str) -> Option<()> {
    let (id, top) = if effect == UA610B { ("background-image", 0.) } else { ("chrome-panel", 24.) };
    let bg = spec.elements.iter().find(|e| e.id == id)?;
    let size = bounds(effect);
    if spec.background.is_some()
        || spec.size.h != size.h + top
        || bg.kind != Image
        || bg.rect() != Rect::new(0., top, size.w, size.h)
    {
        return None;
    }
    spec.background = bg.sprite.clone();
    spec.size.h -= top;
    spec.elements.retain(|e| e.y >= top && e.id != id);
    for e in &mut spec.elements {
        e.y -= top;
    }
    Some(())
}

// The trim screw sits in the top-left 15 points of its transparent strip.
fn trim_screw(r: Rect) -> Rect {
    Rect::new(r.x - 2.5, r.y - 2.5, 20., 20.)
}

// A single four-state selector drives all three solo buttons. Both the
// artwork and the click tables must agree on which band each button selects.
const SOLO: [Rect; 3] =
    [Rect::new(258., 364., 23., 26.), Rect::new(370., 364., 23., 26.), Rect::new(313., 254., 23., 26.)];

fn solo_bank(spec: &PluginSpec) -> Option<Control> {
    let mut switches = spec.elements.iter().filter(|e| e.kind == Switch && e.param == Some(15));
    let steps = [0., 0.333333, 0.666667, 1.];
    for (i, rect) in SOLO.iter().enumerate() {
        let e = switches.next()?;
        let src = e.frame_source.as_ref()?;
        let frames = src.table.as_ref()?;
        let action = e.action.as_ref()?;
        let targets = action.table.as_ref()?;
        if e.rect() != *rect
            || e.sprite.as_deref() != Some("bx_subsynth__BUTTONSOLO_C0")
            || e.frame_count() != 2
            || e.reverse == Some(true)
            || src.kind != FrameSourceKind::Table
            || src.params.as_deref() != Some(&[15])
            || action.kind != ActionKind::Table
            || action.param != Some(15)
            || action.keys.is_some()
            || frames.len() != 4
            || targets.len() != 4
        {
            return None;
        }
        for (j, &step) in steps.iter().enumerate() {
            let on = i + 1 == j;
            if frames[j].key != [step]
                || frames[j].frame != Some(i32::from(on))
                || targets[j].current != Some(step)
                || targets[j].value != if on { 0. } else { steps[i + 1] }
            {
                return None;
            }
        }
    }
    switches.next().is_none().then_some(Control {
        rect: Rect::new(258., 254., 135., 136.),
        ordinal: 15,
        kind: Filmstrip,
    })
}

// Only the amp and the open rack are used. The optional toolbar, bank,
// rack state actions and preset controls are outside the host bank.
fn open_rack(spec: &mut PluginSpec) -> Option<()> {
    let bg = spec.elements.iter().find(|e| e.id == "chrome-panel")?;
    let rack = spec.elements.iter().find(|e| e.id == "img-cviewcontainer")?;
    if spec.background.is_some()
        || spec.size.h != 482.
        || bg.kind != Image
        || bg.rect() != Rect::new(0., 24., 940., 458.)
        || rack.kind != Image
        || rack.rect() != Rect::new(0., 332., 940., 150.)
        || rack.sprite.as_deref() != Some("ampeg_svtvr_classic__HEADRACKCLASSIC")
    {
        return None;
    }
    spec.background = bg.sprite.clone();
    spec.size.h -= 24.;
    *spec.states.as_mut()?.get_mut("rack")? = 1.;
    spec.elements.retain(|e| e.y >= 24. && !matches!(e.id.as_str(), "chrome-panel" | "j-rack-open" | "j-rack-close"));
    for e in &mut spec.elements {
        e.y -= 24.;
    }
    Some(())
}

fn svg_text(label: &str) -> String {
    label.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;")
}

// The amp uses abbreviated native names and two explicit jack actions.
// Require the host's exact ordinal order, including Bypass after Bass.
fn amp_controls(spec: &mut PluginSpec) -> Option<()> {
    let bank = host_bank(AMPEG)?;
    if bank.ordinals != [2, 3, 4, 5, 6, 7, 8, 9, 10, 0] {
        return None;
    }
    for (id, param, frames) in
        [("bypass-switch", 0, [1, 0]), ("cmoviebitmap-led", 5, [0, 1]), ("cmoviebitmap-led-1", 5, [1, 0])]
    {
        let e = spec.elements.iter().find(|e| e.id == id)?;
        let src = e.frame_source.as_ref()?;
        let rows = src.table.as_ref()?;
        if src.kind != FrameSourceKind::Table
            || src.params.as_deref() != Some(&[param])
            || rows.len() != 2
            || e.frame_count() != 2
            || e.reverse == Some(true)
            || rows.iter().enumerate().any(|(i, r)| r.key != [i as f64] || r.frame != Some(frames[i]))
        {
            return None;
        }
    }
    open_rack(spec)
}

// The imported strip already depicts the inactive knobs and switches.
// Clip the backing to Delay Modulator and animate only the four host dials.
fn delay_module(spec: &mut PluginSpec) -> Option<()> {
    let bank = host_bank(CS1)?;
    if (spec.size.w, spec.size.h) != (CS1_STRIP.w, CS1_STRIP.h) || bank.ordinals != [37, 41, 32, 33] {
        return None;
    }
    spec.size.h = bounds(CS1).h;
    spec.elements.retain(|e| e.param.is_some_and(|p| bank.ordinals.contains(&p)));
    for e in &mut spec.elements {
        let (sprite, rect) = match e.param? {
            37 => ("cs_1_1202_1", Rect::new(169., 416., 54., 54.)),
            41 => ("cs_1_1203", Rect::new(425., 395., 77., 65.)),
            32 => ("cs_1_1210_2", Rect::new(230., 344., 40., 33.)),
            33 => ("cs_1_1210_2", Rect::new(286., 344., 40., 33.)),
            _ => return None,
        };
        if e.rect() != rect
            || e.sprite.as_deref() != Some(sprite)
            || e.frame_count() != 49
            || e.reverse == Some(true)
            || e.frame_source.is_some()
        {
            return None;
        }
        e.y += CS1_STRIP.y;
    }
    Some(())
}

fn delay_dial(control: &Control) -> (f32, f32, f32) {
    let (x, y) = control.rect.center();
    match control.ordinal {
        37 => (x, y, 20.),
        41 => (x, y, 29.),
        _ => (x, y + 2., 15.),
    }
}

fn bindings(spec: &PluginSpec, effect: &str) -> Option<Vec<Control>> {
    let bounds = bounds(effect);
    let background = match effect {
        // These layouts also validate and adapt the plate in prepare().
        MOOG_XL => return moog_xl::bindings(spec),
        ENVOLUTION | INFLATOR => return oxford::bindings(spec, effect),
        REALVERB => return realverb::bindings(spec),
        UA610B => "UA_610-B_PANEL",
        SUBSYNTH => "bx_subsynth__BACKGROUND",
        MOOG => "moog_multimode_filter_6000",
        MOOG_SE => "moog_multimode_filter_se_6001",
        CS1 => "I_cs_1_bg",
        RAW => "raw_7858",
        AMPEG => "ampeg_svtvr_classic__BACKGROUNDCLASSIC",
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
    let bank = host_bank(effect);
    let mut expected = vec![("Peak Reduct", Knob), ("Gain", Knob)];
    if let Some(bank) = bank {
        expected.clear();
        for (i, label) in bank.labels.iter().enumerate() {
            let steps = bank.steps.get(i)?;
            let ordinal = *bank.ordinals.get(i)?;
            let actual = spec.step_labels(ordinal).unwrap_or_default();
            // The six Maag gain selectors encode their detents in the sprite alone.
            if !(effect == MAAG && (1..=6).contains(&ordinal) && actual.is_empty()) {
                if actual.len() != steps.len()
                    || actual.iter().zip(steps).any(|(a, b)| {
                        if matches!(effect, EQP | PRO) {
                            a.replace(" CPS", " Hz").replace(" KCS", " kHz") != *b
                        } else if matches!(effect, MOOG | MOOG_SE) && ordinal == 12 {
                            // Imported LFO waveform labels include display padding.
                            a.trim() != b
                        } else {
                            a != b
                        }
                    })
                {
                    return None;
                }
            }
            let kind = match (effect, ordinal) {
                (SUBSYNTH, 15) => Filmstrip,
                (AMPEG, 4) => Menu,
                (AMPEG, 5) => Zone,
                _ if steps.len() == 2 => Switch,
                _ => Knob,
            };
            let name = if effect == AMPEG {
                ["Input", "PwrSk", "RecChain", "InpType", "Ch2UlHi", "Ch2UlLo", "Ch2Vol", "Ch2Tr", "Ch2Bass", "Bypass"]
                    [i]
            } else {
                label.as_str()
            };
            expected.push((name, kind));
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
        let k = bank.map_or(i as u16, |bank| bank.ordinals[i]);
        if spec.parameter(k)?.name != name {
            return None;
        }
        if effect == SUBSYNTH && k == 15 {
            if bank?.maxima.get(i) != Some(&3) {
                return None;
            }
            controls.push(solo_bank(spec)?);
            continue;
        }
        if effect == AMPEG && k == 5 {
            let r = input_jack(spec, 0.)?;
            input_jack(spec, 1.)?;
            controls.push(Control { rect: r, ordinal: k, kind });
            continue;
        }
        let mut matches = spec.elements.iter().filter(|e| {
            e.param == Some(k)
                && e.kind == kind
                && e.opacity != Some(0.)
                && (kind != Zone || e.gesture.as_deref() == Some("drag"))
        });
        let e = matches.next()?;
        let r = e.rect();
        if effect == SUBSYNTH
            && matches!(k, 9 | 11 | 13)
            && (e.sprite.as_deref() != Some("bx_subsynth__KNOBTRIM")
                || (r.w, r.h) != (72.5, 62.5)
                || e.frame_count() != 21)
        {
            return None;
        }
        if matches!(effect, UA610B | SUBSYNTH)
            && (e.frame_source.is_some()
                || e.reverse == Some(true)
                || e.action.is_some()
                || e.visibility.is_some()
                || e.opacity.unwrap_or(1.) != 1.)
        {
            return None;
        }
        if matches!(effect, MOOG | MOOG_SE)
            && (e.reverse == Some(true)
                || e.frame_source.is_some()
                || e.visibility.is_some()
                || e.visible_when.is_some()
                || e.opacity.unwrap_or(1.) != 1.
                || (kind == Knob && !matches!(k, 7 | 12) && e.frame_count() != 61))
        {
            return None;
        }
        if matches.next().is_some()
            || !bounds.contains(r.x, r.y)
            || r.max_x() > bounds.w
            || r.max_y() > bounds.h
            || r.w < 1.
            || r.h < 1.
            || (!matches!(kind, Zone | Menu) && (e.sprite.is_none() || e.frame_count() < 2))
            || (kind == Switch && e.frame_count() != 2)
        {
            return None;
        }
        if let Some(bank) = bank
            && !bank.steps[i].is_empty()
            && (*bank.maxima.get(i)? as usize + 1 != bank.steps[i].len()
                || (kind != Menu && e.frame_count() as usize != bank.steps[i].len()))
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

fn input_jack(spec: &PluginSpec, value: f64) -> Option<Rect> {
    let id = if value == 1. { "ckickbutton-kick" } else { "ckickbutton-kick-1" };
    let e = spec.elements.iter().find(|e| e.id == id)?;
    let a = e.action.as_ref()?;
    let rect = if value == 1. { Rect::new(130., 92., 45., 32.) } else { Rect::new(126., 128., 45., 38.) };
    (e.kind == Zone && e.rect() == rect && a.kind == ActionKind::Set && a.param == Some(5) && a.value == Some(value))
        .then_some(rect)
}

// A changing layer must never be flattened into the cached plate, or its
// old position remains visible when the new frame includes transparency.
fn dynamic_layer(spec: &PluginSpec, controls: &[Control], dst: Rect) -> bool {
    let (x, y) = dst.center();
    controls.iter().any(|c| c.rect == dst || (c.kind == Zone && c.rect.contains(x, y)))
        || match spec.effect_name.as_str() {
            SUBSYNTH => SOLO.contains(&dst),
            AMPEG => spec.elements.iter().any(|e| e.kind == Filmstrip && e.rect() == dst),
            MOOG_XL => moog_xl::dynamic(dst),
            REALVERB => realverb::dynamic(dst),
            _ => false,
        }
}

pub struct CatalogPanel {
    raster: PanelRaster,
    panel: PluginPanel,
    assets: Assets,
    controls: Vec<Control>,
    base: Pixmap,
    cache: SpriteCache,
    off_plate: Option<(Pixmap, SpriteCache)>,
    power: Option<NativeSwitch>,
    buttons: Vec<(Rect, usize, Option<f32>)>,
    bounds: Rect,
}

impl CatalogPanel {
    pub fn locate(effect: &str) -> Option<Self> {
        Self::load(&PluginSpecLibrary::locate()?, effect)
    }

    pub fn load(lib: &PluginSpecLibrary, effect: &str) -> Option<Self> {
        let stereo_reverb = effect == "realverbst";
        let effect = title(effect)?;
        let mut spec = lib.spec_for_effect(effect)?;
        match effect {
            AMPEG => amp_controls(Arc::make_mut(&mut spec))?,
            UA610B | SUBSYNTH => backing_plate(Arc::make_mut(&mut spec), effect)?,
            CS1 => delay_module(Arc::make_mut(&mut spec))?,
            MOOG_XL => moog_xl::prepare(Arc::make_mut(&mut spec))?,
            ENVOLUTION | INFLATOR => oxford::prepare(Arc::make_mut(&mut spec))?,
            REALVERB => realverb::prepare(Arc::make_mut(&mut spec), stereo_reverb)?,
            _ => {}
        }
        let controls = bindings(&spec, effect)?;
        let bounds = bounds(effect);
        let mut buttons = Vec::new();
        if effect == MOOG_XL {
            moog_xl::buttons(&spec, &mut buttons)?;
        } else if effect == REALVERB {
            realverb::readouts(&spec, &mut buttons)?;
        } else if effect == AMPEG {
            for value in [0., 1.] {
                buttons.push((input_jack(&spec, value)?, 3, Some(value as f32)));
            }
        } else if effect == SUBSYNTH {
            let solo = controls.iter().position(|c| c.ordinal == 15)?;
            for (i, rect) in SOLO.into_iter().enumerate() {
                buttons.push((rect, solo, Some((i + 1) as f32 / 3.)));
            }
        } else if effect == RAW {
            let pedal = spec.elements.iter().find(|e| e.id == "image-1-internal6")?;
            let action = pedal.action.as_ref()?;
            if pedal.kind != Button
                || pedal.sprite.as_deref() != Some("raw_7859_1")
                || pedal.frame_count() != 2
                || pedal.rect() != Rect::new(231., 261., 80., 80.)
                || action.kind != ActionKind::Toggle
                || action.param != Some(4)
            {
                return None;
            }
            buttons.push((pedal.rect(), 4, None));
        }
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
                    || buttons.iter().any(|&(_, _, v)| v == Some(value))
                {
                    return None;
                }
                buttons.push((e.rect(), 4, Some(value)));
            }
            if buttons.len() != 4 {
                return None;
            }
        }
        // The full manifest also requires unrelated toolbar artwork.
        // Check the retained sprites against the manifest separately.
        let available = if matches!(effect, AMPEG | SUBSYNTH | MOOG_XL | REALVERB | ENVOLUTION | INFLATOR) {
            lib.availability_of("", &spec)
        } else {
            lib.availability(&spec)
        };
        if !available.is_ready() {
            return None;
        }
        let assets = assets(lib);
        let image = |name: &str| assets.images.get(&lib.sprite_key(name)?);
        let bg = image(spec.background.as_ref()?)?;
        let backing = if effect == CS1 { CS1_STRIP } else { bounds };
        if (bg.width, bg.height) != ((2. * backing.w) as u32, (2. * backing.h) as u32) {
            return None;
        }
        let mut base = Pixmap::new((2. * bounds.w) as u32, (2. * bounds.h) as u32)?;
        base.fill(Color::from_rgba8(25, 32, 38, 255));
        let scale = Transform::from_scale(2., 2.);
        blit(&mut base, &bg, backing, None, scale);
        // Moog replaces the entire backing when powered off. Keep a separate
        // cache so incremental redraws always restore the correct background.
        let mut off_plate = if matches!(effect, MOOG | MOOG_SE) {
            let off = spec.elements.iter().find(|e| e.id == "P-panel-power-off")?;
            let sprite = image(off.sprite.as_deref()?)?;
            if off.kind != Image || off.rect() != bounds || (sprite.width, sprite.height) != (bg.width, bg.height) {
                return None;
            }
            let mut plate = base.clone();
            blit(&mut plate, &sprite, bounds, None, scale);
            Some((plate, SpriteCache::default()))
        } else {
            None
        };

        // Omit the needle without a meter feed. Leave unbound controls
        // and lamp housings dimmed at their spec defaults on the backing plate.
        let face = Arc::make_mut(&mut spec);
        face.background = None;
        face.elements.retain(|e| {
            (effect == AMPEG && matches!(e.kind, Image | Filmstrip | Button | Menu))
                || (matches!(effect, REALVERB | ENVOLUTION | INFLATOR) && e.kind == Image)
                || (effect == MOOG_XL && e.kind == Filmstrip)
                || (effect == UA610B && e.id == "pad-switch-off")
                || (effect == RAW && e.kind == Button)
                || matches!(e.kind, Knob | Switch | Zone | Shape)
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
            if matches!(e.kind, Knob | Switch | Filmstrip | Button | Image) {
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
        let power = NativeSwitch::load(&panel, lib, &assets);
        let mut ui = Ui::new(&assets);
        let defaults = MockParams::from_spec(&panel.spec);
        if effect == SUBSYNTH
            && panel.spec.elements.iter().any(|e| e.param == Some(15) && panel.opacity(e, &defaults) != 1.)
        {
            return None;
        }
        if matches!(effect, AMPEG | RAW | CS1) && panel.spec.elements.iter().any(|e| panel.opacity(e, &defaults) != 1.)
        {
            return None;
        }
        panel.build(&mut ui, bounds, &defaults);
        for cmd in ui.list.items {
            if let Draw::Image { key, dst, frame, .. } = cmd
                && !key.starts_with("runtime:")
                // Oxford images are conditional tints drawn around the
                // runtime labels, including any visible at the defaults.
                && !(matches!(effect, INFLATOR | ENVOLUTION) && frame.is_none())
                && !dynamic_layer(&panel.spec, &controls, dst)
                && !power.as_ref().is_some_and(|p| p.owns(dst))
            {
                let sprite = assets.images.get(&key)?;
                blit(&mut base, &sprite, dst, frame, scale);
                if let Some((plate, _)) = &mut off_plate {
                    blit(plate, &sprite, dst, frame, scale);
                }
            }
        }
        // CS-1 sprites include an opaque rectangular patch of the plate.
        // Shade that face after compositing to avoid seams around the dials.
        if effect != CS1 {
            let mut shade = Paint::default();
            shade.set_color_rgba8(7, 14, 20, 76);
            let rect = tiny_skia::Rect::from_xywh(0., 0., bounds.w, bounds.h)?;
            base.fill_rect(rect, &shade, scale, None);
            if let Some((plate, _)) = &mut off_plate {
                plate.fill_rect(rect, &shade, scale, None);
            }
        }
        Some(Self {
            panel, assets, controls, base, off_plate, buttons, bounds, power,
            cache: SpriteCache::default(),
            raster: PanelRaster::new(),
        })
    }

    /// Logical points. The raster uses two pixels per point.
    pub fn size(&self) -> (u32, u32) {
        (self.bounds.w as u32, self.bounds.h as u32)
    }

    /// Number of normalized values in the host bank, including one value for a ratio bank.
    pub fn control_count(&self) -> usize {
        self.controls.len()
    }

    fn regions<'a>(&'a self, values: &'a [f32]) -> impl Iterator<Item = (Rect, usize, Option<f32>)> + 'a {
        self.controls
            .iter()
            .enumerate()
            .filter(|(_, c)| c.kind != Filmstrip && !(c.kind == Zone && self.panel.spec.effect_name == AMPEG))
            .filter_map(|(i, c)| {
                if self.panel.spec.effect_name == MOOG_XL && c.kind == Zone {
                    // Cycle only from a known current selection. The slope
                    // lamps below also provide four absolute destinations.
                    let current = values.get(i).filter(|v| v.is_finite())?;
                    let count = self.panel.spec.step_labels(c.ordinal)?.len();
                    let next = (crate::params::step_index((*current).into(), count) + 1) % count;
                    return Some((c.rect, i, Some(next as f32 / (count - 1) as f32)));
                }
                // The trim and band sprites include overlapping transparent
                // margins. Leave the neighboring solo buttons unobstructed.
                let r = match (self.panel.spec.effect_name.as_str(), c.ordinal) {
                    (SUBSYNTH, 9 | 11 | 13) => trim_screw(c.rect),
                    (SUBSYNTH, 10 | 12 | 14) => c.rect.inset(12., 12., 12., 18.),
                    _ => c.rect,
                };
                Some((r, i, None))
            })
            .chain(self.buttons.iter().copied().filter_map(move |(r, i, step)| {
                if self.panel.spec.effect_name != SUBSYNTH {
                    return Some((r, i, step));
                }
                // Omit solo hits from the legacy API without a current bank.
                let current = values.get(i).filter(|v| v.is_finite())?;
                let band = step?;
                let active = crate::params::step_index((*current).into(), 4);
                let target = if active == (band * 3.).round() as usize { 0. } else { band };
                Some((r, i, Some(target)))
            }))
    }

    /// Horizontal travel in panel points, excluding the handle width.
    /// The two RealVerb-Pro strips advance one point per frame.
    pub fn horizontal_span(&self, x: f32, y: f32) -> Option<f32> {
        if self.panel.spec.effect_name != REALVERB {
            return None;
        }
        let e = self.panel.spec.elements.iter().find(|e| {
            e.kind == Knob && e.drag.as_deref() == Some("horizontal") && e.rect().contains(x, y)
        })?;
        Some((e.frame_count() - 1) as f32)
    }

    /// Returns host index and either a normalized step or -1 for host handling.
    /// Only Comp/Limit receives its current state here. Hosts toggle other switches
    /// using the current value at the returned index.
    pub fn hit(&self, x: f32, y: f32, limit: bool) -> Option<(i32, f32)> {
        let (_, i, step) = self.regions(&[]).find(|(r, _, _)| r.contains(x, y))?;
        let value = if self.controls[i].kind == Switch
            && matches!(self.panel.spec.effect_name.as_str(), LA2A | GRAY | SILVER)
        {
            u8::from(!limit) as f32
        } else {
            step.unwrap_or(-1.)
        };
        Some((i as i32, value))
    }

    /// Resolve a click against the same normalized host bank used for rendering.
    pub fn hit_values(&self, x: f32, y: f32, values: &[f32]) -> Option<(i32, f32)> {
        if values.len() != self.control_count() {
            return None;
        }
        if !matches!(self.panel.spec.effect_name.as_str(), SUBSYNTH | MOOG_XL) {
            return self.hit(x, y, values.get(2).is_some_and(|v| *v >= 0.5));
        }
        let (_, i, step) = self.regions(values).find(|(r, _, _)| r.contains(x, y))?;
        Some((i as i32, step.unwrap_or(-1.)))
    }

    pub fn power_hit(&self, x: f32, y: f32) -> Option<f32> {
        self.power.as_ref()?.hit(x, y)
    }

    pub fn power_rect(&self, area: Rect, powered: bool) -> Option<Rect> {
        let r = self.power.as_ref()?.rect_for(powered);
        let s = (area.w / self.bounds.w).min(area.h / self.bounds.h);
        let face = area.centered(self.bounds.w * s, self.bounds.h * s);
        Some(Rect::new(face.x + r.x * s, face.y + r.y * s, r.w * s, r.h * s))
    }

    pub fn render(&self, values: &[f32], active: i32) -> ImageData {
        self.render_power(values, active, true)
    }

    pub fn render_power(&self, values: &[f32], active: i32, powered: bool) -> ImageData {
        let mut layers = Vec::with_capacity(self.controls.len() + 2);
        let mut params = MockParams::from_spec(&self.panel.spec);
        if let Some(power) = &self.power {
            power.set(&mut params, powered);
        }
        for (control, &v) in self.controls.iter().zip(values) {
            params.set(control.ordinal, clamp01(v.into()));
        }
        let mut ui = Ui::new(&self.assets);
        self.panel.build(&mut ui, self.bounds, &params);
        let scale = Transform::from_scale(2., 2.);
        let amp = self.panel.spec.effect_name == AMPEG;
        for cmd in &ui.list.items {
            let Draw::Image { key, dst, frame, .. } = cmd else { continue };
            if !(matches!(self.panel.spec.effect_name.as_str(), INFLATOR | ENVOLUTION) && frame.is_none())
                && dynamic_layer(&self.panel.spec, &self.controls, *dst)
                && let Some(img) = self.assets.images.get(key)
            {
                layers.push(Sprite::new(img, *dst, *frame));
            }
        }
        if let Some(power) = &self.power {
            layers.extend(power.sprites(powered));
        }
        let mut out = match &self.off_plate {
            Some((plate, cache)) if !powered => cache.render(plate, layers, scale),
            _ => self.cache.render(&self.base, layers, scale),
        };
        match self.panel.spec.effect_name.as_str() {
            ENVOLUTION | INFLATOR => oxford::paint(&mut out, &self.panel.spec, &params, &ui),
            REALVERB => realverb::paint(&mut out, &self.panel.spec, &params, powered),
            _ => {}
        }
        if amp {
            let labels = self.panel.spec.step_labels(4).unwrap();
            let chain = svg_text(&labels[crate::params::step_index(params.value(4).unwrap(), labels.len())]);
            let input = params.value(2).unwrap() * 100.;
            let soak = params.value(3).unwrap() * 100.;
            let layer = format!(
                r##"<svg xmlns="http://www.w3.org/2000/svg" width="940" height="458" font-family="sans-serif" font-size="12" fill="#70d0ff">
                <text x="620" y="354">{chain}</text>
                <g text-anchor="middle" font-size="9" fill="#ebebeb">
                <text x="480" y="395">{input:.0}%</text><text x="553" y="395">{soak:.0}%</text></g></svg>"##
            );
            if let Ok(tree) = resvg::usvg::Tree::from_str(&layer, &crate::artwork::fonts()) {
                resvg::render(&tree, scale, &mut out.as_mut());
            }
        }
        if self.panel.spec.effect_name == CS1 {
            let mut shade = Paint::default();
            shade.set_color_rgba8(7, 14, 20, 102);
            let mut plate = PathBuilder::new();
            plate.push_rect(tiny_skia::Rect::from_xywh(0., 0., self.bounds.w, self.bounds.h).unwrap());
            for control in &self.controls {
                let (x, y, radius) = delay_dial(control);
                plate.push_circle(x, y, radius);
            }
            if let Some(path) = plate.finish() {
                out.fill_path(&path, &shade, tiny_skia::FillRule::EvenOdd, scale, None);
            }
        }
        for (i, control) in self.controls.iter().enumerate() {
            if active != i as i32 {
                continue;
            }
            let r = control.rect;
            let (x, y) = r.center();
            let mut paint = Paint::default();
            paint.set_color(Color::WHITE);
            // The sprite bounds include shadows and sometimes the printed
            // scale. Keep focus outlines inside the surrounding labels.
            let path = if self.panel.spec.effect_name == SUBSYNTH && control.kind == Filmstrip {
                continue;
            } else if self.panel.spec.effect_name == SUBSYNTH && matches!(control.ordinal, 9 | 11 | 13) {
                let (x, y) = trim_screw(r).center();
                PathBuilder::from_circle(x, y, 9.)
            } else if amp && control.kind == Zone {
                continue;
            } else if amp && control.ordinal == 0 {
                tiny_skia::Rect::from_xywh(r.x + 7., r.y + 11., r.w - 14., r.h - 14.).map(PathBuilder::from_rect)
            } else if amp && matches!(control.ordinal, 2 | 3) {
                PathBuilder::from_circle(x - 1., y + 2., 21.)
            } else if self.panel.spec.effect_name == CS1 {
                let (x, y, radius) = delay_dial(control);
                PathBuilder::from_circle(x, y, radius)
            } else if self.panel.spec.effect_name == RAW && control.kind == Knob {
                if i == 3 { PathBuilder::from_circle(x, y, 20.) } else { PathBuilder::from_circle(x - 3., y - 8., 31.) }
            } else if matches!(self.panel.spec.effect_name.as_str(), REALVERB | INFLATOR)
                || (self.panel.spec.effect_name == ENVOLUTION && control.ordinal == 26)
                || (self.panel.spec.effect_name == MOOG_XL && control.kind == Zone)
            {
                tiny_skia::Rect::from_xywh(r.x - 1., r.y - 1., r.w + 2., r.h + 2.).map(PathBuilder::from_rect)
            } else if control.kind == Menu {
                tiny_skia::Rect::from_xywh(r.x - 3., r.y - 2., r.w + 6., r.h + 4.).map(PathBuilder::from_rect)
            } else if control.kind == Switch
                && matches!(
                    self.panel.spec.effect_name.as_str(),
                    MAAG | HELIOS | AMPEG | RAW | UA610B | SUBSYNTH | MOOG | MOOG_SE | MOOG_XL | ENVOLUTION | INFLATOR
                )
            {
                let b = match self.panel.spec.effect_name.as_str() {
                    UA610B => r.inset(4., 18., 4., 18.),
                    SUBSYNTH => r,
                    _ => r.inset(3., 3., 3., 3.),
                };
                tiny_skia::Rect::from_xywh(b.x, b.y, b.w, b.h).map(PathBuilder::from_rect)
            } else if control.kind == Filmstrip {
                let b = r.inset(9., 9., 9., 9.);
                tiny_skia::Rect::from_xywh(b.x, b.y, b.w, b.h).map(PathBuilder::from_rect)
            } else {
                let radius = if matches!(self.panel.spec.effect_name.as_str(), REVA | AE | SE | LN) && i < 2 {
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
        for &(r, i, _) in &self.buttons {
            if active != i as i32 {
                continue;
            }
            if amp || matches!(self.panel.spec.effect_name.as_str(), RAW | SUBSYNTH) {
                let mut paint = Paint::default();
                paint.set_color(Color::WHITE);
                let (x, y, radius) = if amp {
                    (r.x + 22., r.y + 12., 13.)
                } else if self.panel.spec.effect_name == SUBSYNTH {
                    (r.x + 11.5, r.y + 13., 10.)
                } else {
                    (r.x + 29., r.y + 30., 26.)
                };
                if let Some(path) = PathBuilder::from_circle(x, y, radius) {
                    out.stroke_path(&path, &paint, &Stroke { width: 2., ..Default::default() }, scale, None);
                }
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
        self.build_with_steps_power(ui, area, values, active, true)
    }

    pub fn build_with_steps_power(
        &self,
        ui: &mut Ui,
        area: Rect,
        values: &[f32],
        active: i32,
        powered: bool,
    ) -> Vec<(Rect, usize, Option<f32>)> {
        let s = (area.w / self.bounds.w).min(area.h / self.bounds.h);
        let face = area.centered(self.bounds.w * s, self.bounds.h * s);
        let mut hash = DefaultHasher::new();
        self.panel.spec.effect_name.hash(&mut hash);
        if self.panel.spec.effect_name == REALVERB {
            // The mono and stereo plates share all control values.
            self.panel.spec.states.as_ref().and_then(|s| s.get("channels")).map(|c| c.to_bits()).hash(&mut hash);
        }
        active.hash(&mut hash);
        powered.hash(&mut hash);
        for v in values {
            v.to_bits().hash(&mut hash);
        }
        if let Some(key) = self.raster.put(&ui.assets.images, hash.finish(), || self.render_power(values, active, powered)) {
            ui.image(&key, face, None, None, 1.);
        }
        self.regions(values)
            .map(|(r, i, step)| {
                let step = if self.controls[i].kind == Switch && step.is_none() {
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
            assert!(host_bank(name).is_some());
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
        assert_bank_panels(&lib, &["eqp", "eqpst", "maag", "maagst", "helios", "heliosst", "pultecpro", "pultecprost"]);
    }

    #[test]
    fn moog_keys_and_host_order() {
        for (mono, stereo, name) in [("moog", "moogst", MOOG), ("moogse", "moogsest", MOOG_SE)] {
            assert_eq!(title(mono), Some(name));
            assert_eq!(title(stereo), Some(name));
            assert_eq!(title(name), None);
            let ordinals = [3, 4, 5, 7, 0, 15, 17, 1, 2, 8, 9, 10, 13, 6, 12, 20];
            let count = if name == MOOG { 16 } else { 15 };
            assert_eq!(host_bank(name).unwrap().ordinals, &ordinals[..count]);
        }
        assert_eq!(title("moogstst"), None);
    }

    #[test]
    #[ignore = "requires local Moog specs and generated artwork"]
    fn installed_moog_panels_bind_only_host_controls_at_both_scales() {
        let lib = PluginSpecLibrary::locate().unwrap();
        assert_bank_panels(&lib, &["moog", "moogst", "moogse", "moogsest"]);
        for effect in [MOOG, MOOG_SE] {
            let mut original = lib.spec_for_effect(effect).unwrap();
            let spec = Arc::make_mut(&mut original);
            let cutoff = spec.elements.iter().position(|e| e.param == Some(3)).unwrap();
            spec.elements[cutoff].reverse = Some(true);
            assert!(bindings(spec, effect).is_none());
            spec.elements[cutoff].reverse = None;
            let wave = spec.parameters.iter_mut().find(|p| p.index == 12).unwrap();
            wave.steps.as_mut().unwrap().swap(2, 3);
            assert!(bindings(spec, effect).is_none());
        }
    }

    fn assert_bank_panels(lib: &PluginSpecLibrary, keys: &[&str]) {
        let cache = assets(lib);
        for &key in keys {
            let panel = CatalogPanel::load(lib, key).expect(key);
            let bank = host_bank(title(key).unwrap()).unwrap();
            assert_eq!(panel.controls.iter().map(|c| c.ordinal).collect::<Vec<_>>(), bank.ordinals);
            if matches!(bank.title.as_str(), MOOG | MOOG_SE) {
                assert!(panel.panel.spec.elements.iter().all(|e| matches!(e.kind, Knob | Switch | Zone)));
                for x in [301., 340., 379., 418.] {
                    assert_eq!(panel.hit(x, 192., false), None);
                }
            }
            let (w, h) = panel.size();
            let area = Rect::new(31., 13., w as f32 / 2., h as f32 / 2.);
            let mut ui = Ui::new(&cache);
            let n = bank.labels.len();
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
                let binary = bank.maxima[i] == 1;
                assert_eq!(step, binary.then_some(1.));
                assert_eq!(high[i].2, binary.then_some(0.));
                if key.ends_with("st") {
                    continue;
                }
                assert_frames(&panel, key, i);
            }
            for e in &panel.panel.spec.elements {
                if e.param.is_some_and(|k| !bank.ordinals.contains(&k)) {
                    let (x, y) = e.rect().center();
                    assert_eq!(panel.hit(x, y, false), None, "{key} {}", e.id);
                }
            }
        }
    }

    fn assert_frames(panel: &CatalogPanel, key: &str, i: usize) {
        let bank = host_bank(title(key).unwrap()).unwrap();
        let n = bank.labels.len();
        let (w, h) = panel.size();
        let mut frames = std::collections::HashSet::new();
        let last = bank.steps[i].len().max(2) - 1;
        for step in 0..=last {
            let mut values = vec![0.; n];
            values[i] = step as f32 / last as f32;
            let image = panel.render(&values, -1);
            assert_eq!((image.width, image.height), (w * 2, h * 2));
            let mut hash = DefaultHasher::new();
            let rect = if key == "ampeg" && i == 3 { Rect::new(122., 105., 25., 25.) } else { panel.controls[i].rect };
            for row in (rect.y * 2.) as usize..(rect.max_y() * 2.) as usize {
                let p = (row * image.width as usize + (2. * rect.x) as usize) * 4;
                image.rgba[p..p + (8. * rect.w) as usize].hash(&mut hash);
            }
            frames.insert(hash.finish());
        }
        assert_eq!(frames.len(), last + 1, "{key} {}", bank.labels[i]);
    }

    #[test]
    fn preamp_and_subsynth_require_exact_keys_and_host_order() {
        for (key, name) in [("ua610b", UA610B), ("subsynth", SUBSYNTH)] {
            assert_eq!(title(key), Some(name));
            assert_eq!(title(&format!("{key}st")), Some(name));
            assert_eq!(title(name), None);
            assert_eq!(title(&format!("{key}mono")), None);
        }
        assert_eq!(host_bank(UA610B).unwrap().ordinals, [2, 5, 7, 3, 9]);
        assert_eq!(
            host_bank(SUBSYNTH).unwrap().ordinals,
            [5, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22]
        );
    }

    fn check_imported_face(key: &str, inactive: &[(f32, f32)]) {
        let lib = PluginSpecLibrary::locate().unwrap();
        let cache = assets(&lib);
        let name = title(key).unwrap();
        let bank = host_bank(name).unwrap();
        let n = bank.labels.len();
        let panel = CatalogPanel::load(&lib, key).expect(key);
        assert_eq!(panel.control_count(), n);
        assert_eq!(CatalogPanel::load(&lib, &format!("{key}st")).unwrap().size(), panel.size());
        let (w, h) = panel.size();
        let area = Rect::new(13., 31., w as f32 / 2., h as f32 / 2.);
        let mut ui = Ui::new(&cache);
        for mode in 0..4 {
            let values = vec![mode as f32 / 3.; n];
            let hits = panel.build_with_steps(&mut ui, area, &values, -1);
            assert!(ui.hits.is_empty());
            assert_eq!(hits.len(), n + if name == SUBSYNTH { 2 } else { 0 });
            for (r, i, step) in hits {
                let (x, y) = r.center();
                let (x, y) = ((x - area.x) * 2., (y - area.y) * 2.);
                let expected = if name == SUBSYNTH && bank.ordinals[i] == 15 {
                    assert_eq!(panel.hit(x, y, false), None);
                    let band = SOLO.iter().position(|b| b.contains(x, y)).unwrap() + 1;
                    Some(if band == mode { 0. } else { band as f32 / 3. })
                } else {
                    (bank.maxima[i] == 1).then_some(if mode < 2 { 1. } else { 0. })
                };
                assert_eq!(step, expected);
                let native = if bank.maxima[i] == 1 { -1. } else { expected.unwrap_or(-1.) };
                assert_eq!(panel.hit_values(x, y, &values), Some((i as i32, native)));
                assert_eq!(panel.hit_values(x, y, &[]), None);
            }
            for &(x, y) in inactive {
                assert_eq!(panel.hit_values(x, y, &values), None);
            }
        }
        if name == SUBSYNTH {
            for (i, x, y) in [(2, 212.5, 377.5), (4, 325.5, 376.5), (6, 268.5, 265.5)] {
                assert_eq!(panel.hit(x, y, false), Some((i, -1.)));
            }
        }
        for (i, c) in panel.controls.iter().enumerate() {
            assert_eq!(c.ordinal, bank.ordinals[i]);
            assert_frames(&panel, key, i);
        }
        let mut spec = (*lib.spec_for_effect(name).unwrap()).clone();
        backing_plate(&mut spec, name).unwrap();
        if name == SUBSYNTH {
            let switch = spec.elements.iter_mut().find(|e| e.id == "solomode-switch").unwrap();
            switch.action.as_mut().unwrap().table.as_mut().unwrap()[0].value = 1.;
        } else {
            spec.parameters.iter_mut().find(|p| p.name == "Polarity").unwrap().steps.as_mut().unwrap().reverse();
        }
        assert!(bindings(&spec, name).is_none());
    }

    #[test]
    #[ignore = "requires local UA 610-B spec and generated artwork"]
    fn installed_ua610b_exposes_only_verified_controls() {
        check_imported_face("ua610b", &[(107., 173.), (177., 173.), (105., 337.), (142., 337.), (142., 466.)]);
    }

    #[test]
    #[ignore = "requires local bx_subsynth spec and generated artwork"]
    fn installed_subsynth_resolves_solo_and_trims() {
        check_imported_face(
            "subsynth",
            &[
                (84., 71.),
                (47., 152.),
                (123., 152.),
                (47., 364.),
                (123., 364.),
                (241., 397.),
                (354., 397.),
                (298., 287.),
            ],
        );
    }

    #[test]
    fn cs1_requires_exact_keys_and_delay_bank() {
        assert_eq!(title("cs1"), Some(CS1));
        assert_eq!(title("cs1st"), Some(CS1));
        assert_eq!(title(CS1), None);
        assert_eq!(title("cs1stst"), None);
        assert_eq!(host_bank(CS1).unwrap().ordinals, [37, 41, 32, 33]);
    }

    #[test]
    #[ignore = "requires local CS-1 spec and generated artwork"]
    fn installed_cs1_exposes_only_delay_bank() {
        let lib = PluginSpecLibrary::locate().unwrap();
        let cache = assets(&lib);
        for key in ["cs1", "cs1st"] {
            let panel = CatalogPanel::load(&lib, key).expect(key);
            assert_eq!(panel.size(), (540, 162));
            assert_eq!(panel.control_count(), 4);
            let area = Rect::new(12., 13., 270., 81.);
            let mut ui = Ui::new(&cache);
            let hits = panel.build_with_steps(&mut ui, area, &[0.5; 4], -1);
            assert!(ui.hits.is_empty());
            assert_eq!(hits.len(), 4);
            for (i, (x, y)) in [(196., 123.), (463.5, 107.5), (250., 40.5), (306., 40.5)].into_iter().enumerate() {
                assert_eq!(panel.hit(x, y, false), Some((i as i32, -1.)));
                assert_eq!(hits[i].0.center(), (area.x + x / 2., area.y + y / 2.));
                assert_eq!((hits[i].1, hits[i].2), (i, None));
                assert_frames(&panel, key, i);
            }
            for e in &lib.spec_for_effect(CS1).unwrap().elements {
                if !e.param.is_some_and(|p| [37, 41, 32, 33].contains(&p)) {
                    let (x, y) = e.rect().center();
                    assert_eq!(panel.hit(x, y - 320., false), None, "{}", e.id);
                }
            }
        }
    }

    #[test]
    fn pedal_and_amp_require_exact_keys() {
        for (key, name) in [("raw", RAW), ("ampeg", AMPEG)] {
            assert_eq!(title(key), Some(name));
            assert_eq!(title(&format!("{key}st")), Some(name));
            assert_eq!(title(&format!("{key}mono")), None);
            assert_eq!(title(name), None);
        }
        assert_eq!(host_bank(RAW).unwrap().ordinals, [0, 1, 2, 3, 4]);
        assert_eq!(host_bank(AMPEG).unwrap().ordinals, [2, 3, 4, 5, 6, 7, 8, 9, 10, 0]);
    }

    #[test]
    #[ignore = "requires local Raw and Ampeg specs and generated artwork"]
    fn installed_pedal_and_amp_expose_only_host_controls() {
        let lib = PluginSpecLibrary::locate().unwrap();
        let cache = assets(&lib);
        for key in ["raw", "ampeg"] {
            let panel = CatalogPanel::load(&lib, key).expect(key);
            let bank = host_bank(title(key).unwrap()).unwrap();
            let n = bank.labels.len();
            assert_eq!(panel.control_count(), n);
            let (w, h) = panel.size();
            let mut ui = Ui::new(&cache);
            let area = Rect::new(13., 31., w as f32 / 2., h as f32 / 2.);
            for v in [0., 1.] {
                let hits = panel.build_with_steps(&mut ui, area, &vec![v; n], -1);
                assert!(ui.hits.is_empty());
                assert_eq!(hits.len(), n + 1);
                for (r, i, target) in hits {
                    let (x, y) = r.center();
                    let x = (x - area.x) * 2.;
                    let y = (y - area.y) * 2.;
                    let jack = key == "ampeg" && i == 3;
                    let step = if jack { Some(if y < 128. { 1. } else { 0. }) } else { None };
                    assert_eq!(panel.hit(x, y, false), Some((i as i32, step.unwrap_or(-1.))));
                    assert_eq!(target, step.or_else(|| (bank.maxima[i] == 1).then_some(1. - v)));
                }
            }
            for (i, c) in panel.controls.iter().enumerate() {
                assert_eq!(c.ordinal, bank.ordinals[i]);
                assert_frames(&panel, key, i);
            }
            if key == "ampeg" {
                assert_eq!(panel.hit(156., 108., false), Some((3, 1.)));
                assert_eq!(panel.hit(150., 148., false), Some((3, 0.)));
                assert_eq!(panel.hit(790., 130., false), Some((9, -1.)));
                for (x, y) in [(12., 12.), (310., 134.), (615., 372.), (644., 372.), (280., 364.)] {
                    assert_eq!(panel.hit(x, y, false), None);
                }
            } else {
                assert_eq!(panel.hit(260., 290., false), Some((4, -1.)));
                assert_eq!(panel.hit(480., 410., false), Some((4, -1.)));
                assert_eq!(panel.hit(260., 216., false), None);
            }
        }
        let mut spec = (*lib.spec_for_effect(AMPEG).unwrap()).clone();
        spec.elements
            .iter_mut()
            .find(|e| e.id == "bypass-switch")
            .unwrap()
            .frame_source
            .as_mut()
            .unwrap()
            .table
            .as_mut()
            .unwrap()[0]
            .frame = Some(0);
        assert!(amp_controls(&mut spec).is_none());
    }

    #[test]
    fn amplifier_chain_is_plain_svg_text() {
        assert_eq!(svg_text("01Rec"), "01Rec");
        assert_eq!(svg_text("A & B <C>"), "A &amp; B &lt;C&gt;");
    }

    fn optical_spec() -> serde_json::Value {
        let mut spec = json!({"schema":2,"effectName":LA2,"namePattern":"LA-2","background":"UA_LA-2_panel",
            "size":{"w":950,"h":263},"parameters":[],"elements":[]});
        for (i, name) in ["Peak Reduct", "Gain", "Emphasis"].iter().enumerate() {
            spec["parameters"].as_array_mut().unwrap().push(json!({"index":i,"name":name}));
            spec["elements"].as_array_mut().unwrap().push(json!({"id":name,"param":i,"kind":"knob",
                "x":i*30,"y":1,"w":20,"h":20,"sprite":"dial","frames":2}));
        }
        spec
    }

    #[test]
    fn catalog_rasters_are_private_and_released_on_close() {
        use std::fs;
        let root = std::env::temp_dir().join(format!("plugin-ui-optical-{}", std::process::id()));
        let images = root.join("Images");
        fs::create_dir_all(&images).unwrap();
        fs::write(root.join("PluginSpec_test.json"), optical_spec().to_string()).unwrap();
        let mut pixels = Pixmap::new(40, 80).unwrap();
        pixels.fill(Color::WHITE);
        pixels.save_png(images.join("dial@2x.png")).unwrap();
        let lib = PluginSpecLibrary::open_with_art(&root, &root).unwrap();
        let assets = assets(&lib);
        let mut ui = Ui::new(&assets);
        let open = |color| {
            let mut plate = Pixmap::new(1900, 526).unwrap();
            plate.fill(color);
            plate.save_png(images.join("UA_LA-2_panel@2x.png")).unwrap();
            CatalogPanel::load(&lib, "la2").unwrap()
        };
        let mut draw = |panel: &CatalogPanel| {
            panel.build_with_steps(&mut ui, OPTICAL, &[0.; 3], -1);
            let Some(Draw::Image { key, .. }) = ui.list.items.last() else { panic!("missing catalog face") };
            key.clone()
        };
        let first = open(Color::WHITE);
        let a = draw(&first);
        let revision = assets.images.runtime_revision(&a);
        assert_eq!(draw(&first), a);
        assert_eq!(assets.images.runtime_revision(&a), revision);
        let next = open(Color::BLACK);
        let b = draw(&next);
        assert_ne!(a, b);
        assert!(assets.images.get(&a).unwrap().rgba != assets.images.get(&b).unwrap().rgba);
        drop(first);
        assert_eq!(assets.images.runtime_revision(&a), 0);
        assert_ne!(assets.images.runtime_revision(&b), 0);
        drop(next);
        assert_eq!(assets.images.runtime_revision(&b), 0);
        fs::remove_dir_all(&root).unwrap();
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
        let spec = optical_spec();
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
            let Draw::Image { key, .. } = &ui.list.items[0] else { panic!("missing catalog face") };
            let idle = cache.images.get(key).unwrap();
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
