//! Single-threaded host adapter. See legacy.h for the buffer sizes and ownership contract.
use plugin_ui::catalog_panel::CatalogPanel;
use plugin_ui::legacy::{LegacyPanel, SIZE};
use plugin_ui::neve::{NeveHostPanel, NeveStripPanel};
use std::ffi::{CStr, c_char};
use std::panic::{AssertUnwindSafe, catch_unwind};

#[unsafe(no_mangle)]
pub extern "C" fn oa_legacy_create() -> *mut LegacyPanel {
    catch_unwind(|| Box::into_raw(Box::new(LegacyPanel::new()))).unwrap_or(std::ptr::null_mut())
}

/// # Safety
/// Pass a live handle from oa_legacy_create exactly once, or null.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn oa_legacy_destroy(panel: *mut LegacyPanel) {
    if !panel.is_null() {
        unsafe { drop(Box::from_raw(panel)) }
    }
}

/// # Safety
/// The handle must be live and exclusively owned.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn oa_legacy_artwork(panel: *mut LegacyPanel, enabled: i32) -> i32 {
    let Some(panel) = (unsafe { panel.as_mut() }) else { return 0 };
    catch_unwind(AssertUnwindSafe(|| panel.set_artwork(enabled != 0) as i32)).unwrap_or(0)
}

/// # Safety
/// Use an exclusive live handle and disjoint buffers for five input floats and 820 * 280 * 4 output bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn oa_legacy_render(
    panel: *mut LegacyPanel,
    rgba: *mut u8,
    values: *const [f32; 5],
    needle: f32,
    active: i32,
) -> i32 {
    unsafe {
        oa_legacy_render_sized(panel, rgba, (SIZE.0 * SIZE.1 * 4) as usize, SIZE.0, SIZE.1, values, needle, active, 0)
    }
}

/// # Safety
/// Use an exclusive live handle and disjoint buffers for five input floats and capacity output bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn oa_legacy_render_sized(
    panel: *mut LegacyPanel,
    rgba: *mut u8,
    capacity: usize,
    width: u32,
    height: u32,
    values: *const [f32; 5],
    needle: f32,
    active: i32,
    bypassed: i32,
) -> i32 {
    let (Some(panel), Some(values)) = (unsafe { (panel.as_mut(), values.as_ref()) }) else { return 0 };
    if rgba.is_null() || u64::from(width) * u64::from(height) > (capacity / 4) as u64 {
        return 0;
    }
    catch_unwind(AssertUnwindSafe(|| {
        if !panel.resize((width, height)) {
            return 0;
        }
        let image = panel.render_power(*values, needle, active, bypassed == 0);
        unsafe { std::ptr::copy_nonoverlapping(image.rgba.as_ptr(), rgba, image.rgba.len()) };
        1
    }))
    .unwrap_or(0)
}

/// # Safety
/// Use a live handle and writeable output float.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn oa_legacy_hit(panel: *const LegacyPanel, x: i32, y: i32, choice: *mut f32) -> i32 {
    if panel.is_null() || choice.is_null() {
        return -1;
    }
    let (index, step) = unsafe { &*panel }.hit(x as f32, y as f32).unwrap_or((-1, -1.0));
    unsafe { *choice = step };
    index
}

pub enum ClassicPanel {
    Neve(NeveHostPanel),
    Catalog(CatalogPanel),
}

impl ClassicPanel {
    fn control_count(&self) -> usize {
        match self {
            Self::Neve(face) => face.control_count(),
            Self::Catalog(face) => face.control_count(),
        }
    }

    fn size(&self) -> (u32, u32) {
        match self {
            Self::Neve(panel) => panel.size(),
            Self::Catalog(panel) => panel.size(),
        }
    }
}

