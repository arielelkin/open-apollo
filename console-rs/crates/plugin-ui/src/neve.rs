//! VST3 and extended physical inserts share the full 88RS control bank.
//! Keep the five-control face for owners reporting only EQ positions.
use crate::artwork::{Sprite, SpriteCache, assets, blit, fonts};
use crate::native_switch::NativeSwitch;
use crate::params::clamp01;
use crate::spec::{ElementKind, FrameSourceKind};
use crate::{MockParams, ParamSource, PluginPanel, PluginSpecLibrary};
use houston::{ImageData, Rect};
use rack::{Control, ControlId, Draw, Frame, HitKind, Ui};
use std::cell::{RefCell, RefMut};
use std::fmt::Write;
use std::hash::{DefaultHasher, Hash, Hasher};
use std::sync::Arc;
use tiny_skia::{Color, Paint, Pixmap, Transform};

const WIDTH: u32 = 820;
const OUT: Rect = Rect::new(661., 18., 64., 34.);
const IN: Rect = Rect::new(732., 18., 64., 34.);
const BANDS: [(&str, &str); 4] = [("LF", "147 Hz"), ("LMF", "691 Hz"), ("HMF", "2.90 kHz"), ("HF", "6.98 kHz")];

struct Binding {
    ordinal: u16,
    element: usize,
    rect: Rect,
    sprite: Arc<ImageData>,
}

fn strip_spec(lib: &PluginSpecLibrary, legacy: bool) -> Option<Arc<crate::PluginSpec>> {
    // Host order is LF to HF on both models. The modern spec numbers the
    // bands in the opposite direction and has an additional input stage.
    let (effect, width, height) = if legacy { ("UAD Neve 88RS Legacy", 450, 545) } else { ("UAD Neve 88RS", 451, 700) };
    let mut spec = lib.spec_for_effect(effect)?;
    if spec.effect_name != effect || (spec.size.w, spec.size.h) != (width as f32, height as f32) {
        return None;
    }
    // Some modern specs put optional Input Select animation strips over
    // static images of the same buttons. Only the static images are used.
    if !legacy {
        let images: Vec<_> = spec.elements.iter().filter(|e| e.kind == ElementKind::Image).map(|e| e.rect()).collect();
        Arc::make_mut(&mut spec)
            .elements
            .retain(|e| !(e.kind == ElementKind::Switch && e.param == Some(0) && images.contains(&e.rect())));
    }
    if !lib.availability(&spec).is_ready() {
        return None;
    }
    Some(spec)
}

fn placed(rect: Rect, face: Rect, size: (u32, u32)) -> Rect {
    let (sx, sy) = (face.w / size.0 as f32, face.h / size.1 as f32);
    Rect::new(face.x + rect.x * sx, face.y + rect.y * sy, rect.w * sx, rect.h * sy)
}

struct StripControl {
    ordinal: u16,
    rect: Rect,
    toggle: bool,
}

// Names in the host are expanded for readability. Check the original name
// as well as the ordinal before making any part of the strip interactive.
fn imported_name(label: &str, legacy: bool) -> &str {
    match label {
        "EQ" => "EQ Enable",
        "Gate" => "Gate Enable",
        "Gate Hysteresis" => "G/E Hyst",
        "Gate Threshold" => "G/E THR",
        "Gate -40 dB" => "G/E -40dB",
        "Gate Range" => "G/E RGE",
        "Gate Fast" => "G/E FAST",
        "Gate Release" => "G/E REL",
        "Compressor" => "L/C Enable",
        "Comp Gain" => "L/C Gain",
        "Comp Hard" => "L/C HARD",
        "Comp Threshold" => "L/C THR",
        "Comp -20 dB" => "L/C -20dB",
        "Comp Ratio" => "L/C RAT",
        "Comp Fast" => "L/C FAST",
        "Comp Release" => "L/C REL",
        "HP Filter" if legacy => "LC Enable",
        "HP Freq" if legacy => "LC Freq",
        "LP Filter" if legacy => "HC Enable",
        "LP Freq" if legacy => "HC Freq",
        "HP Filter" => "HP Enable",
        "LP Filter" => "LP Enable",
        "EQ Sidechain" => "SC-EQ",
        "EQ Pre-Dyn" => "PRE-DYN",
        "LF High Q" => "LF HI-Q",
        "HF High Q" => "HF Hi-Q",
        _ => label,
    }
}

