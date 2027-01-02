use houston::{Appearance, ImageCache, Rect, Resources};
use plugin_ui::neve::{NevePanel, NeveStripPanel};
use rack::{Assets, Control, Draw, Ui};
use std::sync::Arc;

#[test]
#[ignore = "requires both 88RS specs and their imported artwork"]
fn installed_neve_five_control_console_keeps_its_eq_bank() {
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
        let Draw::Image { key, .. } = &ui.list.items[0] else { panic!("missing EQ face") };
        let idle = assets.images.get(key).unwrap();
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
        // The small artwork toggle and the two named EQ buttons share
        // actions. Check the actual click positions, not insertion order.
        for (x, y, step) in [(227., eq_y, 1), (693., 35., 0), (764., 35., 1)] {
            let hit = ui
                .hits
                .iter()
                .rev()
                .find(|h| h.rect.contains(face.x + x * 0.5, face.y + y * 0.5))
                .expect("clickable EQ switch");
            assert_eq!(hit.id.control, Control::PluginStep(4, step));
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

    // Two generations can overlap while an editor is being replaced.
    let resources = Resources { root: root.clone(), console_version: None };
    let assets = Assets::from_parts(resources.clone(), Appearance::default(), Arc::new(ImageCache::new(resources)));
    let mut ui = Ui::new(&assets);
    let mut draw = |panel: &NevePanel| {
        panel.build(&mut ui, Rect::new(0., 0., 820., 545.), &"/input".into(), [0.; 5], -1);
        let Some(Draw::Image { key, .. }) = ui.list.items.last() else { panic!("missing EQ face") };
        key.clone()
    };
    let first = draw(&panel);
    let revision = assets.images.runtime_revision(&first);
    assert_eq!(draw(&panel), first);
    assert_eq!(assets.images.runtime_revision(&first), revision);
    base.fill(Color::BLACK);
    base.save_png(images.join("base@2x.png")).unwrap();
    let replacement = load().unwrap();
    let second = draw(&replacement);
    assert_ne!(first, second);
    assert!(assets.images.get(&first).unwrap().rgba == frame.rgba);
    assert!(assets.images.get(&second).unwrap().rgba != frame.rgba);
    drop(panel);
    assert_eq!(assets.images.runtime_revision(&first), 0);
    assert_ne!(assets.images.runtime_revision(&second), 0);
    drop(replacement);
    assert_eq!(assets.images.runtime_revision(&second), 0);

    spec["parameters"][0]["name"] = json!("LF Freq");
    fs::write(&file, spec.to_string()).unwrap();
    assert!(load().is_none());
    fs::remove_dir_all(&root).unwrap();
}

#[test]
#[ignore = "requires both 88RS specs and their imported artwork"]
fn installed_neve_full_strip_console_and_host_agree_on_every_control() {
    let catalog: serde_json::Value = serde_json::from_str(include_str!("../../../../vst3/classics.json")).unwrap();
    let resources = Resources { root: "/nonexistent".into(), console_version: None };
    let assets = Assets::from_parts(resources.clone(), Appearance::default(), Arc::new(ImageCache::new(resources)));
    for (legacy, key, size, count) in [(false, "neve88", (451, 700), 39), (true, "neve88legacy", (450, 545), 38)] {
        let console = NeveStripPanel::locate(legacy).expect("extended Console strip");
        let host = NeveStripPanel::locate_host(legacy).expect("VST3 strip");
        assert_eq!(host.control_count(), count);
        assert_eq!(host.size(), size);
        assert_eq!(console.size(), size);
        let face = Rect::new(0., 0., size.0 as f32, size.1 as f32);
        let power = host.power_rect(face).unwrap();
        assert_eq!(console.power_rect(face), Some(power));
        let mut values = vec![0.; count];
        let (x, y) = power.center();
        assert_eq!(host.hit_values(x, y, &values), None);
        if !legacy {
            for (x, y) in [(42., 21.), (48., 74.), (103., 109.), (107., 330.)] {
                assert_eq!(host.hit_values(x, y, &values), None);
            }
        }
        let bank = &catalog[key];
        let ordinals =
            bank["ordinals"].as_array().unwrap().iter().map(|k| (k.as_u64().unwrap() as u16, 0.)).collect::<Vec<_>>();
        let mut ui = Ui::new(&assets);
        let hits = console.build_power(&mut ui, face, &ordinals, true).unwrap();
        assert!(ui.hits.is_empty());
        assert_eq!(hits.len(), count);
        let idle = host.render_power(&values, -1, true);
        assert_eq!((idle.width, idle.height), (2 * size.0, 2 * size.1));
        let changed = |r: Rect, next: &houston::ImageData| {
            (2 * r.y as usize..2 * r.max_y() as usize).any(|row| {
                let start = 4 * (row * idle.width as usize + 2 * r.x as usize);
                let end = start + 8 * r.w as usize;
                idle.rgba[start..end] != next.rgba[start..end]
            })
        };
        let bypassed = host.render_power(&values, -1, false);
        assert!(changed(power, &bypassed));
        let meters = if legacy {
            vec![(106., 444., 27), (40., 444., 27 << 5)]
        } else {
            vec![(318., 26., 27), (348., 26., 27 << 5), (408., 26., 27 << 10), (76., 43., 1 << 15)]
        };
        for &(x, y, bits) in &meters {
            let image = host.render_meter(&values, -1, true, bits + 1);
            let mut view = Ui::new(&assets);
            assert_eq!(console.build_meter(&mut view, face, &ordinals, true, bits + 1).unwrap(), hits);
            for &(mx, my, other) in &meters {
                let (w, h) = if my == 43. {
                    (46., 21.)
                } else if legacy {
                    (25., 70.)
                } else {
                    (17., 57.)
                };
                let rect = Rect::new(mx, my, w, h);
                assert_eq!(changed(rect, &image), bits == other, "{key} meter at {x},{y}");
                let index = view.list.items.iter().find_map(|d| match d {
                    rack::Draw::Image { dst, frame: Some(f), .. } if dst.x == mx && dst.y == my => Some(f.index),
                    _ => None,
                });
                assert_eq!(
                    index,
                    Some(if bits != other {
                        0
                    } else if my == 43. {
                        1
                    } else {
                        27
                    })
                );
            }
            assert!(bypassed.rgba == host.render_meter(&values, -1, false, bits + 1).rgba);
        }
        for i in 0..count {
            let rect = hits.iter().find(|(_, k)| *k == i).unwrap().0;
            let (x, y) = rect.center();
            let toggle = bank["maxima"][i] == 1;
            assert_eq!(host.hit_values(x, y, &values), Some((i as i32, if toggle { 1. } else { -1. })));
            assert!(!changed(rect, &bypassed), "{key} bypass changed control {i}");
            values[i] = 1.;
            assert_eq!(host.hit_values(x, y, &values), Some((i as i32, if toggle { 0. } else { -1. })));
            let edited = host.render_power(&values, -1, true);
            assert!(changed(rect, &edited), "{key} unchanged control {i}");
            assert!(!changed(power, &edited), "{key} control {i} changed power");
            values[i] = 0.;
        }
        assert!(idle.rgba == host.render_power(&values, -1, true).rgba);
        assert!(host.hit_values(254., 130., &values[..5]).is_none());
        assert!(console.build_power(&mut ui, face, &[(if legacy { 38 } else { 44 }, 1.)], true).is_none());
    }
}
