//! CPU output for the Legacy spec's image-only draw list. PluginPanel owns the layout,
//! actions and frame tables. Only its five external controls are exposed to the host.
use super::*;
use crate::{PluginPanel, PluginSpecLibrary};
use houston::{Appearance, Resources};
use rack::{Assets, Draw, Frame};

const PANEL: Rect = Rect { x: 10., y: 52., w: 800., h: 145. };
const ALL: Rect = Rect { x: 520., y: 205., w: 62., h: 28. };

pub(super) struct Artwork {
    panel: PluginPanel,
    assets: Assets,
    background: Arc<str>,
    backing: Arc<ImageData>,
    meter: (Arc<ImageData>, Rect, u32),
    hits: Vec<(Rect, i32, f32)>,
}

fn blit(out: &mut Pixmap, img: &ImageData, dst: Rect, frame: Option<Frame>) {
    let (y, h) = frame.map_or((0, img.height), |f| (f.index * f.height, f.height));
    let scale = transform(out);
    let (w, h_out) = ((dst.w * scale.sx).round() as u32, (dst.h * scale.sy).round() as u32);
    let bytes = img.resample_area_premul((0, y, img.width, h), w, h_out);
    if let Some(px) = PixmapRef::from_bytes(&bytes, w, h_out) {
        out.draw_pixmap(
            (dst.x * scale.sx).round() as i32,
            (dst.y * scale.sy).round() as i32,
            px,
            &Default::default(),
            Transform::identity(),
            None,
        );
    }
}

impl Artwork {
    pub fn load(lib: &PluginSpecLibrary) -> Option<Self> {
        let spec = lib.spec_for_effect(EFFECT)?;
        if spec.effect_name != EFFECT || !lib.availability(&spec).is_ready() || spec.parameters.len() != 7 {
            return None;
        }
        let resources = Resources { root: lib.folder.clone(), console_version: None };
        let images = Arc::new(ImageCache::new(resources.clone()));
        lib.attach(&images);
        let assets = Assets::from_parts(resources, Appearance::default(), images);
        let background = lib.sprite_key(spec.background.as_ref()?)?;
        let bg = assets.images.get(&background)?;
        if (bg.width, bg.height) != (1900, 344) {
            return None;
        }
        let mut meter = None;
        for el in &spec.elements {
            let Some(name) = &el.sprite else { continue };
            let key = lib.sprite_key(name)?;
            let img = assets.images.get(&key)?;
            let rect = el.rect();
            if img.width != (rect.w * 2.) as u32
                || img.height != ((rect.h * 2.) as u32).checked_mul(el.frame_count())?
            {
                return None;
            }
            if el.frame_source.as_ref().and_then(|s| s.meter.as_deref()) == Some("meter0") {
                meter = Some((key, el.frame_count()));
            }
        }
        let (meter_key, frames) = meter?;
        let mut panel = PluginPanel::new(spec, lib, "legacy");
        if panel.size() != (950., 172.) {
            return None;
        }
        let mut params = MockParams::from_spec(&panel.spec);
        if params.steps(4) != RATIOS {
            return None;
        }
        let mut ui = Ui::new(&assets);
        panel.build(&mut ui, PANEL, &params);
        let rect = ui.list.items.iter().find_map(|draw| match draw {
            Draw::Image { key, dst, .. } if key == &meter_key => Some(*dst),
            _ => None,
        })?;
        let meter = (assets.images.get(&meter_key)?, rect, frames);
        let mut hits = Vec::new();
        for hit in ui.hits {
            match hit.id.control {
                Control::PluginParam(k @ 0..=3) => hits.push((hit.rect, k.into(), -1.)),
                Control::PluginElement(i) if panel.spec.elements.get(i as usize)?.param == Some(4) => {
                    panel.tap(i as usize, &mut params);
                    hits.push((hit.rect, 4, params.value(4)? as f32));
                }
                _ => {}
            }
        }
        if !(0..4)
            .all(|i| hits.iter().any(|&(_, k, _)| k == i) && hits.iter().any(|&(_, k, v)| k == 4 && v == i as f32 / 4.))
        {
            return None;
        }
        hits.push((ALL, 4, 1.));
        Some(Self { panel, assets, background, backing: bg, meter, hits })
    }