fn strip_controls(panel: &PluginPanel, legacy: bool) -> Option<Vec<StripControl>> {
    #[derive(serde::Deserialize, PartialEq)]
    struct Bank {
        title: String,
        ordinals: Vec<u16>,
        maxima: Vec<u32>,
        labels: Vec<String>,
    }
    let catalog: serde_json::Value = serde_json::from_str(include_str!("../../../../vst3/classics.json")).ok()?;
    let (mono, stereo) = if legacy { ("neve88legacy", "neve88legst") } else { ("neve88", "neve88st") };
    let bank: Bank = serde_json::from_value(catalog[mono].clone()).ok()?;
    let spec = &panel.spec;
    let count = if legacy { 38 } else { 39 };
    if bank != serde_json::from_value::<Bank>(catalog[stereo].clone()).ok()?
        || bank.title != spec.effect_name
        || [bank.ordinals.len(), bank.labels.len(), bank.maxima.len()] != [count; 3]
    {
        return None;
    }
    let mut controls = Vec::with_capacity(count);
    let params = MockParams::from_spec(spec);
    for (i, &ordinal) in bank.ordinals.iter().enumerate() {
        let p = spec.parameter(ordinal)?;
        if p.name != imported_name(&bank.labels[i], legacy)
            || p.name == "Power"
            || bank.ordinals[..i].contains(&ordinal)
        {
            return None;
        }
        let kind = match (bank.maxima[i], p.name.as_str()) {
            (1, _) => ElementKind::Switch,
            (32768, "Level") => ElementKind::Zone,
            (32768, _) => ElementKind::Knob,
            _ => return None,
        };
        let toggle = kind == ElementKind::Switch;
        if toggle {
            let steps = if p.name == "Phase" { ["Normal", "Inverted"] } else { ["Off", "On"] };
            if panel.step_labels(ordinal, &params) != steps || panel.steps(ordinal, &params) != 2 {
                return None;
            }
        }
        // Alternate knob strips have identical geometry and complementary visibility.
        let mut elements = spec.elements.iter().filter(|e| e.param == Some(ordinal));
        let rect = elements.clone().next()?.rect();
        if !(rect.x >= 0.
            && rect.y >= 0.
            && rect.w > 0.
            && rect.h > 0.
            && rect.max_x() <= spec.size.w
            && rect.max_y() <= spec.size.h)
            || elements.any(|e| {
                e.kind != kind
                    || e.rect() != rect
                    || match kind {
                        ElementKind::Zone => e.gesture.as_deref() != Some("drag"),
                        _ => e.frame_count() < 2,
                    }
            })
        {
            return None;
        }
        controls.push(StripControl { ordinal, rect, toggle });
    }
    Some(controls)
}

pub struct NeveStripPanel {
    panel: RefCell<PluginPanel>,
    legacy: bool,
    library: PluginSpecLibrary,
    controls: Vec<StripControl>,
    power: Option<NativeSwitch>,
}

impl NeveStripPanel {
    pub fn locate(legacy: bool) -> Option<Self> {
        let library = PluginSpecLibrary::locate()?;
        let spec = strip_spec(&library, legacy)?;
        let panel = PluginPanel::new(spec, &library, "88rs");
        let controls = strip_controls(&panel, legacy)?;
        let power = NativeSwitch::load(&panel, &library, &assets(&library));
        Some(Self { panel: RefCell::new(panel), legacy, library, controls, power })
    }

