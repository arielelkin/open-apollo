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

#[test]
fn catalogue_uses_the_physical_leaders_exact_map_and_live_constraints_without_writes() {
    use rack::MixerModel;
    let mut tree = fixture();
    tree.set_value(&format!("{SLOT}/EffectName"), "".into());
    tree.set_value(&format!("{SLOT}/EffectInstance"), 0.0.into());
    tree.set_value("/SampleRate", 48000.into());
    tree.set_value("/NativeMaxInstances", 1.into());
    tree.set_value("/NativeMaxInserts", 4.into());
    tree.set_value("/NativeChainSupported", true.into());
    for (p, name) in [(7, "Stereo"), (13, "Mono"), (19, "Legacy")] {
        let base = format!("/plugins/{p}");
        tree.set_value(&format!("{base}/Name"), name.into());
        tree.set_value(&format!("{base}/NativeSampleRate"), 48000.into());
        tree.set_value(&format!("{base}/NativeLoadSupported"), true.into());
        tree.set_value(&format!("{base}/NativeStereoSlots"), if p == 13 { "" } else { SLOT }.into());
        tree.set_value(&format!("{base}/NativeMonoSlots"), if p == 13 { SLOT } else { "" }.into());
        if p != 19 { tree.set_value(&format!("{base}/Authorized"), true.into()); }
    }
    let server = MockEngine::start(tree, MockOptions::default()).unwrap();
    let mut m = EngineMixer::connect(server.endpoint(), false);
    m.select_panel_device(3);
    let deadline = Instant::now() + Duration::from_secs(10);
    loop {
        m.pump();
        if m.surface_live() && m.store().connection().unwrap().status() == ConnectionState::Ready { break; }
        assert!(Instant::now() < deadline);
        std::thread::sleep(Duration::from_millis(5));
    }
    assert!(m.store().subscribed_paths().contains("/plugins/7/NativeStereoSlots/value"));
    let titles = m.surface_insert_catalog(3, 0);
    assert_eq!(titles.iter().map(|p| p.index).collect::<Vec<_>>(), [7, 13, 19]);
    assert!(m.plugin_catalog().iter().all(|e| e.hidden));
    assert_eq!(titles[0].refusal, None);
    assert!(titles.iter().all(|p| p.add_key.is_none()));
    assert_eq!(titles[1].refusal.as_deref(), Some("No stereo map here"));
    assert_eq!(titles[2].refusal.as_deref(), Some("Licence unknown"));
    assert!(m.surface_insert_catalog(3, 1).is_empty());
    assert!(m.surface_insert_catalog(3, 2).iter().all(|p| p.refusal.is_some()));
    let mut update = |path: &str, value: Value| {
        m.store_mut().apply([(path.to_owned(), value)]);
        m.surface_insert_catalog(3, 0).remove(0).refusal
    };
    assert_eq!(update("/plugins/7/NativeSampleRate", 96000.into()).as_deref(), Some("Rate mismatch"));
    assert_eq!(update("/plugins/7/NativeSampleRate", 48000.into()), None);
    assert_eq!(update("/plugins/7/Authorized", false.into()).as_deref(), Some("Not authorised"));
    assert_eq!(update("/plugins/7/Demoing", true.into()), None);
    assert_eq!(update(&format!("{SLOT}/EffectInstance"), 41.into()).as_deref(), Some("Slot unverified"));
    assert_eq!(update(&format!("{SLOT}/EffectInstance"), 0.into()), None);
    assert!(update("/plugins/7/NativeStereoSlots", format!("{SLOT},/devices/0/inputs/2/effects/0").into()).is_some());
    assert_eq!(update("/NativeMaxInstances", 2.into()), None);
    assert_eq!(update("/plugins/7/NativeLoadSlots", "".into()).as_deref(), Some("No loader map here"));
    assert_eq!(update("/plugins/7/NativeLoadSlots", SLOT.into()), None);
    assert_eq!(update("/plugins/7/NativeStereoSlots", format!("{SLOT}0").into()).as_deref(), Some("No stereo map here"));
    assert!(server.write_commands().is_empty());
}

