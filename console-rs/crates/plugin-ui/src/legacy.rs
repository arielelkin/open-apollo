//! Compact editor shared by Console and the hardware insert. No engine or display connection.
//! The original face, typography, dial markings and hit regions work without a UA installation.
mod artwork;

use std::fmt::Write;
use std::sync::{Arc, Weak};
use std::time::{Duration, Instant};

use houston::{ImageCache, ImageData, Rect};
use parking_lot::Mutex;
use rack::{Action, Control, ControlId, HitKind, Ui};
use resvg::usvg;
use tiny_skia::{FillRule, Paint, PathBuilder, Pixmap, Transform};

use crate::panel::DRAG_SPAN;
use crate::params::{step_index, step_value};
use crate::{GenericPanel, MeterFeed, MockParam, MockParams, ParamSource, PluginSpec, PluginSpecLibrary};

pub const SIZE: (u32, u32) = (820, 280);
pub const EFFECT: &str = "UAD UA 1176LN Legacy";
pub const DEFAULTS: [f32; 5] = [0.5, 0.625, 0.5, 0.6659851, 0.0];
const RATIOS: [&str; 5] = ["4:1", "8:1", "12:1", "20:1", "ALL"];
const NAMES: [&str; 5] = ["Input", "Output", "Attack", "Release", "Ratio"];
const CENTERS: [i32; 5] = [100, 510, 218, 324, 414];
const Y: i32 = 145;

fn regions() -> impl Iterator<Item = (Rect, u16, Option<u16>)> {
    let knobs = (0..4).map(|i| {
        let r = if i < 2 { 50. } else { 40. };
        (Rect::new(CENTERS[i] as f32 - r, Y as f32 - r, 2. * r, 2. * r), i as u16, None)
    });
    let bank = (0..5).map(|i| (Rect::new(CENTERS[4] as f32 - 29., 86. + 24. * i as f32, 58., 22.), 4, Some(i)));
    knobs.chain(bank)
}

fn transform(pixmap: &Pixmap) -> Transform {
    Transform::from_scale(pixmap.width() as f32 / SIZE.0 as f32, pixmap.height() as f32 / SIZE.1 as f32)
}

fn draw_svg(pixmap: &mut Pixmap, svg: &str, options: &usvg::Options) {
    let tree = usvg::Tree::from_str(svg, options).expect("internal vector drawing");
    resvg::render(&tree, transform(pixmap), &mut pixmap.as_mut());
}

fn overlay() -> String {
    r#"<svg xmlns="http://www.w3.org/2000/svg" width="820" height="280" font-family="DejaVu Sans, sans-serif" font-weight="bold" font-size="12" text-anchor="middle" fill="ivory">"#.to_owned()
}

