//! No device, display, backend, spec collection or artwork required.
use houston::{Appearance, ImageCache, Resources};
use plugin_ui::legacy::{DEFAULTS, EFFECT, LegacyEditor, LegacyPanel, SIZE};
use plugin_ui::{Content, MockEvent, PluginWindow};
use rack::{Action, Assets, Control, ControlId, Ui};
use std::sync::Arc;

#[test]
fn legacy_panel_tracks_parameters_and_needle() {
    let mut panel = LegacyPanel::new();
    let idle = panel.render(DEFAULTS, f32::NAN, -1);
    assert_eq!((idle.width, idle.height), SIZE);
    assert_eq!(idle.rgba.len(), 820 * 280 * 4);
    assert!(idle.rgba.chunks_exact(4).all(|p| p[3] == 255));
    for i in 0..5 {
        let mut values = DEFAULTS;
        values[i] = 1.;
        assert!(idle.rgba != panel.render(values, f32::NAN, -1).rgba);
    }
    let left = panel.render(DEFAULTS, 0., -1);
    let right = panel.render(DEFAULTS, 1., -1);
    assert!(idle.rgba != left.rgba && left.rgba != right.rgba);
    // Compare the last row of the glass, away from the caption and tick marks.
    // The needle should meet the bezel throughout the sweep, then disappear.
    let row = 195 * SIZE.0 as usize;
    let glass = (row + 650) * 4..(row + 710) * 4;
    let center = panel.render(DEFAULTS, 0.5, -1);
    for image in [&left, &center, &right] {
        assert_ne!(idle.rgba[glass.clone()], image.rgba[glass.clone()]);
    }
    assert!(!panel.set_artwork(false));
    assert!(idle.rgba == panel.render(DEFAULTS, f32::NAN, -1).rgba);
}

#[test]
fn scaled_console_hits_and_vst3_hits_make_the_same_edits() {
    let resources = Resources { root: "/nonexistent".into(), console_version: None };
    let assets = Assets::from_parts(resources.clone(), Appearance::default(), Arc::new(ImageCache::new(resources)));
    let mut ui = Ui::new(&assets);
    let conventional = PluginWindow::open("/slot", EFFECT, "Insert", None, None, false);
    assert!(matches!(conventional.content, Content::Generic(_)));
    let mut face = LegacyEditor::new("/slot".into(), None);
    assert!(face.meter_query().is_none());
    let mut p = LegacyEditor::preview();
    let native = LegacyPanel::new();
    let (w, h) = face.size(&p, 0.75);
    let editor = houston::Rect::new(13., 17., w, h);
    face.build(&mut ui, editor, &p, true);
    assert_eq!((editor.w, editor.h), (615., 210.));
    let id = |control| ControlId { strip: "/slot".into(), control };
    for (i, x) in [100., 510., 218., 324.].into_iter().enumerate() {
        let point = ui.hit_rect(&id(Control::PluginParam(i as u16))).unwrap();
        assert!(point.contains(editor.x + 0.75 * x, editor.y + 0.75 * 145.));
        assert_eq!(native.hit(x, 145.), Some((i as i32, -1.)));
    }
    assert!(native.hit(580., 140.).is_none());
    for i in 0..5 {
        let y = 97. + 24. * i as f32;
        let button = id(Control::PluginStep(4, i));
        assert!(ui.hit_rect(&button).unwrap().contains(editor.x + 0.75 * 414., editor.y + 0.75 * y));
        let (_, v) = native.hit(414., y).unwrap();
        assert_eq!(v, i as f32 / 4.);
        p.events.clear();
        assert!(face.apply(&Action::Tap(button), &mut p));
        assert_eq!(p.events, [MockEvent::Begin, MockEvent::Set(4, v as f64), MockEvent::End]);
    }
    let knob = id(Control::PluginParam(1));
    for a in [Action::GestureBegin(knob.clone()), Action::Set(knob.clone(), 0.18), Action::GestureEnd(knob)] {
        assert!(face.apply(&a, &mut p));
    }
    assert_eq!(p.value(1), Some(0.18));
    assert_eq!(p.depth, 0);
    let other = PluginWindow::open("/slot", "UAD UA 1176LN Rev E", "Insert", None, None, false);
    assert!(matches!(other.content, Content::Generic(_)));
}