    pub fn size(&self) -> (u32, u32) {
        let (w, h) = self.panel.borrow().size();
        (w as u32, h as u32)
    }

    fn face(&self, area: Rect) -> Rect {
        let (w, h) = self.panel.borrow().size();
        let scale = (area.w / w).min(area.h / h);
        area.centered(w * scale, h * scale)
    }

    pub fn power_rect(&self, area: Rect) -> Option<Rect> {
        Some(placed(self.power.as_ref()?.rect(), self.face(area), self.size()))
    }

    pub fn build(&self, ui: &mut Ui, area: Rect, values: &[(u16, f64)]) -> Option<Vec<(Rect, usize)>> {
        self.build_power(ui, area, values, true)
    }

    /// Keep Console's native GPU images, discarding the vendor's raw actions.
    pub fn build_power(
        &self,
        ui: &mut Ui,
        area: Rect,
        values: &[(u16, f64)],
        powered: bool,
    ) -> Option<Vec<(Rect, usize)>> {
        self.build_meter(ui, area, values, powered, 0)
    }

    // Both renderers use the same calibrated frames from the lease owner.
    // Always replace every needle, including on loss of sync or bypass.
    fn metered(&self, powered: bool, packet: u32) -> RefMut<'_, PluginPanel> {
        let mut panel = self.panel.borrow_mut();
        let [comp, gate, output, lamp] = if powered { meter_frames(packet, self.legacy) } else { [0; 4] };
        let frames: &[(&str, u32, u32)] = if self.legacy {
            &[("meter0", comp, 27), ("meter1", gate, 27)]
        } else {
            &[("meter0", lamp, 1), ("meter1", comp, 27), ("meter2", gate, 27), ("meter3", output, 27)]
        };
        for &(name, index, last) in frames {
            panel.meters.set_needle(name, f64::from(index) / f64::from(last));
        }
        panel
    }

    pub fn build_meter(
        &self,
        ui: &mut Ui,
        area: Rect,
        values: &[(u16, f64)],
        powered: bool,
        packet: u32,
    ) -> Option<Vec<(Rect, usize)>> {
        let face = self.face(area);
        let panel = self.metered(powered, packet);
        let mut params = MockParams::from_spec(&panel.spec);
        for &(ordinal, value) in values {
            if !self.controls.iter().any(|c| c.ordinal == ordinal) {
                return None;
            }
            params.set(ordinal, value);
        }
        if let Some(power) = &self.power {
            power.set(&mut params, powered);
        }
        self.library.attach(&ui.assets.images);
        let start = ui.hits.len();
        panel.build(ui, face, &params);
        let mut regions = Vec::new();
        for hit in ui.hits.split_off(start) {
            let ordinal = match hit.id.control {
                Control::PluginParam(k) => Some(k),
                Control::PluginElement(i) => {
                    let Some(e) = panel.spec.elements.get(i as usize) else { continue };
                    if self.power.as_ref().is_some_and(|power| power.owns(e.rect())) {
                        continue;
                    }
                    e.param
                }
                _ => None,
            };
            if let Some(i) = values.iter().position(|&(k, _)| Some(k) == ordinal) {
                regions.push((hit.rect, i));
            } else {
                ui.fill(hit.rect, houston::Rgba::rgb8(7, 14, 20).with_alpha(0.55));
            }
        }
        Some(regions)
    }
}

// A one-based frame packet fits the original 0..65536 control reply.
// Each 28-frame strip has five bits. Only the modern face has an output
// strip and a two-frame lamp. Zero and noNeedle both clear the display.
/// Calibrated compressor, gate, output (0–27) and lamp (0–1) frames.
/// Unavailable or malformed packets reset all four indicators.
pub fn meter_frames(packet: u32, legacy: bool) -> [u32; 4] {
    let bits = packet.wrapping_sub(1);
    let frames = [bits & 31, (bits >> 5) & 31, (bits >> 10) & 31, bits >> 15];
    if frames[3] > 1 || frames[..3].iter().any(|&v| v > 27) || (legacy && bits >= 1024) {
        return [0; 4];
    }
    frames
}

