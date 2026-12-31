//! Preserve the five-control host face. An extended physical insert can
//! separately render the full strip against its confirmed control bank.
use crate::artwork::{assets, blit, fonts};
use crate::params::clamp01;
use crate::spec::ElementKind;
use crate::{MockParams, ParamSource, PluginPanel, PluginSpecLibrary};
use houston::{ImageData, Rect};
use rack::{Control, ControlId, Draw, Frame, HitKind, Ui};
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

/// The full insert draws live frames into the Console image cache. Avoid
/// flattening or decoding a second copy of the five-control host image.
pub struct NeveStripPanel {
    panel: PluginPanel,
    library: PluginSpecLibrary,
}

impl NeveStripPanel {
    pub fn locate(legacy: bool) -> Option<Self> {
        let library = PluginSpecLibrary::locate()?;
        let spec = strip_spec(&library, legacy)?;
        let panel = PluginPanel::new(spec, &library, "88rs");
        Some(Self { panel, library })
    }

    /// Draw only from a complete, locally installed specification. Map
    /// visible controls to indices in the caller's allowlist and discard
    /// every raw panel hit, including power and the modern preamp section.
    pub fn build(&self, ui: &mut Ui, area: Rect, values: &[(u16, f64)]) -> Option<Vec<(Rect, usize)>> {
        let mut params = MockParams::from_spec(&self.panel.spec);
        for &(ordinal, value) in values {
            self.panel.spec.parameter(ordinal)?;
            params.set(ordinal, value);
        }
        self.library.attach(&ui.assets.images);
        let (w, h) = self.panel.size();
        let scale = (area.w / w).min(area.h / h);
        let start = ui.hits.len();
        self.panel.build(ui, area.centered(w * scale, h * scale), &params);
        let mut regions = Vec::new();
        for hit in ui.hits.split_off(start) {
            let ordinal = match hit.id.control {
                Control::PluginParam(k) => Some(k),
                Control::PluginElement(i) => self
                    .panel
                    .spec
                    .elements
                    .get(i as usize)
                    .filter(|e| e.kind == ElementKind::Switch)
                    .and_then(|e| e.param),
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

pub struct NevePanel {
    panel: PluginPanel,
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
            if key.starts_with("runtime:") || controls.iter().any(|b| b.rect == dst) {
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
        Some(Self { panel, bindings: controls.try_into().ok()?, base })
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
        let mut hash = DefaultHasher::new();
        self.panel.spec.effect_name.hash(&mut hash);
        values.map(f32::to_bits).hash(&mut hash);
        active.hash(&mut hash);
        // Only one physical input editor is visible at a time.
        if let Some(key) =
            ui.assets.images.put_raster("panel/88rs/art", hash.finish(), || Some(self.render(values, active)))
        {
            ui.image(&key, face, None, None, 1.);
        }
        let scale = face.w / WIDTH as f32;
        for (r, k, step) in self.regions(values[4] >= 0.5) {
            let (control, kind) = match step {
                Some(step) => (Control::PluginStep(k, step), HitKind::Tap),
                None => (
                    Control::PluginParam(k),
                    HitKind::Knob { value: values[k as usize].into(), span: 300., reset: Some(0.5) },
                ),
            };
            let hit = Rect::new(face.x + r.x * scale, face.y + r.y * scale, r.w * scale, r.h * scale);
            ui.hit(hit, ControlId { strip: target.clone(), control }, kind);
        }
    }

    pub fn render(&self, values: [f32; 5], active: i32) -> ImageData {
        let mut out = self.base.clone();
        let scale = Transform::from_scale(2., 2.);
        let mut params = MockParams::from_spec(&self.panel.spec);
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