fn face(options: &usvg::Options, size: (u32, u32), art: Option<&artwork::Artwork>) -> Pixmap {
    let mut surface = Pixmap::new(size.0, size.1).unwrap();
    if let Some(art) = art {
        art.background(&mut surface, options);
        return surface;
    }
    draw_svg(&mut surface, include_str!("legacy.svg"), options);
    let mut marks = overlay();
    marks.push_str(r##"<defs>
          <linearGradient id="rim" x2="0" y2="1"><stop stop-color="#f3efe3"/><stop offset=".5" stop-color="#7a8084"/><stop offset="1" stop-color="#484d50"/></linearGradient>
          <linearGradient id="dial" x2=".2" y2="1"><stop stop-color="#495056"/><stop offset=".6" stop-color="#262c32"/><stop offset="1" stop-color="#161a1f"/></linearGradient>
          <g id="knob">
            <circle cy="3" r="44" fill="#101315"/><circle r="43" fill="url(#rim)"/>
            <circle r="39" fill="#101214"/><circle r="36" fill="url(#dial)" stroke="#676c70"/>
            <circle r="28" fill="none" stroke="#181d21"/>
          </g>
        </defs>"##);

    for (i, x) in CENTERS.iter().enumerate() {
        let title = NAMES[i].to_uppercase();
        write!(marks, r#"<text x="{x}" y="73" letter-spacing="1.6">{title}</text>"#).unwrap();
        if i == 4 {
            continue;
        }
        let scale = if i < 2 { 1.0 } else { 0.7 };
        write!(marks, r##"<use href="#knob" transform="translate({x} {Y}) scale({scale})"/>"##).unwrap();
        let (low, high, dx, y) = if i < 2 { ("−∞", "0", 43, 196) } else { ("1", "7", 35, 187) };
        for (label, pos) in [(low, x - dx), (high, x + dx)] {
            write!(marks, r##"<text x="{pos}" y="{y}" fill="#c3c6c7" font-size="11">{label}</text>"##).unwrap();
        }
        let r = if i < 2 { 48 } else { 35 };
        for tick in 0..=30 {
            let angle = tick * 9 - 135;
            let len = if tick % 5 == 0 { 7 } else { 3 };
            write!(marks,r##"<path transform="translate({x} {Y}) rotate({angle})" d="M0 -{r}v-{len}" stroke="#c3c6c7" stroke-width="1.4"/>"##).unwrap();
        }
    }
    marks.push_str(r#"<text x="681" y="73" letter-spacing="1.6">GAIN REDUCTION</text>"#);
    for j in -15..=15 {
        let angle = j as f32 * 2.8;
        let len = if j % 5 == 0 { 10 } else { 5 };
        write!(marks,r##"<path transform="translate(681 216) rotate({angle})" d="M0 -105v-{len}" stroke="#563f2a" stroke-width="1.4"/>"##).unwrap();
    }
    marks.push_str("</svg>");
    draw_svg(&mut surface, &marks, options);
    surface
}

// Display interpolates the Legacy control sweep. Time controls use the unitless 1 to 7 scale.
fn readout(i: usize, v: f32) -> String {
    match i {
        0 | 1 if v == 0. => "−∞".into(),
        0 | 1 => format!("{:.2}", 48. * (v - 1.)),
        4 => RATIOS[step_index(v as f64, RATIOS.len())].into(),
        _ => format!("{:.1}", 1. + 6. * v),
    }
}

struct Controls {
    values: [f32; 5],
    active: i32,
    metering: bool,
    mode: [f32; 2],
    pixels: Pixmap,
}

pub struct LegacyPanel {
    controls: Mutex<Option<Controls>>,
    options: usvg::Options<'static>,
    base: Pixmap,
    art: Option<Box<artwork::Artwork>>,
}

impl Default for LegacyPanel {
    fn default() -> Self {
        Self::new()
    }
}

impl LegacyPanel {
    pub fn new() -> Self {
        let options = crate::artwork::fonts();
        Self { base: face(&options, SIZE, None), options, art: None, controls: Mutex::default() }
    }

    /// Raster resolution only. Control regions remain in the logical SIZE coordinate space.
    pub fn resize(&mut self, size: (u32, u32)) -> bool {
        if !(SIZE.0 / 2..=SIZE.0 * 3).contains(&size.0) || !(SIZE.1 / 2..=SIZE.1 * 3).contains(&size.1) {
            return false;
        }
        if (self.base.width(), self.base.height()) != size {
            self.base = face(&self.options, size, self.art.as_deref());
            *self.controls.get_mut() = None;
        }
        true
    }

    pub fn set_artwork(&mut self, enabled: bool) -> bool {
        let lib = if enabled && self.art.is_none() { PluginSpecLibrary::locate() } else { None };
        self.select_artwork(enabled, lib.as_ref())
    }

    fn select_artwork(&mut self, enabled: bool, lib: Option<&PluginSpecLibrary>) -> bool {
        if enabled != self.art.is_some() {
            let art = if enabled {
                let Some(art) = lib.and_then(artwork::Artwork::load) else { return false };
                Some(Box::new(art))
            } else {
                None
            };
            self.base = face(&self.options, (self.base.width(), self.base.height()), art.as_deref());
            self.art = art;
            *self.controls.get_mut() = None;
        }
        self.art.is_some()
    }

    /// Returns a parameter index and step value (-1 for a continuous knob).
    /// The imported face also returns index -2 for the separate host power switch.
    pub fn hit(&self, x: f32, y: f32) -> Option<(i32, f32)> {
        if let Some(art) = &self.art {
            return art.hit(x, y);
        }
        let (_, i, step) = regions().find(|(rect, _, _)| rect.contains(x, y))?;
        Some((i.into(), step.map_or(-1., |s| step_value(s.into(), RATIOS.len()) as f32)))
    }

    /// The needle uses the calibrated 0..1 travel. NaN means unavailable, including offline.
    pub fn render(&self, values: [f32; 5], needle: f32, active: i32) -> ImageData {
        self.render_power(values, needle, active, true)
    }

    pub fn render_power(&self, values: [f32; 5], needle: f32, active: i32, powered: bool) -> ImageData {
        self.render_mode(values, if powered { needle } else { f32::NAN }, active, [u8::from(powered) as f32; 2])
    }

    fn render_mode(&self, values: [f32; 5], needle: f32, active: i32, mode: [f32; 2]) -> ImageData {
        // On a meter-only frame, reuse the entire face and update just the needle.
        let mut controls = self.controls.lock();
        let metering = needle.is_finite();
        let mut out = match &*controls {
            Some(c) if c.values == values && c.active == active && c.metering == metering && c.mode == mode => {
                c.pixels.clone()
            }
            _ => {
                let pixels = self.draw_controls(values, active, metering, mode);
                *controls = Some(Controls { values, active, metering, mode, pixels: pixels.clone() });
                pixels
            }
        };
        if let Some(art) = &self.art {
            if metering {
                art.needle(&mut out, needle);
            }
        } else if metering {
            // The pivot is below the glass. Clip the shaft at the lower bezel
            // even at full deflection so the needle stays attached to it.
            let angle = (needle.clamp(0., 1.) * 84. - 42.).to_radians();
            let base = 681. + 20. * angle.tan();
            let mut path = PathBuilder::new();
            path.move_to(base - 1.6, 196.);
            path.line_to(681. + 116. * angle.sin(), 216. - 116. * angle.cos());
            path.line_to(base + 1.6, 196.);
            path.close();
            let mut paint = Paint::default();
            paint.set_color_rgba8(161, 49, 28, 255);
            out.fill_path(&path.finish().unwrap(), &paint, FillRule::Winding, transform(&out), None);
        }
        ImageData { width: out.width(), height: out.height(), rgba: out.take() }
    }

    fn draw_controls(&self, values: [f32; 5], active: i32, metering: bool, mode: [f32; 2]) -> Pixmap {
        let mut out = self.base.clone();
        if let Some(art) = &self.art {
            art.draw(&mut out, values, active, metering, mode, &self.options);
            return out;
        }
        let mut layer = overlay();
        for (i, &x) in CENTERS[..4].iter().enumerate() {
            let v = if values[i].is_finite() { values[i].clamp(0., 1.) } else { DEFAULTS[i] };
            let scale = if i < 2 { 1. } else { 0.7 };
            let angle = v * 270. - 135.;
            let color = if active == i as i32 { "#fff" } else { "#ffcb78" };
            // The arc follows the dial's 270° sweep, inside the engraved ticks.
            let travel = (270. * v).to_radians() * 46.;
            write!(
                layer,
                r##"<g transform="translate({x} {Y}) scale({scale})" stroke="{color}" fill="none">
                <circle r="46" transform="rotate(135)" stroke-dasharray="{travel} 300" stroke-width="2"/>
                <path transform="rotate({angle})" d="M0 -35v16" stroke-width="4" stroke-linecap="round"/></g>"##
            )
            .unwrap();
            let value = readout(i, v);
            write!(layer, r#"<text x="{x}" y="226" font-size="14" fill="{color}">{value}</text>"#).unwrap();
        }
        let selected = step_index(values[4] as f64, RATIOS.len());
        for (rect, _, step) in regions() {
            let Some(s) = step else { continue };
            let (bg, fg) = if selected == s as usize { ("#fac272", "#241e19") } else { ("#171c20", "#e3e1da") };
            let (x, y, label) = (rect.x, rect.y, RATIOS[s as usize]);
            write!(
                layer,
                r##"<rect x="{x}" y="{y}" width="58" height="22" rx="3" fill="{bg}" stroke="#090e11"/>
                <text x="414" y="{}" fill="{fg}">{label}</text>"##,
                y + 15.
            )
            .unwrap();
        }
        let status = if metering { "" } else { "NO READING" };
        write!(
            layer,
            r##"<text x="681" y="225" font-size="11" fill="#b9c3c8" letter-spacing="1.2">{status}</text></svg>"##
        )
        .unwrap();
        draw_svg(&mut out, &layer, &self.options);
        out
    }
}

/// Rack presentation for the exact Legacy effect. The generic adapter still handles all edits
/// (including gesture bracketing) and displays the engine's Meter and Power rows when present.
pub struct LegacyEditor {
    panel: LegacyPanel,
    rows: GenericPanel,
    raster: String,
    cache: Mutex<Option<Weak<ImageCache>>>,
    spec: Option<Arc<PluginSpec>>,
    reading: Option<(Instant, f32)>,
    art_roots: Option<(std::path::PathBuf, std::path::PathBuf)>,
    art_failed: bool,
}

impl LegacyEditor {
    pub fn new(target: Arc<str>, spec: Option<Arc<PluginSpec>>) -> Self {
        let raster = format!("plugin/{target}/legacy/");
        let mut rows = GenericPanel::new(target);
        rows.only = Some([5, 6].into_iter().collect());
        Self {
            panel: LegacyPanel::new(),
            rows,
            raster,
            cache: Mutex::default(),
            spec,
            reading: None,
            art_roots: None,
            art_failed: false,
        }
    }

    pub fn has_artwork(&self) -> bool {
        self.panel.art.is_some()
    }

    pub fn set_artwork(&mut self, enabled: bool) -> bool {
        self.panel.set_artwork(enabled)
    }

    pub fn power_rect(&self, face: Rect, powered: bool) -> Option<Rect> {
        let r = self.panel.art.as_ref()?.power_rect(powered)?;
        let (sx, sy) = (face.w / SIZE.0 as f32, face.h / SIZE.1 as f32);
        Some(Rect::new(face.x + sx * r.x, face.y + sy * r.y, sx * r.w, sy * r.h))
    }

    pub fn offers_artwork(&self) -> bool {
        self.art_roots.is_some() && !self.art_failed
    }

    /// The physical insert uses its host's Options menu.
    pub fn for_input(target: Arc<str>) -> Self {
        let mut editor = Self::new(target, None);
        // Only one physical strip editor is visible. Keep instance
        // generations in hit IDs, never in the GPU texture cache.
        editor.raster = "panel/input-1176/".into();
        editor.panel.set_artwork(true);
        editor
    }

    /// Enable the optional artwork toggle for a standalone editor with a local spec library.
    pub fn offer_artwork(&mut self, lib: &PluginSpecLibrary) {
        self.art_failed = !self.panel.select_artwork(true, Some(lib));
        self.art_roots = Some((lib.folder.clone(), lib.art_root.clone()));
    }

    pub fn preview() -> MockParams {
        MockParams::new(
            NAMES
                .iter()
                .enumerate()
                .map(|(i, name)| MockParam {
                    name: name.to_string(),
                    value: DEFAULTS[i] as f64,
                    steps: if i == 4 { RATIOS.map(String::from).to_vec() } else { Vec::new() },
                })
                .collect(),
        )
    }

    fn extra(&self, params: &dyn ParamSource) -> f32 {
        if self.rows.rows(params).is_empty() { 0. } else { self.rows.size(params).1 }
    }

    pub fn size(&self, params: &dyn ParamSource, scale: f32) -> (f32, f32) {
        ((SIZE.0 as f32 * scale).round(), (SIZE.1 as f32 * scale).round() + self.extra(params))
    }

    fn gr_active(params: &dyn ParamSource) -> bool {
        params.normalized(5) == Some(1.) && params.normalized(6) == Some(1.)
    }

    pub fn build(&self, ui: &mut Ui, rect: Rect, params: &dyn ParamSource, slot_power: bool) {
        let needle = self
            .reading
            .filter(|(when, _)| slot_power && when.elapsed() < Duration::from_secs(1) && Self::gr_active(params))
            .map_or(f32::NAN, |(_, n)| n);
        self.build_with_needle(ui, rect, params, slot_power, needle);
    }

    /// The physical insert owner supplies calibrated travel directly. NaN hides the needle.
    pub fn build_with_needle(
        &self,
        ui: &mut Ui,
        mut rect: Rect,
        params: &dyn ParamSource,
        slot_power: bool,
        needle: f32,
    ) {
        use std::hash::{DefaultHasher, Hash, Hasher};
        let extra = self.extra(params);
        rect.h -= extra;
        let values = std::array::from_fn(|i| params.normalized(i as u16).map_or(DEFAULTS[i], |v| v as f32));
        let powered = slot_power && params.normalized(6).unwrap_or(1.) >= 0.5;
        let mode = if powered { [params.normalized(5).unwrap_or(1.) as f32, 1.] } else { [0.; 2] };
        let needle = if powered { needle } else { f32::NAN };
        let mut hash = DefaultHasher::new();
        values.map(f32::to_bits).hash(&mut hash);
        needle.to_bits().hash(&mut hash);
        mode.map(f32::to_bits).hash(&mut hash);
        self.panel.art.is_some().hash(&mut hash);
        let images = &ui.assets.images;
        *self.cache.lock() = Some(Arc::downgrade(images));
        if let Some(key) =
            images.put_raster(&self.raster, hash.finish(), || Some(self.panel.render_mode(values, needle, -1, mode)))
        {
            ui.image(&key, rect, None, None, 1.);
        }
        let (sx, sy) = (rect.w / SIZE.0 as f32, rect.h / SIZE.1 as f32);
        let native = self.panel.art.is_none();
        let imported = self.panel.art.iter().flat_map(|art| art.regions());
        for (r, k, step) in regions().filter(|_| native).chain(imported) {
            if !params.writable(k) { continue; }
            let Some(value) = params.pending(k).or_else(|| params.normalized(k)) else { continue };
            let (control, kind) = match step {
                Some(s) if params.steps(k).len() == RATIOS.len() => (Control::PluginStep(k, s), HitKind::Tap),
                Some(_) => continue,
                None => (
                    Control::PluginParam(k),
                    HitKind::Knob { value, span: DRAG_SPAN, reset: Some(DEFAULTS[k as usize] as f64) },
                ),
            };
            let hit = Rect::new(rect.x + r.x * sx, rect.y + r.y * sy, r.w * sx, r.h * sy);
            ui.hit(hit, ControlId { strip: self.rows.target().clone(), control }, kind);
        }
        // In the generic mixer the native Meter and Power rows can each
        // show OFF independently of the insert. Restore the actual off
        // control, one action per click. Physical strips own their bypass.
        if self.art_roots.is_some() {
            let switch = if slot_power && !powered && params.steps(6) == ["Off", "On"] {
                Control::PluginStep(6, 1)
            } else if powered && params.steps(5) == ["OFF", "+4", "+8", "GR"] && step_index(mode[0] as f64, 4) == 0 {
                Control::PluginStep(5, 3)
            } else {
                Control::PluginWindow(rack::PluginWindowButton::Power)
            };
            let on = slot_power && matches!(switch, Control::PluginWindow(_));
            if !matches!(switch, Control::PluginStep(k, _) if !params.writable(k))
                && let Some(hit) = self.power_rect(rect, on)
            {
                ui.hit(hit, ControlId { strip: self.rows.target().clone(), control: switch }, HitKind::Tap);
            }
        }
        if extra > 0. {
            self.rows.build(ui, Rect::new(rect.x, rect.max_y(), rect.w, extra), params);
        }
    }

    pub fn apply(&mut self, action: &Action, params: &mut dyn ParamSource) -> bool {
        if let Action::Tap(id) = action {
            if id.strip == *self.rows.target() && id.control == Control::PluginElement(0) {
                let Some((folder, root)) = &self.art_roots else {
                    return false;
                };
                if self.panel.art.is_some() {
                    self.panel.set_artwork(false);
                } else {
                    let library = PluginSpecLibrary::open_with_art(folder, root).ok();
                    self.art_failed = !self.panel.select_artwork(true, library.as_ref());
                }
                return true;
            }
        }
        self.rows.apply(action, params)
    }

    pub fn meter_query(&self) -> Option<String> {
        let spec = self.spec.as_ref()?;
        let source = spec.meter_source("meter0")?;
        if spec.effect_name != EFFECT || source.vendor_specific_float != Some(45) || source.calibration.len() < 2 {
            return None;
        }
        MeterFeed::floats_query(spec, self.rows.target())
    }

    pub fn ingest(&mut self, query: &str, reply: &serde_json::Value, params: &dyn ParamSource) -> bool {
        let Some(spec) = &self.spec else { return false };
        if self.meter_query().as_deref() != Some(query) {
            return false;
        }
        let mut feed = MeterFeed::new();
        if let Some(body) = reply.as_str().filter(|_| Self::gr_active(params)) {
            feed.ingest_floats(spec, body, |k| params.normalized(k).unwrap_or_default());
        }
        self.reading = feed
            .raw("meter0")
            .filter(|value| value.is_finite())
            .and_then(|_| feed.target("meter0"))
            .filter(|n| n.is_finite())
            .map(|n| (Instant::now(), n as f32));
        true
    }
}

impl Drop for LegacyEditor {
    fn drop(&mut self) {
        if let Some(cache) = self.cache.lock().take().and_then(|w| w.upgrade()) {
            cache.drop_rasters(&self.raster);
        }
    }
}
