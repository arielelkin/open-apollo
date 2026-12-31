use oa_assets::plugins::recipe::{Book, Op, RecipeFile};
use oa_assets::plugins::run::Runner;

#[test]
fn diffusion_handle_preserves_the_scale_and_moves_54_points() {
    let recipe: RecipeFile = serde_json::from_str(include_str!("../data/plugin-recipes/realverb_pro.json")).unwrap();
    let mut ops = recipe.sprites["P_realverb_pro_diffusion_box"].build.clone().unwrap();
    let Op::Load { blob: Some(ref blob), .. } = ops[0] else { panic!("expected panel resource") };
    assert_eq!(recipe.blobs[blob].res.as_deref(), Some("10/1503/1033"));
    // A solid test plate makes leftover pixels from inside the handle visible.
    ops[0] = Op::Canvas { w: 525, h: 523, rgba: [12, 150, 34, 255] };
    let book = Book::new(vec![recipe]).unwrap();
    let paths = Default::default();
    let mut runner = Runner::new(&book, &paths);
    let handle = runner.pipeline(&ops, 0, 0).unwrap();
    assert_eq!((handle.w, handle.h), (18, 122));
    assert_eq!(handle.pixel(9, 54)[3], 0);
    assert!(handle.pixel(9, 115)[3] <= 3); // LANCZOS ringing at the transparent centre.
    for (x, y) in [(0, 115), (17, 115), (9, 109), (9, 121)] {
        assert!(handle.pixel(x, y)[3] > 180);
    }
}