#[test]
fn late_host_refreshes_the_catalogue_without_expanding_device_reads() {
    let mut tree = fixture();
    tree.set_value("/NativePluginHosting", false.into());
    tree.set_value("/SampleRate", 48000.into());
    tree.set_value(&format!("{SLOT}/EffectName"), "".into());
    tree.set_value(&format!("{SLOT}/EffectInstance"), 0.0.into());
    tree.set_value("/plugins/7/Name", "Late effect".into());
    tree.set_value("/plugins/7/Authorized", true.into());
    let server = MockEngine::start(tree, MockOptions::default()).unwrap();
    let mut m = EngineMixer::connect(server.endpoint(), false);
    m.select_panel_device(3);
    let deadline = Instant::now() + Duration::from_secs(10);
    loop {
        m.pump();
        if m.surface_live() && m.store().connection().unwrap().status() == ConnectionState::Ready { break; }
        assert!(Instant::now() < deadline);
        std::thread::sleep(Duration::from_millis(5));
    }
    let field = "/plugins/7/NativeLoadSupported";
    assert_eq!(m.surface_insert_catalog(3, 0)[0].refusal.as_deref(), Some("Loader unknown"));
    let mut attached = server.current_tree();
    attached.set_value("/NativeMaxInstances", 2.into());
    attached.set_value("/NativeMaxInserts", 4.into());
    attached.set_value("/NativeChainSupported", true.into());
    attached.set_value("/NativeReplacementSupported", true.into());
    attached.set_value("/plugins/7/NativeStereoSlots", SLOT.into());
    attached.set_value("/plugins/7/NativeLoadSlots", SLOT.into());
    attached.set_value("/plugins/7/NativeSampleRate", 48000.into());
    attached.set_value(field, true.into());
    server.set_node("/", &attached.node_json("/"));
    // Neither the host limits nor the new title fields had subscriptions.
    server.push("/NativePluginHosting", true);
    while m.store().value(field).is_none() || m.store().value("/NativeMaxInstances").is_none() {
        m.pump();
        assert!(Instant::now() < deadline, "catalogue or host limits missing");
        std::thread::sleep(Duration::from_millis(5));
    }
    assert_eq!(m.surface_insert_catalog(3, 0)[0].refusal, None);
    assert!(m.store().subscribed_paths().contains("/NativeMaxInstances/value"));
    assert!(m.store().subscribed_paths().contains(&format!("{field}/value")));
    assert_eq!(m.surface_flag(field), None);
    m.store_mut().apply([(field.into(), false.into())]);
    assert_eq!(m.surface_insert_catalog(3, 0)[0].refusal.as_deref(), Some("No native loader"));
    m.store_mut().apply([(field.into(), 1.into())]);
    assert_eq!(m.surface_insert_catalog(3, 0)[0].refusal.as_deref(), Some("Loader unknown"));
    assert!(server.write_commands().is_empty());
}