/// # Safety
/// Supply a NUL-terminated key and disjoint writable width and height outputs.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn oa_classic_create(key: *const c_char, width: *mut u32, height: *mut u32) -> *mut ClassicPanel {
    if key.is_null() || width.is_null() || height.is_null() {
        return std::ptr::null_mut();
    }
    catch_unwind(|| {
        let key = unsafe { CStr::from_ptr(key) }.to_str().ok()?;
        let panel = match key {
            "neve88" | "neve88st" => ClassicPanel::Neve(NeveStripPanel::locate_host(false)?),
            "neve88legacy" | "neve88legst" => ClassicPanel::Neve(NeveStripPanel::locate_host(true)?),
            _ => ClassicPanel::Catalog(CatalogPanel::locate(key)?),
        };
        unsafe { (*width, *height) = panel.size() };
        Some(Box::into_raw(Box::new(panel)))
    })
    .ok()
    .flatten()
    .unwrap_or(std::ptr::null_mut())
}

/// # Safety
/// Pass a live oa_classic_create handle exactly once, or null.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn oa_classic_destroy(panel: *mut ClassicPanel) {
    if !panel.is_null() {
        unsafe { drop(Box::from_raw(panel)) }
    }
}

/// # Safety
/// Use a live handle and disjoint buffers for count input floats and capacity output bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn oa_classic_render_values(
    panel: *const ClassicPanel,
    rgba: *mut u8,
    capacity: usize,
    values: *const f32,
    count: usize,
    active: i32,
    bypassed: i32,
) -> i32 {
    unsafe { oa_classic_render_meter(panel, rgba, capacity, values, count, active, bypassed, 0) }
}

/// # Safety
/// Same exclusive view handle and disjoint buffers as oa_classic_render_values.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn oa_classic_render_meter(
    panel: *const ClassicPanel,
    rgba: *mut u8,
    capacity: usize,
    values: *const f32,
    count: usize,
    active: i32,
    bypassed: i32,
    meter: u32,
) -> i32 {
    let Some(panel) = (unsafe { panel.as_ref() }) else { return 0 };
    let needed = panel.control_count();
    if values.is_null() || count < needed {
        return 0;
    }
    let values = unsafe { std::slice::from_raw_parts(values, needed) };
    let (width, height) = panel.size();
    let bytes = (width * height * 16) as usize;
    if rgba.is_null() || capacity < bytes {
        return 0;
    }
    catch_unwind(AssertUnwindSafe(|| {
        let image = match panel {
            ClassicPanel::Neve(face) => face.render_meter(values, active, bypassed == 0, meter),
            ClassicPanel::Catalog(face) => face.render_power(values, active, bypassed == 0),
        };
        if image.rgba.len() != bytes {
            return 0;
        }
        unsafe { std::ptr::copy_nonoverlapping(image.rgba.as_ptr(), rgba, bytes) };
        1
    }))
    .unwrap_or(0)
}

/// # Safety
/// Supply a live handle or null. Returns zero outside horizontal sliders.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn oa_classic_horizontal_span(panel: *const ClassicPanel, x: f32, y: f32) -> f32 {
    match unsafe { panel.as_ref() } {
        Some(ClassicPanel::Catalog(face)) => face.horizontal_span(x, y).unwrap_or_default(),
        _ => 0.,
    }
}

/// # Safety
/// Supply a live handle, count input floats and a separate writable output float.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn oa_classic_hit_values(
    panel: *const ClassicPanel,
    x: f32,
    y: f32,
    values: *const f32,
    count: usize,
    choice: *mut f32,
) -> i32 {
    let (Some(panel), Some(choice)) = (unsafe { (panel.as_ref(), choice.as_mut()) }) else { return -1 };
    *choice = -1.;
    let needed = panel.control_count();
    if values.is_null() || count < needed {
        return -1;
    }
    let values = unsafe { std::slice::from_raw_parts(values, needed) };
    let power = match panel {
        ClassicPanel::Neve(face) => face.power_bounds().filter(|r| r.contains(x, y)).map(|_| -1.),
        ClassicPanel::Catalog(face) => face.power_hit(x, y),
    };
    if let Some(value) = power {
        *choice = value;
        return -2;
    }
    let hit = match panel {
        ClassicPanel::Neve(face) => face.hit_values(x, y, values),
        ClassicPanel::Catalog(face) => face.hit_values(x, y, values),
    };
    let (index, step) = hit.unwrap_or((-1, -1.));
    *choice = step;
    index
}

