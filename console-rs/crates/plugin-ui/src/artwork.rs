//! Shared CPU rendering for the Console and VST3 insert faces.
use crate::PluginSpecLibrary;
use houston::{Appearance, ImageCache, ImageData, Rect, Resources};
use parking_lot::Mutex;
use rack::{Assets, Frame};
use resvg::usvg;
use std::sync::{Arc, OnceLock, Weak};
use tiny_skia::{IntRect, Pixmap, PixmapRef, Transform};

// gfx retains a GPU texture per runtime key. Reuse slots when editors close,
// while allowing two live faces with identical parameters and different art.
static RASTER_SLOTS: Mutex<Vec<bool>> = Mutex::new(Vec::new());

pub(crate) struct PanelRaster {
    slot: usize,
    name: String,
    caches: Mutex<Vec<Weak<ImageCache>>>,
}

impl PanelRaster {
    pub fn new() -> Self {
        let mut slots = RASTER_SLOTS.lock();
        let slot = slots.iter().position(|used| !used).unwrap_or_else(|| {
            slots.push(false);
            slots.len() - 1
        });
        slots[slot] = true;
        Self { slot, name: format!("panel/imported/{slot}/"), caches: Mutex::default() }
    }

    pub fn put(&self, cache: &Arc<ImageCache>, fingerprint: u64, draw: impl FnOnce() -> ImageData) -> Option<String> {
        let mut caches = self.caches.lock();
        caches.retain(|c| c.strong_count() > 0);
        if !caches.iter().any(|c| c.as_ptr() == Arc::as_ptr(cache)) {
            caches.push(Arc::downgrade(cache));
        }
        drop(caches);
        cache.put_raster(&self.name, fingerprint, || Some(draw()))
    }
}

impl Drop for PanelRaster {
    fn drop(&mut self) {
        for cache in self.caches.get_mut().iter().filter_map(Weak::upgrade) {
            cache.drop_rasters(&self.name);
        }
        RASTER_SLOTS.lock()[self.slot] = false;
    }
}

pub fn assets(lib: &PluginSpecLibrary) -> Assets {
    let resources = Resources { root: lib.folder.clone(), console_version: None };
    let images = Arc::new(ImageCache::new(resources.clone()));
    lib.attach(&images);
    Assets::from_parts(resources, Appearance::default(), images)
}

pub fn fonts() -> usvg::Options<'static> {
    let mut options = usvg::Options::default();
    static FONTS: OnceLock<Arc<usvg::fontdb::Database>> = OnceLock::new();
    options.fontdb = FONTS
        .get_or_init(|| {
            use usvg::fontdb::{Database, Family, Query};
            let mut fonts = Database::new();
            fonts.load_system_fonts();
            let fallback = ["DejaVu Sans", "Noto Sans", "Liberation Sans", "Cantarell", "Ubuntu"]
                .into_iter()
                .find(|name| fonts.query(&Query { families: &[Family::Name(name)], ..Query::default() }).is_some());
            if let Some(name) = fallback {
                fonts.set_sans_serif_family(name);
            }
            Arc::new(fonts)
        })
        .clone();
    options
}

pub fn blit(out: &mut Pixmap, img: &ImageData, dst: Rect, frame: Option<Frame>, scale: Transform) {
    blit_at(out, img, dst, frame, scale, (0, 0));
}

fn blit_at(out: &mut Pixmap, img: &ImageData, dst: Rect, frame: Option<Frame>, scale: Transform, origin: (i32, i32)) {
    let (y, h) = frame.map_or((0, img.height), |f| (f.index * f.height, f.height));
    let (w, h_out) = ((dst.w * scale.sx).round() as u32, (dst.h * scale.sy).round() as u32);
    let bytes = img.resample_area_premul((0, y, img.width, h), w, h_out);
    if let Some(px) = PixmapRef::from_bytes(&bytes, w, h_out) {
        out.draw_pixmap(
            (dst.x * scale.sx).round() as i32 - origin.0,
            (dst.y * scale.sy).round() as i32 - origin.1,
            px,
            &Default::default(),
            Transform::identity(),
            None,
        );
    }
}