pub struct NevePanel {
    panel: PluginPanel,
    power: Option<NativeSwitch>,
    bindings: [Binding; 5],
    base: Pixmap,
}

impl NevePanel {
    pub fn locate(legacy: bool) -> Option<Self> {
        Self::load(&PluginSpecLibrary::locate()?, legacy)
    }

    /// Load from an explicit library, with the same checks as installation discovery.
    pub fn load(lib: &PluginSpecLibrary, legacy: bool) -> Option<Self> {
        let spec = strip_spec(lib, legacy)?;
        let (width, height) = (spec.size.w as u32, spec.size.h as u32);
        let ordinals = if legacy { [16, 20, 23, 26, 15] } else { [37, 34, 31, 27, 26] };
        let assets = assets(lib);
        let image = |name: &str| assets.images.get(&lib.sprite_key(name)?);
        let background = image(spec.background.as_ref()?)?;
        if (background.width, background.height) != (width * 2, height * 2) {
            return None;
        }
        let mut controls = Vec::with_capacity(5);
        for (i, ordinal) in ordinals.into_iter().enumerate() {
            let param = spec.parameter(ordinal)?;
            let (kind, name) = if i == 4 {
                (ElementKind::Switch, "EQ Enable".to_owned())
            } else {
                (ElementKind::Knob, format!("{} Gain", BANDS[i].0))
            };
            if param.name != name {
                return None;
            }
            let element = spec.elements.iter().position(|e| e.param == Some(ordinal) && e.kind == kind)?;
            let el = &spec.elements[element];
            let rect = el.rect();
            let sprite = image(el.sprite.as_ref()?)?;
            if rect.x < 0.
                || rect.y < 0.
                || rect.max_x() > spec.size.w
                || rect.max_y() > spec.size.h
                || el.frame_count() < 2
                || sprite.width != (rect.w * 2.) as u32
                || sprite.height != ((rect.h * 2.) as u32).checked_mul(el.frame_count())?
            {
                return None;
            }
            controls.push(Binding { ordinal, element, rect, sprite });
        }
        let panel = PluginPanel::new(spec, lib, "88rs");
        let params = MockParams::from_spec(&panel.spec);
        let power = NativeSwitch::load(&panel, lib, &assets);
        if params.steps(ordinals[4]) != ["Off", "On"] {
            return None;
        }
        // Flatten the fixed controls once. PluginPanel resolves visibility,
        // frame tables and the fader position. Never forward its raw actions.
        let bounds = Rect::new(0., 0., width as f32, height as f32);
        let mut ui = Ui::new(&assets);
        panel.build(&mut ui, bounds, &params);
        let mut base = Pixmap::new(WIDTH * 2, height * 2)?;
        base.fill(Color::from_rgba8(25, 32, 38, 255));
        let scale = Transform::from_scale(2., 2.);
        let mut clip = None;
        for cmd in ui.list.items {
            if let Draw::Clip(rect) = cmd {
                clip = rect;
            }
            let Draw::Image { key, mut dst, mut frame, .. } = cmd else { continue };
            if key.starts_with("runtime:")
                || controls.iter().any(|b| b.rect == dst)
                || power.as_ref().is_some_and(|p| p.owns(dst))
            {
                continue;
            }
            let sprite = assets.images.get(&key)?;
            if dst.w <= 0. || dst.h <= 0. || dst.w > bounds.w || dst.h > bounds.h {
                return None;
            }
            // Static input buttons use the first cell of a clipped image.
            if let Some(r) = clip
                && r != bounds
                && frame.is_none()
            {
                dst = r;
                frame = Some(Frame { index: 0, height: (r.h * 2.) as u32 });
            }
            blit(&mut base, &sprite, dst, frame, scale);
        }
        let mut shade = Paint::default();
        shade.set_color_rgba8(7, 14, 20, 116);
        base.fill_rect(tiny_skia::Rect::from_xywh(0., 0., bounds.w, bounds.h)?, &shade, scale, None);
        Some(Self { panel, power, bindings: controls.try_into().ok()?, base })
    }

