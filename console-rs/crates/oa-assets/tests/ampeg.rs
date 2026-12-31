use oa_assets::plugins::recipe::RecipeFile;

#[test]
fn svtvr_classic_panel_only_needs_its_own_dll() {
    let recipe: RecipeFile =
        serde_json::from_str(include_str!("../data/plugin-recipes/ampeg_svtvr_classic.json")).unwrap();
    let classic = "dll:UAD Ampeg SVTVR Classic.dll";
    assert_eq!(recipe.inputs.len(), 1);
    assert!(recipe.inputs.contains_key(classic));
    assert!(recipe.blobs.values().all(|blob| blob.input == classic));
}
