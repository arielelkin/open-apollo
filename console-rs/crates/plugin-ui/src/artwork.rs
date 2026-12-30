//! Shared CPU rendering for the Console and VST3 insert faces.
use crate::PluginSpecLibrary;
use houston::{Appearance, ImageCache, ImageData, Rect, Resources};
use rack::{Assets, Frame};
use resvg::usvg;
use std::sync::{Arc, OnceLock};
use tiny_skia::{Pixmap, PixmapRef, Transform};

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
    let (y, h) = frame.map_or((0, img.height), |f| (f.index * f.height, f.height));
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