#[cfg(test)]
mod tests {
    use super::*;
    use plugin_ui::legacy::{DEFAULTS, SIZE};

    unsafe fn hit_classic(panel: *const ClassicPanel, x: f32, y: f32, values: &[f32], step: &mut f32) -> i32 {
        unsafe { oa_classic_hit_values(panel, x, y, values.as_ptr(), values.len(), step) }
    }

    unsafe fn draw_classic(panel: *const ClassicPanel, pixels: &mut [u8], values: &[f32], active: i32) -> i32 {
        unsafe {
            oa_classic_render_values(panel, pixels.as_mut_ptr(), pixels.len(), values.as_ptr(), values.len(), active, 0)
        }
    }

    #[test]
    #[ignore = "requires both 88RS specs and their imported artwork"]
    fn installed_neve_host_round_trip() {
        for (key, expected, eq_y) in
            [(c"neve88", 700, 22.), (c"neve88st", 700, 22.), (c"neve88legacy", 545, 44.), (c"neve88legst", 545, 44.)]
        {
            let mut width = 0;
            let mut height = 0;
            let mut step = -1.;
            unsafe {
                let panel = oa_classic_create(key.as_ptr(), &mut width, &mut height);
                assert!(!panel.is_null());
                assert_eq!((width, height), (if expected == 700 { 451 } else { 450 }, expected));
                let mut pixels = vec![0; (width * height * 16) as usize];
                let mut values = vec![0.; if expected == 700 { 39 } else { 38 }];
                values[..4].fill(0.5);
                let short = pixels.len() - 1;
                assert_eq!(draw_classic(panel, &mut pixels[..short], &values, -1), 0);
                assert_eq!(draw_classic(panel, &mut pixels, &values, -1), 1);
                assert!(pixels.chunks_exact(4).all(|p| p[3] == 255));
                let idle = pixels.clone();
                for packet in [28, 0, 32, u32::MAX] {
                    assert_eq!(
                        oa_classic_render_meter(
                            panel,
                            pixels.as_mut_ptr(),
                            pixels.len(),
                            values.as_ptr(),
                            values.len(),
                            -1,
                            0,
                            packet
                        ),
                        1
                    );
                    assert_eq!(pixels != idle, packet == 28);
                }
                assert_eq!(hit_classic(panel, 254., 490., &values, &mut step), 0);
                assert_eq!(step, -1.);
                assert_eq!(hit_classic(panel, 227., eq_y, &values, &mut step), 4);
                assert_eq!(step, 1.);
                values[4] = 1.;
                assert_eq!(hit_classic(panel, 227., eq_y, &values, &mut step), 4);
                assert_eq!(step, 0.);
                // The same point is Gate Hysteresis in Legacy, and the
                // unsupported Line Gain on the modern 88RS.
                let at_input = hit_classic(panel, 40., 100., &values, &mut step);
                assert_eq!(at_input, if expected == 700 { -1 } else { 6 }, "{key:?}");
                if expected == 545 {
                    assert_eq!(step, -1.);
                }
                assert_eq!(hit_classic(panel, 0., 0., &values, &mut step), -1);
                oa_classic_destroy(panel);
            }
        }
    }

    #[test]
    #[ignore = "requires imported Maag, Helios and Pultec artwork"]
    fn installed_equalizer_last_control_and_buffer_bounds() {
        for (mono, stereo, count, x, y) in [
            (c"maag", c"maagst", 8, 69.5, 105.),
            (c"helios", c"heliosst", 6, 449., 54.5),
            (c"eqp", c"eqpst", 3, 560.5, 72.5),
            (c"pultecpro", c"pultecprost", 7, 768.5, 96.5),
        ] {
            for key in [mono, stereo] {
                let (mut width, mut height) = (0, 0);
                unsafe {
                    let panel = oa_classic_create(key.as_ptr(), &mut width, &mut height);
                    assert!(!panel.is_null(), "{key:?}");
                    let mut pixels = vec![0; (width * height * 16) as usize];
                    let mut values = [0.; 8];
                    let mut step = 0.;
                    assert_eq!(draw_classic(panel, &mut pixels, &values[..count - 1], -1), 0);
                    assert_eq!(draw_classic(panel, &mut pixels, &values[..count], -1), 1);
                    assert_eq!(hit_classic(panel, x, y, &values[..count], &mut step), count as i32 - 1);
                    assert_eq!(step, -1.);
                    values[count - 1] = 1.;
                    let before = pixels.clone();
                    assert_eq!(draw_classic(panel, &mut pixels, &values[..count], -1), 1);
                    assert!(pixels != before, "{key:?}");
                    oa_classic_destroy(panel);
                }
            }
        }
    }

