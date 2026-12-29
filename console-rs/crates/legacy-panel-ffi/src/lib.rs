//! Single-threaded host adapter. See legacy.h for the buffer sizes and ownership contract.
use plugin_ui::legacy::LegacyPanel;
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
/// Use a live handle and disjoint buffers for five input floats and 820 * 280 * 4 output bytes.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn oa_legacy_render(
    panel: *const LegacyPanel,
    rgba: *mut u8,
    values: *const [f32; 5],
    needle: f32,
    active: i32,
) -> i32 {
    let (Some(panel), Some(values)) = (unsafe { (panel.as_ref(), values.as_ref()) }) else { return 0 };
    if rgba.is_null() {
        return 0;
    }
    catch_unwind(AssertUnwindSafe(|| {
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

#[cfg(test)]
mod tests {
    use super::*;
    use plugin_ui::legacy::{DEFAULTS, SIZE};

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
            oa_legacy_destroy(panel);
        }
        assert!(pixels.chunks_exact(4).all(|p| p[3] == 255));
    }
}