#[test]
fn calibrated_gr_only_and_discard_non_gr_replies() {
    use plugin_ui::{MockParam, PluginSpec};
    use serde_json::json;
    let spec: PluginSpec = serde_json::from_value(json!({
        "schema":2, "effectName":EFFECT,"namePattern":EFFECT,
        "size":{"w":820,"h":280},
        "meterSources":{"meter0":{"vendorSpecificFloat":45,"calibration":[[0,0],[1,0.75]]}}
    }))
    .unwrap();
    let mut editor = LegacyEditor::new("/slot".into(), Some(Arc::new(spec)));
    let q = editor.meter_query().unwrap();
    assert_eq!(q, "/slot/VendorSpecific/value?floats=45");
    let resources = Resources { root: "/nonexistent".into(), console_version: None };
    let assets = Assets::from_parts(resources.clone(), Appearance::default(), Arc::new(ImageCache::new(resources)));
    let mut params = LegacyEditor::preview();
    for name in ["Meter", "Power"] {
        params.params.push(MockParam { name: name.into(), value: 1., steps: vec![] });
    }
    let draw = |editor: &LegacyEditor, p: &plugin_ui::MockParams| {
        let (w, h) = editor.size(p, 1.);
        editor.build(&mut Ui::new(&assets), houston::Rect::new(0., 0., w, h), p, true);
        assets.images.get("runtime:plugin//slot/legacy/").unwrap()
    };
    let idle = draw(&editor, &params);
    assert!(editor.ingest(&q, &json!("3f800000"), &params));
    let live = draw(&editor, &params);
    assert!(idle.rgba != live.rgba);
    assert!(live.rgba == LegacyPanel::new().render(DEFAULTS, 0.75, -1).rgba);
    params.params[5].value = 0.;
    assert!(editor.ingest(&q, &json!("3f800000"), &params));
    params.params[5].value = 1.;
    assert!(idle.rgba == draw(&editor, &params).rgba);
}

#[test]
#[ignore = "requires the local Legacy spec and ten imported sprites"]
fn installed_legacy() {
    let mut panel = LegacyPanel::new();
    let original = panel.render(DEFAULTS, f32::NAN, -1);
    assert!(panel.set_artwork(true));
    for (i, (x, y)) in [(125., 125.), (280., 125.), (410., 92.), (410., 160.)].into_iter().enumerate() {
        assert_eq!(panel.hit(x, y), Some((i as i32, -1.)));
    }
    for (i, (x, y)) in [(510., 161.), (510., 134.), (510., 107.), (510., 79.), (550., 220.)].into_iter().enumerate() {
        assert_eq!(panel.hit(x, y), Some((4, i as f32 / 4.)));
    }
    assert_eq!(panel.hit(712., 100.), None);
    assert_eq!(panel.hit(712., 85.), Some((-2, 0.)));
    assert_eq!(panel.hit(712., 161.), Some((-2, 1.)));
    assert_eq!(panel.hit(610., 115.), None);
    let idle = panel.render(DEFAULTS, f32::NAN, -1);
    let left = panel.render(DEFAULTS, 0., -1);
    let right = panel.render(DEFAULTS, 1., -1);
    assert!(idle.rgba != original.rgba && left.rgba != right.rgba);
    assert!(!panel.set_artwork(false));
    assert!(panel.render(DEFAULTS, f32::NAN, -1).rgba == original.rgba);
}