    #[test]
    #[ignore = "requires imported bx_subsynth artwork"]
    fn installed_solo_hits_use_the_current_band_beyond_the_first_five_values() {
        for key in [c"subsynth", c"subsynthst"] {
            let (mut width, mut height, mut step) = (0, 0, -1.);
            unsafe {
                let panel = oa_classic_create(key.as_ptr(), &mut width, &mut height);
                assert!(!panel.is_null());
                assert_eq!((width, height), (595, 481));
                for (i, (x, y)) in [(269.5, 377.), (381.5, 377.), (324.5, 267.)].into_iter().enumerate() {
                    let mut values = [0.; 16];
                    assert_eq!(hit_classic(panel, x, y, &values[..5], &mut step), -1);
                    assert_eq!(hit_classic(panel, x, y, &values, &mut step), 8);
                    assert_eq!(step, (i + 1) as f32 / 3.);
                    values[8] = step;
                    assert_eq!(hit_classic(panel, x, y, &values, &mut step), 8);
                    assert_eq!(step, 0.);
                }
                oa_classic_destroy(panel);
            }
        }
    }

    #[test]
    #[ignore = "requires imported Raw and Ampeg artwork"]
    fn installed_pedal_and_amp_switches() {
        for (key, count, hits) in [
            (c"raw", 5, &[(260., 290., 4, -1.), (480., 410., 4, -1.)][..]),
            (c"ampeg", 10, &[(156., 108., 3, 1.), (150., 148., 3, 0.), (790., 130., 9, -1.)][..]),
        ] {
            let (mut width, mut height) = (0, 0);
            unsafe {
                let panel = oa_classic_create(key.as_ptr(), &mut width, &mut height);
                assert!(!panel.is_null(), "{key:?}");
                let mut pixels = vec![0; (width * height * 16) as usize];
                let values = [0.; 10];
                assert_eq!(draw_classic(panel, &mut pixels, &values[..count - 1], -1), 0);
                assert_eq!(draw_classic(panel, &mut pixels, &values[..count], -1), 1);
                for &(x, y, expected, target) in hits {
                    let mut step = 0.;
                    assert_eq!(hit_classic(panel, x, y, &values[..count - 1], &mut step), -1);
                    assert_eq!(step, -1.);
                    assert_eq!(hit_classic(panel, x, y, &values[..count], &mut step), expected);
                    assert_eq!(step, target);
                }
                oa_classic_destroy(panel);
            }
        }
    }

    #[test]
    fn unavailable_classic_uses_builtin_face() {
        let (mut width, mut height) = (0, 0);
        unsafe {
            let panel = oa_classic_create(c"unknown".as_ptr(), &mut width, &mut height);
            assert!(panel.is_null());
            assert_eq!((width, height), (0, 0));
            oa_classic_destroy(panel);
        }
    }

