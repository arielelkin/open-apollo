//! Exercise the XL recipe without shipping any plug-in artwork.
use oa_assets::plugins::recipe::{Op, RecipeFile};

fn xl() -> RecipeFile {
    serde_json::from_str(include_str!("../data/plugin-recipes/moog_multimode_filter_xl.json")).unwrap()
}

#[test]
fn xl_uses_complete_switch_frames() {
    let recipe = xl();
    for (suffix, resource, w, h) in [("8165_3", "10/8165/1033", 56, 84), ("8166_6", "10/8166/1033", 28, 84)] {
        let sprite = &recipe.sprites[&format!("moog_multimode_filter_xl_{suffix}")];
        let [Op::Load { blob: Some(blob), .. }, Op::Crop { bx }, Op::Lanczos2x] = sprite.build.as_deref().unwrap()
        else {
            panic!("expected adjacent off and on frames")
        };
        assert_eq!(recipe.blobs[blob].res.as_deref(), Some(resource));
        assert_eq!(*bx, [0, 0, w, h]);
    }
}

#[test]
fn xl_slope_and_step_indicators_use_lamp_art() {
    let recipe = xl();
    let lamp = |part: &[Op], expected| {
        let [Op::Load { blob: Some(blob), .. }, Op::Crop { bx }] = part else { panic!("missing lamp") };
        assert_eq!(recipe.blobs[blob].res.as_deref(), Some("10/8163/1033"));
        assert_eq!(*bx, expected);
    };
    for i in 0..4 {
        let sprite = &recipe.sprites[&format!("G_moog_multimode_filter_xl_p23_r{i}")];
        let [Op::Stack { parts, .. }, Op::Lanczos2x] = sprite.build.as_deref().unwrap() else { panic!() };
        assert_eq!(parts.len(), 4);
        for (frame, part) in parts.iter().enumerate() {
            lamp(part, [2, if frame == i { 52 } else { 27 }, 16, 16]);
        }
    }
    let row = &recipe.sprites["P_moog_xl_step_row"];
    let [Op::Stack { parts, .. }, Op::Lanczos2x] = row.build.as_deref().unwrap() else { panic!() };
    assert_eq!(parts.len(), 17);
    assert!(matches!(parts[0].as_slice(), [Op::Canvas { rgba: [0, 0, 0, 0], .. }]));
    for (i, part) in parts[1..].iter().enumerate() {
        let [Op::Canvas { .. }, Op::Paste { src, at, .. }] = part.as_slice() else { panic!() };
        assert_eq!(*at, [29 * i as i64, 0]);
        lamp(src, [0, 50, 20, 25]);
    }
}
