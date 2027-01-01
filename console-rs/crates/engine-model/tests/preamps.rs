//! Offline engine values only. Device maps describe layout, including on a
//! generated model where none of the values were observed on hardware.

use std::process::Command;

use engine_model::EngineMixer;
use ua_engine::{Snapshot, Store, SubscriptionPlan, Tree, Value};

fn check_map(snapshot: Snapshot, count: usize, mon: usize, hp: &[usize]) {
    let mut mixer = EngineMixer::new(Store::from_snapshot(snapshot));
    let ids = |m: &EngineMixer| m.physical_preamps(0).map(|p| p.base).collect::<Vec<_>>();
    let paths = ids(&mixer);
    assert_eq!(paths, (0..count).map(|i| format!("/devices/0/inputs/{i}")).collect::<Vec<_>>());

    // A leader-only link push folds the mixer, preserving both physical inputs.
    mixer.store_mut().apply([("/devices/0/inputs/0/Stereo".into(), true.into())]);
    assert_eq!(ids(&mixer), paths);
    let store = mixer.store();
    let unit = store.topology_for_device(0).unwrap();
    assert!(unit.input(1).is_none());
    let monitor = unit.monitor.as_ref().unwrap();
    assert_eq!(monitor.index, mon);
    assert_eq!(unit.headphones.iter().map(|h| h.index).collect::<Vec<_>>(), hp);

    let plan = SubscriptionPlan::for_devices(store.topologies(), store.tree());
    let subscribed = |path: &str| plan.batches.iter().any(|b| b.paths.contains(&format!("{path}/value")));
    assert!(subscribed(&monitor.level_db()));
    for h in &unit.headphones {
        assert!(subscribed(&h.mix_in_source()));
        assert!(h.level.is_none());
    }
    for p in mixer.physical_preamps(0) {
        assert!(p.gain_db.is_some());
        for key in ["Name", "IOType"] {
            let path = format!("{}/{key}", p.base);
            if store.tree().has_property(&path) {
                assert!(subscribed(&path), "{path}");
            }
        }
        for key in ["Gain", "48V", "Pad", "LowCut", "Phase", "HiZ"] {
            let path = format!("{}/preamps/0/{key}", p.base);
            if store.tree().has_property(&path) {
                assert!(subscribed(&path), "{path}");
            }
        }
    }
}

#[test]
fn captured_maps() {
    for (model, count, mon, hp) in [("x4", 4, 18, [19, 20]), ("x8p", 8, 22, [23, 24])] {
        let root = env!("CARGO_MANIFEST_DIR");
        let path = format!("{root}/../../../mixer-engine/device_maps/device_map_apollo_{model}.json");
        check_map(Snapshot::load(path).unwrap(), count, mon, &hp);
    }
}

#[test]
fn captured_x4_uses_each_physical_name_even_when_linked() {
    let path = concat!(env!("CARGO_MANIFEST_DIR"), "/../ua-engine/tests/fixtures/apollo-x4-12.0.0.snapshot.json");
    let mixer = EngineMixer::from_snapshot(path).unwrap();
    let inputs = mixer.physical_preamps(0).collect::<Vec<_>>();
    assert_eq!(inputs.len(), 4);
    assert_eq!(inputs[0].name, Some("Vocal Mic"));
    assert_eq!(inputs[0].source.as_deref(), Some("LINE"));
    assert_eq!(inputs[2].name, Some("ANALOG 3"));
    assert_eq!(inputs[3].name, Some("ANALOG 4"));
    assert_eq!(inputs[3].strip.index, 2);
}

#[test]
fn generated_twin_mkii() {
    // Use the stock generator in memory, without populating the user's map cache.
    let script = concat!(env!("CARGO_MANIFEST_DIR"), "/../../../tools/gen-device-map.py");
    let result = Command::new(std::env::var("OA_TEST_PYTHON").unwrap_or_else(|_| "python3".into()))
        .args([
            "-B",
            "-c",
            "import json, runpy, sys\nprint(json.dumps(runpy.run_path(sys.argv[1])['generate_for']('apollo-twin-mkii')))",
            script,
        ])
        .output();
    if let Err(e) = &result
        && e.kind() == std::io::ErrorKind::NotFound
    {
        eprintln!("skipped generated Twin MkII map without Python");
        return;
    }
    let output = result.unwrap();
    assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
    check_map(Snapshot::from_slice(&output.stdout).unwrap(), 2, 4, &[5]);
}

