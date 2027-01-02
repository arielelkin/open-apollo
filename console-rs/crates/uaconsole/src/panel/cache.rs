//! On software renderers, copy the controls from one saved texture and
//! draw the live meters over it. Hit regions still update every poll.
use crate::{app::LETTERBOX, frame::Frame, view::Transform};
use gfx::{Renderer, SurfaceGpu, wgpu};
use rack::{Draw, Ui};

#[derive(Default, PartialEq, Clone)]
pub(crate) struct PanelBase {
    len: usize,
    revisions: Vec<u64>,
}

impl PanelBase {
    pub fn finish(ui: &mut Ui, meters: Option<Ui>) -> Self {
        // Knobs can replace pixels without changing their image key. Track
        // revisions for redraw decisions even on adapters without a cache.
        let revisions = ui
            .list
            .items
            .iter()
            .filter_map(|item| match item {
                Draw::Image { key, .. } => Some(ui.assets.images.runtime_revision(key)),
                _ => None,
            })
            .collect();
        let mut len = 0;
        if let Some(mut bars) = meters.filter(|m| !m.list.is_empty()) {
            len = ui.list.len();
            ui.list.items.append(&mut bars.list.items);
        }
        Self { len, revisions }
    }

    pub fn active(&self) -> bool {
        self.len != 0
    }
}

#[derive(Default)]
pub(crate) struct PanelCache {
    texture: Option<wgpu::Texture>,
    transform: Option<Transform>,
    base: PanelBase,
    commands: Vec<Draw>,
}

impl PanelCache {
    pub fn new(gpu: &mut SurfaceGpu) -> Option<Self> {
        let copy = wgpu::TextureUsages::COPY_DST;
        if gpu.adapter_info.device_type != wgpu::DeviceType::Cpu
            || !gpu.surface.get_capabilities(&gpu.adapter).usages.contains(copy)
        {
            return None;
        }
        gpu.config.usage |= copy;
        gpu.surface.configure(&gpu.device, &gpu.config);
        Some(Self::default())
    }

