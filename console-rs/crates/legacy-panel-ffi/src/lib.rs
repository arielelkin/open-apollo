//! Single-threaded host adapter. See legacy.h for the buffer sizes and ownership contract.
use plugin_ui::legacy::{LegacyPanel, SIZE};
use plugin_ui::neve::NevePanel;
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
        oa_legacy_render_sized(panel, rgba, (SIZE.0 * SIZE.1 * 4) as usize, SIZE.0, SIZE.1, values, needle, active)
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
) -> i32 {
    let (Some(panel), Some(values)) = (unsafe { (panel.as_mut(), values.as_ref()) }) else { return 0 };
    if rgba.is_null() || u64::from(width) * u64::from(height) > (capacity / 4) as u64 {
        return 0;
    }
    catch_unwind(AssertUnwindSafe(|| {
        if !panel.resize((width, height)) {
            return 0;
        }
        let image = panel.render(*values, needle, active);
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

/// # Safety
/// Supply writable storage for the logical height of a successfully loaded panel.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn oa_neve_create(legacy: i32, height: *mut u32) -> *mut NevePanel {
    let Some(height) = (unsafe { height.as_mut() }) else { return std::ptr::null_mut() };
    catch_unwind(AssertUnwindSafe(|| {
        let Some(panel) = NevePanel::locate(legacy != 0) else { return std::ptr::null_mut() };
        *height = panel.size().1;
        Box::into_raw(Box::new(panel))
    }))
    .unwrap_or(std::ptr::null_mut())
}

/// # Safety
/// Pass a live oa_neve_create handle exactly once, or null.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn oa_neve_destroy(panel: *mut NevePanel) {
    if !panel.is_null() {
        unsafe { drop(Box::from_raw(panel)) }
    }
}

/// # Safety
/// Use an exclusive live handle and disjoint buffers for five input floats and capacity output bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn oa_neve_render(
    panel: *const NevePanel,
    rgba: *mut u8,
    capacity: usize,
    values: *const [f32; 5],
    active: i32,
) -> i32 {
    let (Some(panel), Some(values)) = (unsafe { (panel.as_ref(), values.as_ref()) }) else { return 0 };
    let (width, height) = panel.size();
    if rgba.is_null() || capacity < (width * height * 16) as usize {
        return 0;
    }
    catch_unwind(AssertUnwindSafe(|| {
        let image = panel.render(*values, active);
        unsafe { std::ptr::copy_nonoverlapping(image.rgba.as_ptr(), rgba, image.rgba.len()) };
        1
    }))
    .unwrap_or(0)
}

/// # Safety
/// Use a live handle and writable output float.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn oa_neve_hit(panel: *const NevePanel, x: i32, y: i32, eq_in: i32, choice: *mut f32) -> i32 {
    let (Some(panel), Some(choice)) = (unsafe { (panel.as_ref(), choice.as_mut()) }) else { return -1 };
    let (index, step) = panel.hit(x as f32, y as f32, eq_in != 0).unwrap_or((-1, -1.));
    *choice = step;
    index
}

#[cfg(test)]
mod tests {
    use super::*;
    use plugin_ui::legacy::{DEFAULTS, SIZE};

    #[test]
    #[ignore = "requires both 88RS specs and their imported artwork"]
    fn installed_neve_host_round_trip() {
        for (legacy, expected, eq_y) in [(0, 700, 22), (1, 545, 44)] {
            let mut height = 0;
            let mut step = -1.;
            unsafe {
                let panel = oa_neve_create(legacy, &mut height);
                assert!(!panel.is_null());
                assert_eq!(height, expected);
                let mut pixels = vec![0; 820 * height as usize * 16];
                let values = [0.5, 0.5, 0.5, 0.5, 0.];
                assert_eq!(oa_neve_render(panel, pixels.as_mut_ptr(), pixels.len() - 1, &values, -1), 0);
                assert_eq!(oa_neve_render(panel, pixels.as_mut_ptr(), pixels.len(), &values, -1), 1);
                assert!(pixels.chunks_exact(4).all(|p| p[3] == 255));
                assert_eq!(oa_neve_hit(panel, 254, 490, 0, &mut step), 0);
                assert_eq!(step, -1.);
                assert_eq!(oa_neve_hit(panel, 227, eq_y, 0, &mut step), 4);
                assert_eq!(step, 1.);
                assert_eq!(oa_neve_hit(panel, 227, eq_y, 1, &mut step), 4);
                assert_eq!(step, 0.);
                assert_eq!(oa_neve_hit(panel, 40, 100, 1, &mut step), -1);
                oa_neve_destroy(panel);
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
                |len, w, h| oa_legacy_render_sized(panel, pixels.as_mut_ptr(), len, w, h, &DEFAULTS, f32::NAN, -1);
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