    pub fn background(&self, base: &mut Pixmap, options: &usvg::Options) {
        let shell = usvg::Options {
            fontdb: options.fontdb.clone(),
            style_sheet: Some("#native-meter {display:none}".into()),
            ..Default::default()
        };
        draw_svg(base, include_str!("../legacy.svg"), &shell);
        blit(base, &self.backing, PANEL, None);
    }

    pub fn regions(&self) -> impl Iterator<Item = (Rect, u16, Option<u16>)> + '_ {
        self.hits
            .iter()
            .map(|&(rect, k, v)| (rect, k as u16, (v >= 0.).then(|| step_index(v as f64, RATIOS.len()) as u16)))
    }

    pub fn hit(&self, x: f32, y: f32) -> Option<(i32, f32)> {
        self.hits.iter().find(|(rect, _, _)| rect.contains(x, y)).map(|(_, i, v)| (*i, *v))
    }

    pub fn draw(
        &self,
        out: &mut Pixmap,
        values: [f32; 5],
        active: i32,
        metering: bool,
        mode: [f32; 2],
        options: &usvg::Options,
    ) {
        let mut params = MockParams::from_spec(&self.panel.spec);
        for (i, v) in values.into_iter().chain(mode).enumerate() {
            params.set(i as u16, v as f64);
        }
        let mut ui = Ui::new(&self.assets);
        self.panel.build(&mut ui, PANEL, &params);
        for cmd in &ui.list.items {
            if let Draw::Image { key, frame, dst, .. } = cmd {
                if key == &self.background {
                    continue;
                }
                if let Some(img) = self.assets.images.get(key) {
                    if !Arc::ptr_eq(&img, &self.meter.0) {
                        blit(out, &img, *dst, *frame);
                    }
                }
            }
        }
        let mut layer = overlay();
        for (i, x) in [84, 192, 300, 408, 486].into_iter().enumerate() {
            let title = NAMES[i].to_uppercase();
            let color = if active == i as i32 { "#fff" } else { "#ffcb78" };
            let value = readout(i, values[i]);
            write!(layer,r##"<text x="{x}" y="214" font-size="10" fill="#c3c6c7">{title}</text><text x="{x}" y="231" font-size="14" fill="{color}">{value}</text>"##).unwrap();
        }
        let (bg, fg) =
            if step_index(values[4] as f64, 5) == 4 { ("#fac272", "#241e19") } else { ("#171c20", "#e3e1da") };
        let status = if metering { "GAIN REDUCTION" } else { "NO READING" };
        write!(layer,r##"<rect x="520" y="205" width="62" height="28" rx="4" fill="{bg}" stroke="#111"/><text x="551" y="223" fill="{fg}">ALL</text><text x="686" y="223" fill="#babfc2">{status}</text></svg>"##).unwrap();
        draw_svg(out, &layer, options);
    }

    pub fn needle(&self, out: &mut Pixmap, value: f32) {
        let (img, dst, n) = &self.meter;
        let frame = Frame { index: step_index(value as f64, *n as usize) as u32, height: img.height / n };
        blit(out, img, *dst, Some(frame));
    }
}

#[test]
fn scaled_frame_keeps_source_detail_and_logical_position() {
    // Two stacked 2x2 frames. At 200%, each source pixel of the chosen frame
    // must survive independently within a single logical point.
    let mut image = ImageData { width: 2, height: 4, rgba: vec![0; 16] };
    for red in [10, 20, 30, 40] {
        image.rgba.extend_from_slice(&[red, 0, 0, 255]);
    }
    let mut out = Pixmap::new(SIZE.0 * 2, SIZE.1 * 2).unwrap();
    blit(&mut out, &image, Rect::new(10., 52., 1., 1.), Some(Frame { index: 1, height: 2 }));
    for (x, y, red) in [(20, 104, 10), (21, 104, 20), (20, 105, 30), (21, 105, 40)] {
        assert_eq!(out.pixel(x, y).unwrap().red(), red);
    }
    assert_eq!(out.pixel(22, 105).unwrap().alpha(), 0);
}