    /// Logical points. The raster uses two pixels per point.
    pub fn size(&self) -> (u32, u32) {
        (WIDTH, self.base.height() / 2)
    }

    fn regions(&self, enabled: bool) -> impl Iterator<Item = (Rect, u16, Option<u16>)> + '_ {
        self.bindings[..4].iter().enumerate().map(|(i, b)| (b.rect, i as u16, None)).chain([
            // As on the full strip, list the artwork hit first. Keyboard
            // navigation prefers the last (named) hit for each action.
            (self.bindings[4].rect, 4, Some(u16::from(!enabled))),
            (OUT, 4, Some(0)),
            (IN, 4, Some(1)),
        ])
    }

    /// Same five host parameters, regardless of edition or vendor ordinals.
    pub fn hit(&self, x: f32, y: f32, enabled: bool) -> Option<(i32, f32)> {
        self.regions(enabled).find(|(r, _, _)| r.contains(x, y)).map(|(_, i, s)| (i.into(), s.map_or(-1., f32::from)))
    }

    pub fn build(&self, ui: &mut Ui, face: Rect, target: &Arc<str>, values: [f32; 5], active: i32) {
        self.build_power(ui, face, target, values, active, true);
    }

    pub fn power_rect(&self, face: Rect) -> Option<Rect> {
        Some(placed(self.power.as_ref()?.rect(), face, self.size()))
    }

    pub fn build_power(
        &self,
        ui: &mut Ui,
        face: Rect,
        target: &Arc<str>,
        values: [f32; 5],
        active: i32,
        powered: bool,
    ) {
        let mut hash = DefaultHasher::new();
        powered.hash(&mut hash);
        self.panel.spec.effect_name.hash(&mut hash);
        values.map(f32::to_bits).hash(&mut hash);
        active.hash(&mut hash);
        // Only one physical input editor is visible at a time.
        if let Some(key) = ui
            .assets
            .images
            .put_raster("panel/88rs/art", hash.finish(), || Some(self.render_power(values, active, powered)))
        {
            ui.image(&key, face, None, None, 1.);
        }

        for (r, k, step) in self.regions(values[4] >= 0.5) {
            let (control, kind) = match step {
                Some(step) => (Control::PluginStep(k, step), HitKind::Tap),
                None => (
                    Control::PluginParam(k),
                    HitKind::Knob { value: values[k as usize].into(), span: 300., reset: Some(0.5) },
                ),
            };
            let hit = placed(r, face, self.size());
            ui.hit(hit, ControlId { strip: target.clone(), control }, kind);
        }
    }

    pub fn render(&self, values: [f32; 5], active: i32) -> ImageData {
        self.render_power(values, active, true)
    }

    fn render_power(&self, values: [f32; 5], active: i32, powered: bool) -> ImageData {
        let mut out = self.base.clone();
        let scale = Transform::from_scale(2., 2.);
        let mut params = MockParams::from_spec(&self.panel.spec);
        if let Some(power) = &self.power {
            power.draw(&mut out, powered, scale);
        }
        let values = values.map(|v| clamp01(v as f64));
        let title = self.panel.spec.effect_name.trim_start_matches("UAD ");
        let mut layer = format!(
            r##"<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{}" font-family="DejaVu Sans, sans-serif" font-weight="bold" fill="#eef1f1">
            <text x="475" y="41" font-size="17">{title}</text>
            <text x="475" y="74" font-size="14" fill="#b9c5cc">Highlighted controls are editable</text>"##,
            self.size().1
        );
        for (i, b) in self.bindings.iter().enumerate() {
            params.set(b.ordinal, values[i]);
            let (index, n) = self.panel.display_frame(b.element, &params);
            let frame = Frame { index, height: b.sprite.height / n };
            blit(&mut out, &b.sprite, b.rect, Some(frame), scale);
            let (x, y) = b.rect.center();
            let color = if active == i as i32 { "#ffffff" } else { "#ffca78" };
            if i == 4 {
                let r = b.rect.inset(-2., -2., -2., -2.);
                write!(
                    layer,
                    r#"<rect x="{}" y="{}" width="{}" height="{}" rx="4" fill="none" stroke="{color}" stroke-width="2"/>"#,
                    r.x, r.y, r.w, r.h
                ).unwrap();
                continue;
            }
            let (band, freq) = BANDS[i];
            let gain = (values[i] - 0.5) * 200.;
            let readout = if gain == 0. { "0%".to_owned() } else { format!("{gain:+.1}%") };
            write!(
                layer,
                r##"<circle cx="{x}" cy="{y}" r="{}" fill="none" stroke="{color}" stroke-width="2"/>
                <g transform="translate(475 {y})"><text font-size="19">{band}</text>
                <text x="63" font-size="16" fill="#bcc6ca">{freq}</text>
                <text x="320" text-anchor="end" font-size="21" fill="{color}">{readout}</text>
                <path d="M0 19H320" stroke="#424c55"/></g>"##,
                b.rect.w * 0.5 + 2.
            )
            .unwrap();
        }
        for (i, (r, label)) in [(OUT, "EQ OUT"), (IN, "EQ IN")].into_iter().enumerate() {
            let (bg, fg) = if (values[4] >= 0.5) == (i == 1) { ("#ffca78", "#191f24") } else { ("#39434d", "#d9e3ea") };
            write!(
                layer,
                r#"<rect x="{}" y="{}" width="{}" height="{}" rx="5" fill="{bg}"/>
                <text x="{}" y="40" font-size="13" text-anchor="middle" fill="{fg}">{label}</text>"#,
                r.x,
                r.y,
                r.w,
                r.h,
                r.center().0
            )
            .unwrap();
        }
        if self.size().1 > 600 {
            layer.push_str(
                r##"<path d="M475 573H795" stroke="#424c55"/>
                <text x="475" y="607" font-size="16">Four-band EQ</text>
                <g font-size="14" font-weight="normal" fill="#bcc6ca">
                <text x="475" y="635">Percentages show gain knob positions.</text>
                <text x="475" y="658">Frequency and Q stay fixed.</text></g>"##,
            );
        }
        layer.push_str("</svg>");
        let tree = resvg::usvg::Tree::from_str(&layer, &fonts()).expect("internal vector drawing");
        resvg::render(&tree, scale, &mut out.as_mut());
        ImageData { width: out.width(), height: out.height(), rgba: out.take() }
    }
}