#[test]
fn explicit_replace_binds_the_card_previous_load_and_current_offer() {
    const INPUT: &str = "/devices/0/inputs/2";
    const TARGET: &str = "/devices/0/inputs/2/effects/0";
    const CHAIN: &str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    const LOAD: &str = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
    const NEXT: &str = "cccccccccccccccccccccccccccccccc";
    let mut tree = fixture();
    tree.set_value("/NativeMaxInstances", 1.into());
    tree.set_value("/NativeMaxInserts", 4.into());
    tree.set_value("/NativeChainSupported", true.into());
    tree.set_value("/NativeReplacementSupported", true.into());
    tree.set_value("/SampleRate", 48000.into());
    for (path, value, readonly) in [
        (format!("{INPUT}/NativeChainId"), CHAIN, true),
        (format!("{TARGET}/PluginLoadId"), LOAD, true),
        (format!("{TARGET}/EffectName"), "Old EQ", false),
    ] {
        tree.set_property(&path, ua_engine::Property::from_json(&serde_json::json!({
            "type":"string", "value":value, "readonly":readonly
        })));
    }
    for (p, name) in [(7, "Old EQ"), (8, "New EQ")] {
        let base = format!("/plugins/{p}");
        tree.set_value(&format!("{base}/Name"), name.into());
        tree.set_value(&format!("{base}/Authorized"), true.into());
        tree.set_value(&format!("{base}/NativeSampleRate"), 48000.into());
        tree.set_value(&format!("{base}/NativeLoadSupported"), true.into());
        tree.set_value(&format!("{base}/NativeStereoSlots"), TARGET.into());
    }
    let server = MockEngine::start(tree, MockOptions::default()).unwrap();
    let mut m = EngineMixer::connect(server.endpoint(), true);
    m.select_panel_device(0);
    let deadline = Instant::now() + Duration::from_secs(10);
    let wait = || {
        assert!(Instant::now() < deadline);
        std::thread::sleep(Duration::from_millis(5));
    };
    while m.surface_remove_key(3, 0).is_none() {
        m.pump();
        wait();
    }
    assert!(m.surface_insert_catalog(3, 0).iter().all(|p|
        p.refusal.is_some() && p.add_key.is_none() && p.replace_key.is_none()));
    let offer = |m: &EngineMixer| {
        let mut rows = m.surface_replace_catalog(3, 0);
        assert!(rows.iter().all(|p| p.add_key.is_none()));
        assert!(rows[0].replace_key.is_none());
        rows.remove(1).replace_key
    };
    let original = offer(&m).unwrap();
    assert!(!m.surface_change_insert(2, 0, &original));
    assert!(!m.surface_change_insert(3, 2, &original));
    for (path, denied) in [
        ("/NativeReplacementSupported", 1.into()),
        ("/plugins/8/Authorized", false.into()),
        ("/plugins/8/NativeStereoSlots", "".into()),
        ("/plugins/8/Name", "Old EQ".into()),
    ] {
        let before = offer(&m).unwrap();
        let value = m.store().value(path).unwrap().clone();
        m.store_mut().apply([(path.into(), denied)]);
        assert!(offer(&m).is_none());
        assert!(!m.surface_change_insert(3, 0, &before));
        m.store_mut().apply([(path.into(), value)]);
        assert!(!m.surface_change_insert(3, 0, &before));
    }
    // Same title, instance and chain after a coherent refresh. The old
    // action must still fail because it addressed a different load.
    let before = offer(&m).unwrap();
    let mut next = server.current_tree();
    next.set_value(&format!("{TARGET}/PluginLoadId"), NEXT.into());
    server.set_node(TARGET, &next.node_json(TARGET));
    m.store_mut().apply([(format!("{TARGET}/PluginLoadId"), NEXT.into())]);
    while offer(&m).is_none() {
        m.pump();
        wait();
    }
    assert!(!m.surface_change_insert(3, 0, &before));
    assert!(server.raw_write_commands().is_empty());
    let fresh = offer(&m).unwrap();
    let revision = m.store().node_revision();
    assert!(m.store_mut().refresh("/devices/3/inputs/2"));
    while m.store().node_revision() == revision {
        m.pump();
        wait();
    }
    assert!(m.surface_change_insert(3, 0, &fresh));
    assert!(offer(&m).is_none());
    assert_eq!(m.surface_inserts(3)[0].name, Some("Old EQ"));
    while server.raw_write_commands().is_empty() { wait(); }
    let writes = server.raw_write_commands();
    assert_eq!(writes.len(), 1);
    assert!(writes[0].starts_with(&format!("set {TARGET}/EffectName/value?if_chain={CHAIN}&if_plugin={NEXT}&func_id=")));
    assert!(writes[0].ends_with(r#" "New EQ""#));
}
