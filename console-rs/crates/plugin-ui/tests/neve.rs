use houston::{Appearance, ImageCache, Rect, Resources};
use plugin_ui::neve::NevePanel;
use rack::{Assets, Control, Ui};
use std::sync::Arc;

#[test]
#[ignore = "requires both 88RS specs and their imported artwork"]
fn installed_neve_console_and_vst3_only_edit_five_controls() {
    let resources = Resources { root: "/nonexistent".into(), console_version: None };
    let assets = Assets::from_parts(resources.clone(), Appearance::default(), Arc::new(ImageCache::new(resources)));
    for (legacy, height, y, eq_y) in
        [(true, 545, [497., 392., 242., 137.], 44.), (false, 700, [484., 379., 229., 123.], 22.)]
    {
        let panel = NevePanel::locate(legacy).expect("88RS artwork");
        assert_eq!(panel.size(), (820, height));
        let face = Rect::new(33., 29., 410., height as f32 / 2.);
        let mut ui = Ui::new(&assets);
        let defaults = [0.5, 0.5, 0.5, 0.5, 0.];
        panel.build(&mut ui, face, &"/input".into(), defaults, -1);
        assert_eq!(ui.hits.len(), 7);
        let idle = assets.images.get("runtime:panel/88rs/art").unwrap();
        for (i, y) in y.into_iter().enumerate() {
            assert_eq!(ui.hits[i].id.control, Control::PluginParam(i as u16));
            assert!(ui.hits[i].rect.contains(face.x + 127., face.y + y * 0.5));
            assert_eq!(panel.hit(254., y, false), Some((i as i32, -1.)));
            let mut values = defaults;
            values[i] = 1.;
            let changed = panel.render(values, -1);
            // The knob sprite itself must change, independently of the readout.
            assert!((y as usize * 2 - 30..y as usize * 2 + 30).any(|row| {
                let p = (row * idle.width as usize + 478) * 4;
                idle.rgba[p..p + 240] != changed.rgba[p..p + 240]
            }));
        }
        for (i, step) in [0, 1, 1].into_iter().enumerate() {
            assert_eq!(ui.hits[4 + i].id.control, Control::PluginStep(4, step));
        }
        assert_eq!(panel.hit(227., eq_y, false), Some((4, 1.)));
        assert_eq!(panel.hit(227., eq_y, true), Some((4, 0.)));
        for (x, y) in [(42., 28.), (97., 84.), (198., 183.), (376., 272.), (374., 639.)] {
            assert_eq!(panel.hit(x, y, false), None);
            assert!(!ui.hits.iter().any(|h| h.rect.contains(face.x + x * 0.5, face.y + y * 0.5)));
        }
    }
}

#[test]
fn no_five_control_face_with_missing_art_or_incompatible_bindings() {
    use plugin_ui::PluginSpecLibrary;
    use serde_json::json;
    use std::fs;
    use tiny_skia::{Color, Pixmap};

    let root = std::env::temp_dir().join(format!("plugin-ui-neve-{}", std::process::id()));
    let images = root.join("Images");
    fs::create_dir_all(&images).unwrap();
    let mut spec = json!({
        "schema":2, "effectName":"UAD Neve 88RS Legacy", "namePattern":"Neve 88RS Legacy",
        "size":{"w":450, "h":545}, "background":"base", "parameters":[], "elements":[]
    });
    for (i, (name, ordinal)) in
        [("LF Gain", 16), ("LMF Gain", 20), ("HMF Gain", 23), ("HF Gain", 26), ("EQ Enable", 15), ("Output", 37)]
            .into_iter()
            .enumerate()
    {
        let switch = ordinal == 15;
        let mut p = json!({"index":ordinal, "name":name, "default":0.0});
        if switch {
            p["steps"] = json!(["Off", "On"]);
        }
        spec["parameters"].as_array_mut().unwrap().push(p);
        spec["elements"].as_array_mut().unwrap().push(json!({
            "id":name, "param":ordinal, "kind":if switch {"switch"} else {"knob"},
            "x":40 + i * 60, "y":130,"w":40, "h":40, "sprite":"dial", "frames":2,
        }));
    }
    let file = root.join("PluginSpec_test.json");
    fs::write(&file, spec.to_string()).unwrap();
    let load = || NevePanel::load(&PluginSpecLibrary::open_with_art(&root, &root).unwrap(), true);
    let mut base = Pixmap::new(900, 1090).unwrap();
    base.fill(Color::WHITE);
    base.save_png(images.join("base@2x.png")).unwrap();
    assert!(load().is_none());

    let mut dial = Pixmap::new(80, 160).unwrap();
    dial.fill(Color::WHITE);
    dial.save_png(images.join("dial@2x.png")).unwrap();
    let panel = load().unwrap();
    let frame = panel.render([0.; 5], -1);
    // Compare white knobs after composition. The unsupported Output is dim.
    let red = |x: usize| frame.rgba[4 * (300 * frame.width as usize + 2 * x)];
    assert!(red(360) < red(60));
    assert_eq!(panel.hit(60., 150., false), Some((0, -1.)));
    assert_eq!(panel.hit(360., 150., false), None);

    spec["parameters"][0]["name"] = json!("LF Freq");
    fs::write(&file, spec.to_string()).unwrap();
    assert!(load().is_none());
    fs::remove_dir_all(&root).unwrap();
}