pub(crate) struct Sprite {
    image: Arc<ImageData>,
    dst: Rect,
    frame: Option<Frame>,
}

impl Sprite {
    pub fn new(image: Arc<ImageData>, dst: Rect, frame: Option<Frame>) -> Self {
        Self { image, dst, frame }
    }

    fn bounds(&self, scale: Transform) -> Option<IntRect> {
        IntRect::from_xywh(
            (self.dst.x * scale.sx).round() as i32,
            (self.dst.y * scale.sy).round() as i32,
            (self.dst.w * scale.sx).round() as u32,
            (self.dst.h * scale.sy).round() as u32,
        )
    }

    fn unchanged(&self, other: &Self) -> bool {
        self.dst == other.dst && self.frame == other.frame && Arc::ptr_eq(&self.image, &other.image)
    }
}

/// One cache per immutable backing plate. Recompose only damaged areas, in
/// painter's order, so overlapping shadows and transparent switches stay intact.
#[derive(Default)]
pub(crate) struct SpriteCache(Mutex<Option<(Vec<Sprite>, Pixmap)>>);

impl SpriteCache {
    pub fn render(&self, base: &Pixmap, layers: Vec<Sprite>, scale: Transform) -> Pixmap {
        let mut state = self.0.lock();
        let size = (base.width(), base.height());
        let Some((old, image)) = state.as_mut().filter(|(_, im)| (im.width(), im.height()) == size) else {
            let mut image = base.clone();
            for s in &layers {
                blit(&mut image, &s.image, s.dst, s.frame, scale);
            }
            *state = Some((layers, image.clone()));
            return image;
        };

        let bounds = IntRect::from_xywh(0, 0, size.0, size.1).unwrap();
        let mut dirty = Vec::new();
        for i in 0..old.len().max(layers.len()) {
            let (before, after) = (old.get(i), layers.get(i));
            if before.zip(after).is_some_and(|(a, b)| a.unchanged(b)) {
                continue;
            }
            for s in before.into_iter().chain(after) {
                if let Some(r) = s.bounds(scale).and_then(|r| r.intersect(&bounds))
                    && !dirty.contains(&r)
                {
                    dirty.push(r);
                }
            }
        }
        let stride = image.width() as usize;
        for r in dirty {
            let mut patch = base.clone_rect(r).unwrap();
            for s in &layers {
                if s.bounds(scale).and_then(|b| b.intersect(&r)).is_some() {
                    blit_at(&mut patch, &s.image, s.dst, s.frame, scale, (r.x(), r.y()));
                }
            }
            for (row, pixels) in patch.pixels().chunks_exact(r.width() as usize).enumerate() {
                let start = (r.y() as usize + row) * stride + r.x() as usize;
                image.pixels_mut()[start..start + pixels.len()].copy_from_slice(pixels);
            }
        }
        *old = layers;
        image.clone()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn change_move_and_remove_restore_overlapping_sprites_like_a_clean_draw() {
        let cache = SpriteCache::default();
        let base = Pixmap::new(14, 8).unwrap();
        let sheet = Arc::new(ImageData { width: 1, height: 2, rgba: vec![93, 0, 0, 146, 0, 179, 0, 210] });
        let scale = Transform::from_scale(1.5, 1.5);
        for (frame, left, count) in [(0, 1., 2), (1, 1., 2), (1, -2., 2), (0, 8., 1), (0, 0., 0)] {
            let draw = |cache: &SpriteCache| {
                let layer =
                    |x, index| Sprite::new(sheet.clone(), Rect::new(x, 1.2, 4., 3.), Some(Frame { index, height: 1 }));
                let layers = vec![layer(left, frame), layer(3., 1)].into_iter().take(count).collect();
                cache.render(&base, layers, scale)
            };
            assert_eq!(draw(&cache).data(), draw(&SpriteCache::default()).data());
        }
    }
}