    #[test]
    #[ignore = "requires imported optical artwork"]
    fn installed_optical_host_round_trip() {
        for key in [c"gray", c"grayst", c"silver", c"silverst", c"la2", c"la2st", c"la2a", c"la2ast"] {
            let (mut width, mut height) = (0, 0);
            unsafe {
                let panel = oa_classic_create(key.as_ptr(), &mut width, &mut height);
                assert!(!panel.is_null(), "{key:?}");
                assert_eq!((width, height), (950, 263));
                let mut pixels = vec![0; (width * height * 16) as usize];
                let mut values = [0.; 5];
                let short = pixels.len() - 1;
                assert_eq!(draw_classic(panel, &mut pixels[..short], &values, -1), 0);
                assert_eq!(draw_classic(panel, &mut pixels, &values, -1), 1);
                assert!(pixels.chunks_exact(4).all(|p| p[3] == 255));
                let mut step = 0.;
                let la2 = key == c"la2" || key == c"la2st";
                let y = if la2 { 178. } else { 154. };
                for (x, y, i) in [(678., y, 0), (272., y, 1)] {
                    assert_eq!(hit_classic(panel, x, y, &values, &mut step), i);
                    assert_eq!(step, -1.);
                }
                let emphasis = if key == c"la2a" || key == c"la2ast" {
                    -1
                } else if la2 {
                    2
                } else {
                    3
                };
                assert_eq!(hit_classic(panel, 148., 178., &values, &mut step), emphasis);
                assert_eq!(step, -1.);
                if la2 {
                    assert_eq!(hit_classic(panel, 98., 178., &values, &mut step), -1);
                } else {
                    for mode in [0., 1.] {
                        values[2] = mode;
                        assert_eq!(hit_classic(panel, 98., 178., &values, &mut step), 2);
                        assert_eq!(step, 1. - mode);
                    }
                }
                assert_eq!(hit_classic(panel, 800., 175., &values, &mut step), -2);
                assert_eq!(step, -1.);
                for (x, y) in [(475., 110.), (475., 197.), (800., 80.)] {
                    assert_eq!(hit_classic(panel, x, y, &values, &mut step), -1);
                }
                oa_classic_destroy(panel);
            }
        }
    }

    #[test]
    #[ignore = "requires imported 1176 Rev A, AE and Legacy artwork"]
    fn installed_fet_host_round_trip() {
        for key in [c"reva", c"revast", c"ae", c"aest", c"1176se", c"1176sest", c"lnst"] {
            let (mut width, mut height) = (0, 0);
            unsafe {
                let panel = oa_classic_create(key.as_ptr(), &mut width, &mut height);
                assert!(!panel.is_null(), "{key:?}");
                let legacy = key == c"1176se" || key == c"1176sest" || key == c"lnst";
                assert_eq!((width, height), (950, if legacy { 172 } else { 175 }));
                let mut pixels = vec![0; (width * height * 16) as usize];
                let values = [0.5; 5];
                assert_eq!(draw_classic(panel, &mut pixels, &values, 4), 1);
                let mut step = 0.;
                for (i, (x, y)) in [(136., 87.), (323., 87.), (475., 49.), (475., 125.)].into_iter().enumerate() {
                    assert_eq!(hit_classic(panel, x, y, &values, &mut step), i as i32);
                    assert_eq!(step, -1.);
                }
                for (i, y) in [129., 100., 71., 40.].into_iter().enumerate() {
                    assert_eq!(hit_classic(panel, 597., y, &values, &mut step), 4);
                    assert_eq!(step, if legacy { i as f32 / 4. } else { (i + 1) as f32 / 10. });
                }
                for (y, desired) in [(40., 0.), (129., 1.)] {
                    assert_eq!(hit_classic(panel, 834., y, &values, &mut step), -2, "{key:?}");
                    assert_eq!(step, desired);
                }
                for (x, y) in [(231., 49.), (231., 125.), (834., 72.), (834., 100.)] {
                    assert_eq!(hit_classic(panel, x, y, &values, &mut step), -1);
                }
                oa_classic_destroy(panel);
            }
        }
    }

