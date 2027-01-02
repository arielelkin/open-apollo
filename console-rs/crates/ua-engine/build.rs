//! Embed the Apollo and Arrow model names and monitor detents from the same
//! device descriptors as the daemon. No device files are needed at runtime.
use std::{collections::BTreeMap, env, fs, path::PathBuf};

fn main() {
    let dir = PathBuf::from("../../../devices");
    println!("cargo:rerun-if-changed={}", dir.display());
    let mut files: Vec<_> = fs::read_dir(dir).unwrap().map(|e| e.unwrap().path()).collect();
    files.sort();
    let mut curves = BTreeMap::new();
    for path in files {
        let name = path.file_name().unwrap().to_string_lossy();
        if !(name == "arrow.json" || (name.starts_with("apollo-") && name.ends_with(".json"))) {
            continue;
        }
        let desc: serde_json::Value = serde_json::from_slice(&fs::read(&path).unwrap()).unwrap();
        let model = desc["model"].as_str().unwrap();
        let taper = &desc["monitor_taper"];
        let levels = if taper.is_null() {
            None
        } else {
            let db = taper["db"].as_array().expect("missing monitor taper levels");
            assert!(db.len() >= 2, "{model}: empty monitor taper");
            assert_eq!(taper["steps"].as_u64(), Some(db.len() as u64 - 1), "{model}");
            let levels: Vec<_> = db.iter().map(|v| v.as_f64().unwrap()).collect();
            assert!(levels.windows(2).all(|p| p[0] < p[1]), "{model}: unordered taper");
            Some(levels)
        };
        // The wire model name must identify one curve regardless of file order.
        curves.entry(model.to_owned())
            .and_modify(|previous| {
                assert_eq!(*previous, levels, "{model}: conflicting monitor tapers in {name}");
            })
            .or_insert(levels);
    }
    let mut models = String::from("static MODELS: &[(&str, Option<&Taper>)] = &[\n");
    for (model, levels) in curves {
        let table = match levels {
            Some(db) => format!("Some(&Taper::new(&{db:?}))"),
            None => "None".to_owned(),
        };
        models.push_str(&format!("({model:?}, {table}),\n"));
    }
    models.push_str("];\n");
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    fs::write(out.join("monitor_models.rs"), models).unwrap();
}