/// CPU presentation of the full strip. Keep the decoded filmstrips out of
/// the Console instance, which already uses the shared GPU image cache.
pub struct NeveHostPanel {
    strip: NeveStripPanel,
    base: Pixmap,
    layers: Vec<(usize, Arc<ImageData>)>,
    cache: SpriteCache,
}

impl NeveStripPanel {
    pub fn locate_host(legacy: bool) -> Option<NeveHostPanel> {
        let strip = Self::locate(legacy)?;
        let panel = strip.panel.borrow();
        let spec = &panel.spec;
        let assets = assets(&strip.library);
        let image = |name: &str| assets.images.get(&strip.library.sprite_key(name)?);
        let bg = image(spec.background.as_ref()?)?;
        let (w, h) = strip.size();
        if (bg.width, bg.height) != (2 * w, 2 * h) {
            return None;
        }
        let mut base = Pixmap::new(bg.width, bg.height)?;
        base.fill(Color::from_rgba8(25, 32, 38, 255));
        let scale = Transform::from_scale(2., 2.);
        blit(&mut base, &bg, Rect::new(0., 0., w as f32, h as f32), None, scale);
        let defaults = MockParams::from_spec(spec);
        let mut layers = Vec::new();
        for (i, el) in spec.elements.iter().enumerate() {
            if el.kind == ElementKind::Zone {
                continue;
            }
            let r = el.rect();
            let sprite = image(el.sprite.as_ref()?)?;
            let height = (r.h * 2.) as u32;
            let expected = height.checked_mul(el.frame_count())?;
            // Two static input selector images are clipped to their first cell.
            let clipped = el.kind == ElementKind::Image && el.visibility.is_none() && sprite.height > expected;
            if sprite.width != (2. * r.w) as u32 || (!clipped && sprite.height != expected) {
                return None;
            }
            let host = strip.controls.iter().any(|c| {
                el.param == Some(c.ordinal) || el.visibility.as_ref().is_some_and(|v| v.params.contains(&c.ordinal))
            });
            let meter = el.frame_source.as_ref().is_some_and(|s| s.kind == FrameSourceKind::Meter);
            if host || meter || strip.power.as_ref().is_some_and(|p| p.owns(r)) {
                layers.push((i, sprite));
            } else if panel.opacity(el, &defaults) > 0. {
                let (index, _) = panel.display_frame(i, &defaults);
                blit(&mut base, &sprite, r, Some(Frame { index, height }), scale);
            }
        }
        drop(panel);
        Some(NeveHostPanel { strip, base, layers, cache: SpriteCache::default() })
    }
}