    #[test]
    #[ignore = "requires imported Moog artwork for both power states"]
    fn moog_power_toggles_the_panel_and_filter_bypass_is_inert() {
        for (key, bypass_x) in [(c"moog", 399.), (c"moogst", 399.), (c"moogse", 361.), (c"moogsest", 361.)] {
            let (mut width, mut height, mut step) = (0, 0, 0.);
            unsafe {
                let panel = oa_classic_create(key.as_ptr(), &mut width, &mut height);
                assert!(!panel.is_null(), "{key:?}");
                let values = vec![0.5; (*panel).control_count()];
                assert_eq!(hit_classic(panel, bypass_x, 154., &values, &mut step), -1);
                assert_eq!(hit_classic(panel, 361., 243., &values, &mut step), -2);
                assert_eq!(step, -1.);
                let mut pixels = vec![0; (width * height * 16) as usize];
                assert_eq!(draw_classic(panel, &mut pixels, &values, -1), 1);
                let original = pixels.clone();
                assert_eq!(
                    oa_classic_render_values(
                        panel,
                        pixels.as_mut_ptr(),
                        pixels.len(),
                        values.as_ptr(),
                        values.len(),
                        -1,
                        1
                    ),
                    1
                );
                let changed = pixels.chunks_exact(4).zip(original.chunks_exact(4)).filter(|(a, b)| a != b).count();
                assert!(changed > 49 * 27 * 4, "{key:?}: expected dimmed backing");
                assert_eq!(draw_classic(panel, &mut pixels, &values, -1), 1);
                assert!(pixels == original, "{key:?}: stale redraw after re-enable");
                oa_classic_destroy(panel);
            }
        }
    }

    #[test]
    #[ignore = "requires imported Moog XL, Oxford and RealVerb-Pro artwork"]
    fn installed_native_artwork_host_round_trip() {
        for (mono, stereo, size, count, (x, y, index), power) in [
            (c"moogxl", c"moogxlst", (912, 503), 22, (656., 284., 2), Some((82., 361.))),
            (c"inflator", c"inflatorst", (447, 370), 7, (223., 338., 4), Some((356., 40.))),
            (c"envolution", c"envolutionst", (602, 449), 19, (495., 347., 18), Some((511., 38.))),
            (c"realverb", c"realverbst", (525, 523), 5, (405., 243., 0), None),
        ] {
            for key in [mono, stereo] {
                let (mut width, mut height) = (0, 0);
                unsafe {
                    let panel = oa_classic_create(key.as_ptr(), &mut width, &mut height);
                    assert!(!panel.is_null(), "{key:?}");
                    assert_eq!((width, height), size, "{key:?}");
                    let mut values = vec![0.; count];
                    let mut step = 0.;
                    let mut before = vec![0; (width * height * 16) as usize];
                    let mut after = vec![0; before.len()];
                    assert_eq!(draw_classic(panel, &mut before, &values[..count - 1], -1), 0, "{key:?}");
                    assert_eq!(draw_classic(panel, &mut before, &values, -1), 1, "{key:?}");
                    assert_eq!(hit_classic(panel, x, y, &values, &mut step), index as i32, "{key:?}");
                    if mono == c"moogxl" {
                        assert_eq!(step, 1. / 3., "{key:?}");
                        values[index] = step;
                        assert_eq!(hit_classic(panel, x, y, &values, &mut step), index as i32, "{key:?}");
                        assert_eq!(step, 2. / 3., "{key:?}");
                    } else {
                        assert_eq!(step, -1., "{key:?}");
                        values[index] = 1.;
                    }
                    assert_eq!(draw_classic(panel, &mut after, &values, -1), 1, "{key:?}");
                    assert!(before != after, "{key:?} parameter edit did not redraw the face");

                    if let Some((x, y)) = power {
                        assert_eq!(hit_classic(panel, x, y, &values, &mut step), -2, "{key:?}");
                        assert_eq!(step, -1., "{key:?}");
                        assert_eq!(
                            oa_classic_render_values(
                                panel,
                                before.as_mut_ptr(),
                                before.len(),
                                values.as_ptr(),
                                values.len(),
                                -1,
                                1,
                            ),
                            1,
                            "{key:?}"
                        );
                        assert!(before != after, "{key:?} bypass did not redraw the face");
                    } else {
                        for (index, y, span) in [(0, 243., 118.), (1, 279., 170.)] {
                            assert_eq!(oa_classic_horizontal_span(panel, 405., y), span, "{key:?} track {index}");
                            assert_eq!(hit_classic(panel, 405., y, &values, &mut step), index, "{key:?}");
                            assert_eq!(step, -1., "{key:?}");
                            assert_eq!(oa_classic_horizontal_span(panel, 476., y - 15.), 0., "{key:?} readout {index}");
                            assert_eq!(hit_classic(panel, 476., y - 15., &values, &mut step), index, "{key:?}");
                            assert_eq!(step, -1., "{key:?}");
                        }
                    }
                    oa_classic_destroy(panel);
                }
            }
        }
    }