#[test]
#[ignore = "requires the local Legacy spec and ten imported sprites"]
fn installed_legacy_console() {
    let lib = plugin_ui::PluginSpecLibrary::locate().unwrap();
    let resources = Resources { root: lib.folder.clone(), console_version: None };
    let assets = Assets::from_parts(resources.clone(), Appearance::default(), Arc::new(ImageCache::new(resources)));
    lib.attach(&assets.images);
    let spec = lib.spec_for_effect(EFFECT).unwrap();
    let mut params = plugin_ui::MockParams::from_spec(&spec);
    let conventional = PluginWindow::open("/slot", EFFECT, "Insert", Some(&lib), None, false);
    assert!(matches!(conventional.content, Content::Spec(_)));
    let mut editor = LegacyEditor::new("/slot".into(), Some(spec));
    editor.offer_artwork(&lib);
    assert!(editor.offers_artwork() && editor.has_artwork());
    let id = |control| ControlId { strip: "/slot".into(), control };
    let button = id(Control::PluginElement(0));
    let mut ui = Ui::new(&assets);
    let (w, h) = editor.size(&params, 0.75);
    let rect = houston::Rect::new(10., 20., w, h);
    editor.build(&mut ui, rect, &params, true);
    assert!(ui.hit_rect(&button).is_none());
    let raster = || assets.images.get("runtime:plugin//slot/legacy/").unwrap();
    let imported = raster();
    let hit =
        |control, x: f32, y: f32| ui.hit_rect(&id(control)).unwrap().contains(rect.x + 0.75 * x, rect.y + 0.75 * y);
    assert!(hit(Control::PluginParam(2), 410., 92.));
    assert!(!hit(Control::PluginParam(2), 218., 145.));
    assert!(hit(Control::PluginStep(4, 4), 550., 220.));
    let query = editor.meter_query().unwrap();
    assert!(editor.ingest(&query, &serde_json::json!("3f800000"), &params));
    let draw = |editor: &LegacyEditor, params: &plugin_ui::MockParams, power: bool| {
        editor.build(&mut Ui::new(&assets), rect, params, power);
        raster()
    };
    assert!(draw(&editor, &params, true).rgba != imported.rgba);
    let bypass = draw(&editor, &params, false);
    params.params[6].value = 0.;
    assert!(bypass.rgba == draw(&editor, &params, true).rgba);
    params.params[6].value = 1.;
    params.params[5].value = 0.;
    assert!(draw(&editor, &params, true).rgba != imported.rgba);
    params.params[5].value = 1.;
    editor.apply(&Action::Tap(button), &mut params);
    assert!(editor.ingest(&query, &serde_json::Value::Null, &params));
    let original = draw(&editor, &params, true);
    assert!(original.rgba != imported.rgba);
    assert!(params.events.is_empty());
    editor.apply(&Action::Tap(id(Control::PluginElement(0))), &mut params);
    assert!(imported.rgba == draw(&editor, &params, true).rgba);

    // GR must restore the row that disabled processing, not toggle
    // the already live slot. The generic mixer has both independent rows.
    for (row, step) in [(5, 3), (6, 1)] {
        params.params[row].value = 0.;
        let mut frame = Ui::new(&assets);
        editor.build(&mut frame, rect, &params, true);
        let gr = frame
            .hits
            .iter()
            .rev()
            .find(|h| h.rect.contains(rect.x + 0.75 * 712., rect.y + 0.75 * 85.))
            .expect("clickable GR");
        assert_eq!(gr.id, id(Control::PluginStep(row as u16, step)));
        editor.apply(&Action::Tap(gr.id.clone()), &mut params);
        assert_eq!(params.params[row].value, 1.);
    }
    let physical = LegacyEditor::for_input("/input".into());
    let mut ui = Ui::new(&assets);
    let face = houston::Rect::new(rect.x, rect.y, 615., 210.);
    physical.build_with_needle(&mut ui, face, &LegacyEditor::preview(), true, f32::NAN);
    assert_eq!(ui.hits.len(), 9);
    assert!(
        ui.hits.iter().all(|h| matches!(h.id.control, Control::PluginParam(0..=3) | Control::PluginStep(4, 0..=4)))
    );
    assert!(ui.hits[2].rect.contains(rect.x + 0.75 * 410., rect.y + 0.75 * 92.));
    assert!(assets.images.get("runtime:panel/input-1176/").unwrap().rgba == imported.rgba);
}
