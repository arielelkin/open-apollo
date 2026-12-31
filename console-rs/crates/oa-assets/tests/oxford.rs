use oa_assets::plugins::recipe::{Book, Op, RecipeFile};
use oa_assets::plugins::run::Runner;

#[test]
fn oxford_faders_reach_both_ends_without_frame_bleed() {
    for (json, ids, w, h) in [
        (
            include_str!("../data/plugin-recipes/oxford_inflator.json"),
            &["F_Oxford-Inflator_p0_0", "F_Oxford-Inflator_p1_0", "F_Oxford-Inflator_p2_0", "F_Oxford-Inflator_p3_0"][..],
            76,
            528,
        ),
        (
            include_str!("../data/plugin-recipes/oxford_envolution.json"),
            &["R_Oxford-Envolution_p26_fader"][..],
            100,
            416,
        ),
    ] {
        let recipe: RecipeFile = serde_json::from_str(json).unwrap();
        let book = Book::new(vec![recipe]).unwrap();
        let paths = Default::default();
        let mut runner = Runner::new(&book, &paths);
        for id in ids {
            let mut ops = book.sprite(id).unwrap().1.build.clone().unwrap();
            let Op::Slide { thumb, .. } = &mut ops[0] else { panic!("expected moving thumb") };
            // Replace the DLL sheet with an opaque marker and retain the crop.
            assert!(matches!(thumb[0], Op::Load { .. }));
            thumb[0] = Op::Canvas { w: 108, h: 720, rgba: [50, 60, 70, 255] };
            let strip = runner.pipeline(&ops, 0, 0).unwrap();
            assert_eq!((strip.w, strip.h), (w, h * 33));
            let x = w / 2;
            assert_eq!(strip.pixel(x, 0)[3], 0);
            assert_eq!(strip.pixel(x, h - 1)[3], 255);
            assert_eq!(strip.pixel(x, h)[3], 0);
            assert_eq!(strip.pixel(x, h * 16 + h / 2)[3], 255);
            assert_eq!(strip.pixel(x, h * 32)[3], 255);
            assert_eq!(strip.pixel(x, h * 33 - 1)[3], 0);
        }
    }
}