impl NeveHostPanel {
    pub fn size(&self) -> (u32, u32) {
        self.strip.size()
    }

    pub fn power_rect(&self, face: Rect) -> Option<Rect> {
        self.strip.power_rect(face)
    }

    pub fn power_bounds(&self) -> Option<Rect> {
        let (w, h) = self.size();
        self.power_rect(Rect::new(0., 0., w as f32, h as f32))
    }

    pub fn control_count(&self) -> usize {
        self.strip.controls.len()
    }

    pub fn hit_values(&self, x: f32, y: f32, values: &[f32]) -> Option<(i32, f32)> {
        if values.len() != self.control_count() {
            return None;
        }
        let (i, control) = self.strip.controls.iter().enumerate().find(|(_, c)| c.rect.contains(x, y))?;
        let step = if !control.toggle {
            -1.
        } else if values[i] >= 0.5 {
            0.
        } else {
            1.
        };
        Some((i as i32, step))
    }

    pub fn render_power(&self, values: &[f32], active: i32, powered: bool) -> ImageData {
        self.render_meter(values, active, powered, 0)
    }

    pub fn render_meter(&self, values: &[f32], _active: i32, powered: bool, packet: u32) -> ImageData {
        let panel = self.strip.metered(powered, packet);
        let mut params = MockParams::from_spec(&panel.spec);
        for (control, &v) in self.strip.controls.iter().zip(values) {
            params.set(control.ordinal, clamp01(v.into()));
        }
        if let Some(power) = &self.strip.power {
            power.set(&mut params, powered);
        }
        // Visibility selects the alternate dynamics knobs and exactly one
        // position of the modern Level fader. Preserve panel composition order.
        let layers = self
            .layers
            .iter()
            .filter_map(|(i, sprite)| {
                let el = &panel.spec.elements[*i];
                if panel.opacity(el, &params) <= 0. {
                    return None;
                }
                let (index, n) = panel.display_frame(*i, &params);
                let frame = Frame { index, height: sprite.height / n };
                Some(Sprite::new(sprite.clone(), el.rect(), Some(frame)))
            })
            .collect();
        let out = self.cache.render(&self.base, layers, Transform::from_scale(2., 2.));
        ImageData { width: out.width(), height: out.height(), rgba: out.take() }
    }
}