    pub fn draw(
        &mut self,
        device: &wgpu::Device,
        queue: &wgpu::Queue,
        renderer: &mut Renderer,
        frame: &Frame,
        target: &wgpu::Texture,
        tf: Transform,
    ) {
        let (base, live) = frame.list.items.split_at(frame.panel_base.len);
        let size = target.size();
        let pixels = (size.width, size.height);
        if self.texture.as_ref().is_some_and(|t| t.size() != size || t.format() != target.format()) {
            *self = Self::default();
        }
        let texture = self.texture.get_or_insert_with(|| {
            device.create_texture(&wgpu::TextureDescriptor {
                label: Some("panel background"),
                size,
                dimension: wgpu::TextureDimension::D2,
                format: target.format(),
                mip_level_count: 1,
                sample_count: 1,
                view_formats: &[],
                usage: wgpu::TextureUsages::RENDER_ATTACHMENT | wgpu::TextureUsages::COPY_SRC,
            })
        });
        let mut rebuilt = None;
        if self.transform != Some(tf) || self.base != frame.panel_base || self.commands != base {
            renderer.render_layer_at(
                device,
                queue,
                base,
                &texture.create_view(&Default::default()),
                pixels,
                tf.scale,
                tf.offset,
                Some(LETTERBOX),
            );
            rebuilt = Some(renderer.stats);
            self.transform = Some(tf);
            self.base.clone_from(&frame.panel_base);
            base.clone_into(&mut self.commands);
        }
        // Every acquired buffer gets a complete background, including
        // places occupied by text or a focus ring in a previous frame.
        let mut encoder = device.create_command_encoder(&Default::default());
        encoder.copy_texture_to_texture(texture.as_image_copy(), target.as_image_copy(), size);
        queue.submit([encoder.finish()]);
        renderer.render_layer_at(
            device,
            queue,
            live,
            &target.create_view(&Default::default()),
            pixels,
            tf.scale,
            tf.offset,
            None,
        );
        if let Some(stats) = rebuilt {
            renderer.stats.quads += stats.quads;
            renderer.stats.glyphs += stats.glyphs;
            renderer.stats.batches += stats.batches;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use houston::{ImageData, Rect, Rgba};

    #[test]
    fn replacing_a_raster_also_invalidates_an_uncached_panel() {
        let assets = crate::panel::assets();
        let draw = |red: u8| {
            let mut ui = Ui::new(&assets);
            let key = assets
                .images
                .put_raster("knob", red as u64, || Some(ImageData { width: 1, height: 1, rgba: vec![red, 0, 0, 255] }))
                .unwrap();
            ui.image(&key, Rect::new(0.0, 0.0, 1.0, 1.0), None, None, 1.0);
            let base = PanelBase::finish(&mut ui, None);
            assert!(!base.active());
            (ui.list.items, base)
        };
        let (items, old) = draw(12);
        assert!(draw(12).1 == old);
        let (same, new) = draw(18);
        assert_eq!(items, same);
        assert!(old != new);
    }

    #[test]
    fn meter_changes_reuse_only_the_current_control_pixels() {
        let Some(gpu) = gfx::Headless::new() else {
            eprintln!("skipped: no GPU adapter");
            return;
        };
        let (device, queue) = (&gpu.device, &gpu.queue);
        let assets = crate::panel::assets();
        let format = wgpu::TextureFormat::Rgba8Unorm;
        let mut renderer = Renderer::new(device, queue, format, assets.images.clone());
        let mut cache = PanelCache::default();
        // One row with a shared-key knob raster and one moving meter.
        let mut paint = |width: u32, offset: f32, knob: (u8, u32), blue: u8, meter: f32| {
            let mut ui = Ui::new(&assets);
            ui.fill(Rect::new(0.0, 0.0, 4.0, 1.0), Rgba::rgb8(0, 0, blue));
            let (red, source_width) = knob;
            let green = if source_width > 1 { 100 } else { 0 };
            let key = assets
                .images
                .put_raster("knob", red as u64, || Some(ImageData {
                    width: source_width,
                    height: 1,
                    rgba: [red, green, 0, 255].repeat(source_width as usize),
                }))
                .unwrap();
            ui.image(&key, Rect::new(0.0, 0.0, 1.0, 1.0), None, None, 1.0);
            let mut bars = Ui::new(&assets);
            bars.fill(Rect::new(meter, 0.0, 1.0, 1.0), Rgba::WHITE);
            let panel_base = PanelBase::finish(&mut ui, Some(bars));
            let frame = Frame {
                panel_base,
                list: ui.list,
                layout: crate::panel::layout(&Default::default(), true),
                hits: vec![],
                scrolls: vec![],
                layers: vec![],
                marks: vec![],
            };
            let size = wgpu::Extent3d { width, height: 1, depth_or_array_layers: 1 };
            let target = device.create_texture(&wgpu::TextureDescriptor {
                label: None,
                format,
                size,
                dimension: wgpu::TextureDimension::D2,
                usage: wgpu::TextureUsages::RENDER_ATTACHMENT
                    | wgpu::TextureUsages::COPY_SRC
                    | wgpu::TextureUsages::COPY_DST,
                sample_count: 1,
                mip_level_count: 1,
                view_formats: &[],
            });
            let tf = Transform { scale: 1.0, offset: (offset, 0.0) };
            cache.draw(device, queue, &mut renderer, &frame, &target, tf);

            let buf = device.create_buffer(&wgpu::BufferDescriptor {
                label: None,
                size: width as u64 * 4,
                mapped_at_creation: false,
                usage: wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::MAP_READ,
            });
            let mut encoder = device.create_command_encoder(&Default::default());
            encoder.copy_texture_to_buffer(
                target.as_image_copy(),
                wgpu::TexelCopyBufferInfo { buffer: &buf, layout: Default::default() },
                size,
            );
            queue.submit([encoder.finish()]);
            let slice = buf.slice(..);
            slice.map_async(wgpu::MapMode::Read, |_| {});
            device.poll(wgpu::PollType::wait_indefinitely()).unwrap();
            let bytes = slice.get_mapped_range().unwrap();
            let pixels = bytes.chunks_exact(4).map(|p| [p[0], p[1], p[2]]).collect::<Vec<_>>();
            (pixels, renderer.stats.quads)
        };
        let white = [255; 3];
        let bg = [0, 0, 32];
        assert_eq!(paint(4, 0.0, (42, 1), 32, 2.0), (vec![[42, 0, 0], bg, white, bg], 2));
        assert_eq!(paint(4, 0.0, (42, 1), 32, 3.0), (vec![[42, 0, 0], bg, bg, white], 1));
        assert_eq!(paint(4, 0.0, (61, 1), 32, 3.0).0[0], [61, 0, 0]);
        assert_eq!(paint(4, 0.0, (61, 1), 76, 3.0).0[2], [0, 0, 76]);
        assert_eq!(paint(5, 0.0, (61, 1), 76, 3.0).0[4], [18, 19, 21]);
        assert_eq!(paint(5, 1.0, (61, 1), 76, 3.0).0[1], [61, 0, 0]);
        // A newly opened face can reuse the same slot and fingerprint at
        // another size. The destination and all draw commands stay fixed.
        assets.images.drop_rasters("knob");
        assert_eq!(paint(5, 1.0, (61, 2), 76, 3.0).0[1], [61, 100, 0]);
        assert_eq!(paint(5, 1.0, (87, 2), 76, 3.0).0[1], [87, 100, 0]);
    }
}