    #[test]
    #[ignore = "requires imported artwork for both switch states"]
    fn native_bypass_only_changes_the_host_switch_and_lamp() {
        for (key, x, y) in [
            (c"la2", 801., 178.),
            (c"gray", 801., 178.),
            (c"silver", 801., 178.),
            (c"la2a", 800., 178.),
            (c"helios", 508., 44.),
            (c"eqp", 815., 198.),
            (c"neve88", 225., 652.),
            (c"neve88legacy", 376., 499.),
            (c"ae", 834., 129.),
            (c"reva", 834., 129.),
            (c"lnst", 834., 129.),
            (c"1176se", 834., 129.),
        ] {
            let (mut width, mut height, mut step) = (0, 0, 0.);
            unsafe {
                let panel = oa_classic_create(key.as_ptr(), &mut width, &mut height);
                assert!(!panel.is_null(), "{key:?}");
                let values = vec![0.5; (*panel).control_count()];
                assert_eq!(hit_classic(panel, x, y, &values, &mut step), -2, "{key:?}");
                let mut pixels = vec![0; (width * height * 16) as usize];
                assert_eq!(draw_classic(panel, &mut pixels, &values, -1), 1);
                let original = pixels.clone();
                assert_eq!(
                    oa_classic_render_values(
                        panel,
                        pixels.as_mut_ptr(),
                        pixels.len(),
                        values.as_ptr(),
                        values.len(),
                        -1,
                        1
                    ),
                    1
                );
                let changed = pixels.chunks_exact(4).zip(original.chunks_exact(4)).filter(|(a, b)| a != b).count();
                assert!(changed > 0 && changed < pixels.len() / 16, "{key:?} {changed}");
                assert_eq!(draw_classic(panel, &mut pixels, &values, -1), 1);
                assert!(pixels == original, "{key:?}: stale redraw after re-enable");
                oa_classic_destroy(panel);
            }
        }
    }

    #[test]
    fn host_round_trip() {
        let panel = oa_legacy_create();
        assert!(!panel.is_null());
        let mut pixels = vec![0; (SIZE.0 * SIZE.1 * 4) as usize];
        let mut step = 0.;
        unsafe {
            assert_eq!(oa_legacy_artwork(panel, 0), 0);
            assert_eq!(oa_legacy_hit(panel, 100, 145, &mut step), 0);
            assert_eq!(step, -1.);
            assert_eq!(oa_legacy_hit(panel, 414, 169, &mut step), 4);
            assert_eq!(step, 0.75);
            assert_eq!(oa_legacy_hit(panel, -1, 50, &mut step), -1);
            assert_eq!(oa_legacy_render(panel, pixels.as_mut_ptr(), &DEFAULTS, f32::NAN, -1), 1);
            assert_eq!(oa_legacy_render(panel, std::ptr::null_mut(), &DEFAULTS, 0., 0), 0);
            let original = pixels.clone();
            pixels.resize(4 * original.len(), 0);
            let mut draw =
                |len, w, h| oa_legacy_render_sized(panel, pixels.as_mut_ptr(), len, w, h, &DEFAULTS, f32::NAN, -1, 0);
            assert_eq!(draw(original.len(), 1640, 560), 0);
            assert_eq!(draw(4 * original.len(), u32::MAX, u32::MAX), 0);
            assert_eq!(draw(4 * original.len(), 1640, 560), 1);
            assert!(pixels.chunks_exact(4).all(|p| p[3] == 255));
            assert_eq!(oa_legacy_hit(panel, 414, 169, &mut step), 4);
            assert_eq!(step, 0.75);
            pixels.truncate(original.len());
            assert_eq!(oa_legacy_render(panel, pixels.as_mut_ptr(), &DEFAULTS, f32::NAN, -1), 1);
            assert!(pixels == original);
            oa_legacy_destroy(panel);
        }
        assert!(pixels.chunks_exact(4).all(|p| p[3] == 255));
    }
}
