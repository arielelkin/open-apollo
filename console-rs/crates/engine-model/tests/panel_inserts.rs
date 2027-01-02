//! Ordinary panel inserts describe engine publications on the existing Store.
use std::time::{Duration, Instant};

use engine_model::EngineMixer;
use ua_engine::{ConnectionState, MockEngine, MockOptions, Snapshot, Status, Store, Tree, Value};

const SLOT: &str = "/devices/3/inputs/2/effects/0";

fn fixture() -> Tree {
    let mut tree = Tree::new();
    tree.set_value("/NativePluginHosting", true.into());
    for device in [0, 3] {
        let unit = format!("/devices/{device}");
        tree.set_value(&format!("{unit}/DeviceOnline"), true.into());
        tree.set_value(&format!("{unit}/DeviceTypeID"), "Apollo x4".into());
        for index in [2, 3] {
            let input = format!("{unit}/inputs/{index}");
            tree.set_value(&format!("{input}/IOType"), "Mic".into());
            tree.set_value(&format!("{input}/preamps/0/Gain"), 12.0.into());
            tree.set_value(&format!("{input}/Stereo"), (index == 2).into());
            tree.set_value(&format!("{input}/Active"), true.into());
            tree.set_value(&format!("{input}/RecordPreEffects"), (index == 2).into());
            for k in [0, 2] {
                let slot = format!("{input}/effects/{k}");
                tree.set_value(&format!("{slot}/EffectName"), format!("FX {device}-{index}-{k}").into());
                tree.set_value(&format!("{slot}/Status"), "".into());
                tree.set_value(&format!("{slot}/EffectInstance"), 41.0.into());
                tree.set_value(&format!("{slot}/Power"), true.into());
                tree.set_value(&format!("{slot}/Latency"), 24.0.into());
            }
        }
    }
    tree
}

fn snapshot(tree: Tree) -> EngineMixer {
    EngineMixer::new(Store::from_snapshot(Snapshot::new(tree, Default::default())))
}

#[test]
fn the_selected_unit_and_linked_leader_own_the_real_slots() {
    let mut m = snapshot(fixture());
    assert!(m.surface_inserts(2).is_empty());
    m.select_panel_device(3);
    assert!(m.surface_inserts(0).is_empty());
    let slots = m.surface_inserts(3);
    assert_eq!(slots, m.surface_inserts(2));
    assert_eq!(slots.len(), 2);
    assert_eq!(slots[0].leader, 2);
    assert_eq!(slots[0].slot.base, SLOT);
    assert_eq!(slots[0].name, Some("FX 3-2-0"));
    assert_eq!(slots[0].record_pre_effects, Some(true));
    assert_eq!(slots[0].latency, Some(24));
    assert_eq!(slots[0].power, Some(true));
    assert_eq!(slots[0].instance, None);
    assert_eq!(slots[1].slot.index, 2);
    m.select_panel_device(0);
    assert_eq!(m.surface_inserts(3)[0].name, Some("FX 0-2-0"));
    m.store_mut().load(Snapshot::new(fixture(), Default::default()));
    assert!(m.surface_inserts(3).is_empty());
    m.pump();
    m.store_mut().apply([("/devices/0/inputs/2/Stereo".into(), false.into())]);
    m.pump();
    assert_eq!(m.surface_inserts(3)[0].record_pre_effects, Some(false));
    assert_eq!(m.surface_inserts(3)[0].name, Some("FX 0-3-0"));
}

#[test]
fn empty_pending_and_unknown_are_distinct() {
    let mut tree = fixture();
    tree.set_value("/NativePluginHosting", 1.0.into());
    tree.set_value("/devices/3/inputs/2/RecordPreEffects", 0.0.into());
    tree.set_value(&format!("{SLOT}/EffectName"), "".into());
    tree.set_value(&format!("{SLOT}/Power"), Value::Null);
    tree.set_value(&format!("{SLOT}/Latency"), 1.25.into());
    let mut m = snapshot(tree);
    m.select_panel_device(3);
    for status in ["", "Loading", "Preparing plug-in…"] {
        m.store_mut().apply([(format!("{SLOT}/Status"), status.into())]);
        let s = m.surface_inserts(2)[0];
        assert_eq!(s.name, Some(""));
        assert_eq!(s.loading, !status.is_empty());
        assert_eq!((s.hosting, s.record_pre_effects, s.power, s.latency), (None, None, None, None));
    }
    m.store_mut().apply([
        (format!("{SLOT}/Status"), "".into()),
        (format!("{SLOT}/EffectName"), Value::Null),
    ]);
    assert_eq!(m.surface_inserts(2)[0].name, None);
    m.store_mut().apply([
        (format!("{SLOT}/Power"), false.into()),
        (format!("{SLOT}/EffectName"), "Pending".into()),
    ]);
    assert!(m.surface_inserts(2)[0].loading);
}

#[test]
fn publication_requires_a_current_exact_instance_and_never_writes() {
    let server = MockEngine::start(fixture(), MockOptions::default()).unwrap();
    let mut m = EngineMixer::connect(server.endpoint(), true);
    m.select_panel_device(3);
    let deadline = Instant::now() + Duration::from_secs(10);
    loop {
        m.pump();
        if m.store().status() == &Status::Live && m.store().connection().unwrap().status() == ConnectionState::Ready {
            break;
        }
        assert!(Instant::now() < deadline);
        std::thread::sleep(Duration::from_millis(5));
    }
    assert_eq!(m.surface_inserts(3)[0].instance, Some(41));
    assert_eq!(m.surface_inserts(3)[1].instance, None); // sparse slot, no matching rack control
    let mut publish = |key: &str, value: Value| {
        m.store_mut().apply([(format!("{SLOT}/{key}"), value)]);
        m.surface_inserts(3)[0].instance
    };
    assert_eq!(publish("Status", "Loading".into()), None);
    assert_eq!(publish("Status", "".into()), None);
    assert_eq!(publish("EffectInstance", 42.0.into()), Some(42));
    assert_eq!(publish("EffectName", "Replacement".into()), None);
    for invalid in [Value::Null, true.into(), 0.0.into(), 4.5.into(), 9_007_199_254_740_992.0.into()] {
        assert_eq!(publish("EffectInstance", invalid), None);
    }
    assert_eq!(publish("EffectInstance", 43.0.into()), Some(43));
    for v in [false.into(), Value::Null, 1.0.into(), "true".into()] {
        m.store_mut().apply([("/NativePluginHosting".into(), v)]);
        let s = m.surface_inserts(3)[0];
        assert_eq!(s.instance, None);
        assert_eq!(s.name, Some("Replacement"));
    }
    m.store_mut().apply([("/NativePluginHosting".into(), true.into())]);
    assert_eq!(m.surface_inserts(3)[0].instance, None);
    m.store_mut().apply([(format!("{SLOT}/EffectInstance"), 44.0.into())]);
    assert_eq!(m.surface_inserts(3)[0].instance, Some(44));
    assert!(server.write_commands().is_empty());
}