#[test]
fn linked_inputs_keep_their_own_values_and_device_when_reordered() {
    let mut tree = Tree::new();
    for device in [2, 7] {
        let base = format!("/devices/{device}/inputs/4");
        tree.set_value(&format!("{base}/IOType"), "Mic".into());
        tree.set_value(&format!("{base}/Name"), "Same name".into());
        tree.set_value(&format!("{base}/preamps/0/Gain"), 0.0.into());
        tree.set_value(&format!("{base}/preamps/0/48V"), false.into());
        tree.set_value(&format!("/devices/{device}/outputs/9/CRMonitorLevelTapered"), 0.0.into());
        tree.set_value(&format!("/devices/{device}/outputs/11/IOType"), "Headphone".into());
    }
    let left = "/devices/7/inputs/4";
    let right = "/devices/7/inputs/5";
    tree.set_value(&format!("{left}/Stereo"), true.into());
    tree.set_value(&format!("{left}/ChannelHidden"), true.into());
    tree.set_value(&format!("{right}/IOType"), "Line".into());
    tree.set_value(&format!("{right}/Name"), "Same name".into());
    tree.set_value(&format!("{right}/preamps/0/Gain"), Value::Null);
    tree.set_value(&format!("{right}/preamps/0/HiZ"), Value::Null);
    tree.set_value(&format!("{right}/preamps/0/48V"), Value::Null);
    let mut mixer = EngineMixer::new(Store::from_snapshot(Snapshot::new(tree, Default::default())));
    assert_eq!(mixer.physical_preamps(0).count(), 0);
    let pair = mixer.physical_preamps(7).collect::<Vec<_>>();
    assert_eq!(pair.len(), 2);
    assert_eq!(pair[0].strip.base, left);
    assert_eq!(pair[1].strip.base, left);
    assert_eq!(pair[1].base, right);
    assert_eq!((pair[0].gain_db, pair[0].phantom), (Some(0.0), Some(false)));
    assert_eq!((pair[1].gain_db, pair[1].phantom, pair[1].source.as_deref()), (None, None, None));

    mixer.store_mut().apply([
        ("/devices/7/MultiUnitOrder".into(), (-1.0).into()),
        (format!("{left}/Stereo"), false.into()),
        (format!("{right}/preamps/0/Gain"), 31.0.into()),
        (format!("{right}/preamps/0/HiZ"), true.into()),
    ]);
    assert_eq!(mixer.store().topologies()[0].device, 7);
    for unit in mixer.store().topologies() {
        let outputs = format!("/devices/{}/outputs", unit.device);
        assert_eq!(unit.monitor.as_ref().unwrap().base, format!("{outputs}/9"));
        assert_eq!(unit.headphones[0].base, format!("{outputs}/11"));
    }
    let second = mixer.physical_preamps(7).nth(1).unwrap();
    assert_eq!(second.base, right);
    assert_eq!(second.strip.base, right);
    assert_eq!(second.gain_db, Some(31.0));
    assert_eq!(second.source.as_deref(), Some("HI-Z"));
    assert_eq!(mixer.physical_preamps(2).next().unwrap().gain_db, Some(0.0));
}

#[test]
fn exclude_non_analog_inputs_and_never_invent_a_linked_preamp() {
    let mut tree = Tree::new();
    for (index, io) in [(0, "Instrument".into()), (1, "Line".into()), (2, Value::Null), (3, "Virtual".into())] {
        let base = format!("/devices/2/inputs/{index}");
        tree.set_value(&format!("{base}/IOType"), io);
        if index != 1 {
            tree.set_value(&format!("{base}/preamps/0/Gain"), false.into());
        }
    }
    tree.set_value("/devices/2/inputs/0/Stereo", true.into());
    let mixer = EngineMixer::new(Store::from_snapshot(Snapshot::new(tree, Default::default())));
    let inputs = mixer.physical_preamps(2).collect::<Vec<_>>();
    assert_eq!(inputs.len(), 1);
    assert_eq!(inputs[0].source.as_deref(), Some("HI-Z"));
    assert_eq!(inputs[0].gain_db, None);
}
