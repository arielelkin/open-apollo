//! An ordinary panel is just another view of the current mixer. No device,
//! grant socket, desktop session, helper or synthetic network peer required.
use engine_model::{EngineMixer, PanelControl};
use rack::{Action, Control, ControlId, MixerModel};
use ua_engine::{Snapshot, Store, Tree, Value, tapers};

fn fixture() -> Tree {
    let mut tree = Tree::new();
    for device in [2, 7] {
        let unit = format!("/devices/{device}");
        tree.set_value(&format!("{unit}/DeviceTypeID"), "Apollo x4".into());
        for (index, io) in [(4, "Mic"), (5, "Line")] {
            let base = format!("{unit}/inputs/{index}");
            tree.set_value(&format!("{base}/IOType"), io.into());
            tree.set_value(&format!("{base}/preamps/0/Gain"), (index as f64 + 20.0).into());
        }
        let mon = format!("{unit}/outputs/9");
        tree.set_value(&format!("{mon}/CRMonitorLevelTapered"), 0.5.into());
        tree.set_value(&format!("{mon}/CRMonitorLevel"), (-24.0).into());
        tree.set_value(&format!("{mon}/Mute"), false.into());
        tree.set_value(&format!("{unit}/outputs/11/IOType"), "Headphone".into());
        tree.set_value(&format!("{unit}/outputs/11/MixInSource"), "cue1".into());
    }
    let left = "/devices/7/inputs/4";
    tree.set_value(&format!("{left}/Stereo"), true.into());
    tree.set_value(&format!("{left}/DirectMonitor"), "on".into());
    tree.set_value(&format!("{left}/meters/0/MeterLevel"), (-24.0).into());
    tree.set_value(&format!("{left}/meters/1/MeterLevel"), (-14.0).into());
    tree.set_value("/devices/7/inputs/5/preamps/0/HiZ", Value::Null);
    tree
}

fn mixer(tree: Tree) -> EngineMixer {
    EngineMixer::new(Store::from_snapshot(Snapshot::new(tree, Default::default())))
}

fn focus_alias(tree: &mut Tree, cue: &str, hp: usize) {
    let path = format!("{cue}/SelectedOnFront");
    let mut prop = tree.property(&path).unwrap().clone();
    prop.extra.insert("headphone_output".into(), hp.into());
    tree.set_property(&path, prop);
}

#[test]
fn headphone_focus_tracks_front_panel_cues_even_when_the_mix_is_changed() {
    for (model, first_cue, monitor) in [("x4", 14, 18), ("x8p", 18, 22)] {
        let root = env!("CARGO_MANIFEST_DIR");
        let path = format!("{root}/../../../mixer-engine/device_maps/device_map_apollo_{model}.json");
        let mut tree = Snapshot::load(path).unwrap().tree;
        if model == "x4" {
            for n in 0..2 {
                focus_alias(&mut tree, &format!("/devices/0/outputs/{}", first_cue+n), monitor+1+n);
            }
        }
        let mut m = mixer(tree);
        m.select_panel_device(0);
        // The x8p capture starts on input 7. Start each transition with
        // exactly one flag and exercise the real output roles in each map.
        let flags: Vec<_> = m.store().tree().properties()
            .filter(|(path, _)| path.ends_with("/SelectedOnFront"))
            .map(|(path, _)| path.to_owned()).collect();
        for (output, expected) in [(first_cue, monitor + 1), (first_cue + 1, monitor + 2), (monitor, monitor)] {
            let flag = format!("/devices/0/outputs/{output}/SelectedOnFront");
            let base = format!("/devices/0/outputs/{expected}");
            m.store_mut().apply(flags.iter().map(|p| (p.clone(), (p == &flag).into())));
            if output != monitor {
                m.store_mut().apply([(format!("{base}/MixInSource"), "default".into())]);
            }
            m.pump();
            // x8p has two headphone outs but no unambiguous HP 2 flag.
            let selected = (model == "x4" || output == monitor).then_some(base.as_str());
            assert_eq!(m.surface_selection(), selected, "{model}: {flag}");
        }
        m.store_mut().apply([("/devices/0/inputs/0/Stereo".into(), true.into())]);
        for ch in [0, 1] {
            let base = format!("/devices/0/inputs/{ch}");
            let flag = format!("{base}/SelectedOnFront");
            m.store_mut().apply(flags.iter().map(|p| (p.clone(), (p == &flag).into())));
            m.pump();
            assert_eq!(m.surface_selection(), Some(base.as_str()));
        }
    }
}

#[test]
fn cue_focus_needs_a_matching_physical_headphone_on_the_selected_device() {
    // Output roles from the generated maps. Apollo 16 has the same cues
    // and monitor as x8p, but no headphone outputs.
    let mut tree = Tree::new();
    for (device, model, cue, mon, phones) in [
        (0, "Apollo 16", 18, 22, false),
        (3, "Apollo Twin X USB", 2, 4, true),
        (7, "Apollo Solo USB", 0, 1, true),
    ] {
        let unit = format!("/devices/{device}");
        let out = format!("{unit}/outputs");
        tree.set_value(&format!("{unit}/DeviceTypeID"), model.into());
        for n in cue..mon {
            tree.set_value(&format!("{out}/{n}/IOType"), "Cue".into());
            tree.set_value(&format!("{out}/{n}/SelectedOnFront"), (n == cue).into());
            focus_alias(&mut tree, &format!("{out}/{n}"), mon + 1 + (n - cue));
        }
        tree.set_value(&format!("{out}/{mon}/CRMonitorLevelTapered"), 0.5.into());
        if phones {
            tree.set_value(&format!("{out}/{}/IOType", mon + 1), "Headphone".into());
        }
    }
    let mut m = mixer(tree);
    m.select_panel_device(0);
    assert_eq!(m.surface_selection(), None);
    m.select_panel_device(7);
    assert_eq!(m.surface_selection(), Some("/devices/7/outputs/2"));
    m.select_panel_device(3);
    assert_eq!(m.surface_selection(), Some("/devices/3/outputs/5"));
    m.store_mut().apply([
        ("/devices/3/outputs/2/SelectedOnFront".into(), false.into()),
        ("/devices/3/outputs/3/SelectedOnFront".into(), true.into()),
    ]);
    m.pump();
    assert_eq!(m.surface_selection(), None);
}

#[test]
fn ambiguous_focus_never_picks_the_first_card_or_overrides_a_direct_flag() {
    let mut tree = fixture();
    let out = "/devices/7/outputs";
    for n in [7, 8] {
        tree.set_value(&format!("{out}/{n}/IOType"), "Cue".into());
        tree.set_value(&format!("{out}/{n}/SelectedOnFront"), true.into());
        focus_alias(&mut tree, &format!("{out}/{n}"), n + 4);
    }
    tree.set_value(&format!("{out}/12/IOType"), "Headphone".into());
    let mut m = mixer(tree);
    m.select_panel_device(7);
    assert_eq!(m.surface_selection(), None);
    m.store_mut().apply([
        (format!("{out}/8/SelectedOnFront"), false.into()),
        (format!("{out}/9/SelectedOnFront"), true.into()),
    ]);
    m.pump();
    assert_eq!(m.surface_selection(), None);
    m.store_mut().apply([
        (format!("{out}/9/SelectedOnFront"), false.into()),
        (format!("{out}/11/SelectedOnFront"), false.into()),
    ]);
    m.pump();
    assert_eq!(m.surface_selection(), None);
    m.store_mut().apply([(format!("{out}/11/SelectedOnFront"), true.into())]);
    m.pump();
    assert_eq!(m.surface_selection(), Some("/devices/7/outputs/11"));
    m.store_mut().apply([("/devices/7/inputs/5/SelectedOnFront".into(), true.into())]);
    m.pump();
    assert_eq!(m.surface_selection(), None);
}

#[test]
fn separate_preamp_rows_keep_the_actual_mixer_pair_and_meter_lanes() {
    let mut m = mixer(fixture());
    assert_eq!(m.surface_device(), None);
    m.select_panel_device(7);
    assert_eq!(m.surface_device(), Some(7));
    assert!(m.surface_ready() && !m.surface_live());
    assert!(!m.panel_only() && !m.panel_live());
    let panel = m.panel_surface();
    let [a, b] = panel.inputs.as_slice() else { panic!("expected both physical legs") };
    assert_eq!(a.base, "/devices/7/inputs/4");
    assert_eq!(b.base, "/devices/7/inputs/5");
    assert_eq!(m.surface_source(a).as_deref(), Some("MIC"));
    assert_eq!(m.surface_source(b), None);
    for row in [a, b] {
        let gain = row.preamp.as_ref().unwrap().gain_db();
        assert_eq!(gain, format!("{}/preamps/0/Gain", row.base));
        assert_eq!(m.surface_number(&gain), Some(row.index as f64 + 20.0));
        assert_eq!(m.surface_flag(&gain), None);
        assert!(m.panel_value(&gain).is_none());
        assert!(row.inserts.is_empty() && row.sends.is_empty());
    }
    let strip = m.store().topology_for_device(7).unwrap().input(4).unwrap();
    assert_eq!(strip.right_index, Some(5));
    assert_eq!(a.meters.as_slice(), &strip.meters[..1]);
    assert_eq!(b.meters.as_slice(), &strip.meters[1..]);
    assert_eq!(m.surface_meter(&a.meters[0]), ua_engine::MeterReading::SILENT);
    assert!(!m.surface_has("/devices/7/inputs/4/DirectMonitor"));
    assert!(m.surface_input_mix(4).is_none());
    assert!(m.surface_control(PanelControl::InputMonitoring(4)).is_none());
    assert!(!m.surface_has("/devices/2/inputs/4/IOType"));

    m.store_mut().apply([
        ("/devices/7/MultiUnitOrder".into(), (-1.0).into()),
        ("/devices/7/inputs/5/preamps/0/HiZ".into(), true.into()),
    ]);
    m.pump();
    assert_eq!(m.surface_device(), Some(7));
    assert_eq!(m.surface_source(&m.panel_surface().inputs[1]).as_deref(), Some("HI-Z"));
    m.select_panel_device(2);
    assert_eq!(m.surface_device(), Some(2));
    assert_eq!(m.panel_surface().inputs[0].device, 2);
    m.select_panel_device(0);
    assert_eq!(m.surface_device(), None);
    assert!(m.panel_surface().inputs.is_empty());
}

#[test]
fn output_levels_follow_their_actual_units_and_expire_on_replacement() {
    let mut tree = fixture();
    let hp = "/devices/7/outputs/11/CRMonitorLevelTapered";
    tree.set_value(hp, 0.25.into());
    let mut m = mixer(tree);
    m.select_panel_device(7);
    let [mon, phones] = m.panel_surface().outputs.as_slice() else { panic!("missing outputs") };
    assert_eq!(mon.knob, Some(PanelControl::Level));
    assert_eq!(phones.knob, Some(PanelControl::Headphones(1)));
    assert_eq!(m.surface_headphone_mix(mon), None);
    assert_eq!(m.surface_headphone_mix(phones).as_deref(), Some("CUE 1"));
    assert_eq!(m.surface_output_db(mon), Some(-24.0));
    assert_eq!(m.surface_output_db(phones), Some(tapers::monitor::db_from_tapered(0.25)));
    m.store_mut().apply([(hp.into(), 5.0.into())]);
    assert_eq!(m.surface_output_db(&m.panel_surface().outputs[1]), None);
    m.store_mut().load(Snapshot::new(fixture(), Default::default()));
    assert_eq!(m.surface_device(), None);
    m.pump();
    assert_eq!(m.surface_device(), Some(7));
    assert!(m.panel_surface().outputs[1].report.level.is_none());
    assert_eq!(m.surface_headphone_mix(&m.panel_surface().outputs[1]).as_deref(), Some("CUE 1"));
    let path = "/devices/7/outputs/11/MixInSource";
    m.store_mut().apply([(path.into(), "default".into())]);
    assert_eq!(m.surface_headphone_mix(&m.panel_surface().outputs[1]).as_deref(), Some("MON"));
    m.store_mut().apply([(path.into(), Value::Null)]);
    assert_eq!(m.surface_headphone_mix(&m.panel_surface().outputs[1]), None);
}

#[test]
fn stale_observer_controls_never_become_ordinary_monitor_writes() {
    let mut m = mixer(fixture());
    m.store_mut().set_engine_writes(true);
    m.select_panel_device(7);
    let id = |strip: &str, control| ControlId { strip: strip.into(), control };
    let path = "/devices/2/outputs/9/CRMonitorLevelTapered";
    let stale = id("panel-previous-level", Control::MonitorLevel);
    m.apply(&Action::Set(stale.clone(), 0.9));
    m.apply(&Action::Reset(stale, 0.8));
    m.apply(&Action::Tap(id("desktop-1", Control::Desktop("stop".into()))));
    m.apply(&Action::Tap(id("/devices/7/inputs/4", Control::DirectMonitor(false))));
    assert_eq!(m.store().value(path), Some(&Value::Number(0.5)));
    assert!(m.take_taps().is_empty());
    assert!(m.store().writer().writes_enabled);
    assert!(m.desktop().is_none() && m.panel_control(PanelControl::Level).is_none());
    m.apply(&Action::Set(id("monitor", Control::MonitorLevel), 0.7));
    assert_eq!(m.store().value(path), Some(&Value::Number(0.7)));
}

#[test]
fn a_late_observer_cannot_substitute_device_zero_for_a_selected_unit() {
    let mut observer = Tree::new();
    observer.set_value("/devices/0/DeviceTypeID", "Apollo Twin MkII".into());
    observer.set_value("/devices/0/PanelReadOnly", true.into());
    observer.set_value("/devices/0/inputs/0/preamps/0/Gain", 23.0.into());
    for selected in [7, 0] {
        let mut m = mixer(fixture());
        m.store_mut().set_engine_writes(true);
        m.select_panel_device(selected);
        m.store_mut().load(Snapshot::new(observer.clone(), Default::default()));
        m.pump();
        assert_eq!(m.surface_device(), (selected == 0).then_some(0));
        assert!(!m.store().writer().writes_enabled);
        if selected != 0 {
            assert!(m.panel_surface().inputs.is_empty());
            assert!(!m.surface_ready());
        }
    }
}

#[test]
fn malformed_observer_and_its_replacement_remain_locked() {
    let mut tree = fixture();
    tree.set_value("/devices/0/PanelReadOnly", Value::Null);
    let mut store = Store::from_snapshot(Snapshot::new(tree, Default::default()));
    store.set_engine_writes(true);
    let mut m = EngineMixer::new(store);
    assert!(!m.store().writer().writes_enabled);
    m.select_panel_device(7);
    m.pump();
    assert!(m.surface_device().is_none());
    m.store_mut().load(Snapshot::new(fixture(), Default::default()));
    m.pump();
    m.apply(&Action::Toggle(ControlId { strip: "monitor".into(), control: Control::WritesEnabled }));
    m.apply(&Action::Set(ControlId { strip: "monitor".into(), control: Control::MonitorLevel }, 0.2));
    assert!(!m.store().writer().writes_enabled);
    assert_eq!(m.store().value("/devices/2/outputs/9/CRMonitorLevelTapered"), Some(&Value::Number(0.5)));
}

#[cfg(all(feature = "panel-compat", target_os = "linux"))]
#[test]
fn ordinary_mixers_cannot_attach_the_transport() {
    let m = mixer(fixture()).with_monitor_socket(Some("/unused".into())).with_desktop(true);
    assert!(m.desktop().is_none());
    assert!(m.panel_monitor_status().is_none());
}

fn wait(m: &mut EngineMixer, ready: &dyn Fn(&EngineMixer) -> bool) {
    use std::time::{Duration, Instant};

    let end = Instant::now() + Duration::from_secs(10);
    while !ready(m) {
        assert!(Instant::now() < end, "meter timeout: {:?}", m.store().status());
        m.pump();
        std::thread::sleep(Duration::from_millis(5));
    }
}

#[test]
fn headphone_meter_pushes_track_availability_without_changing_monitor() {
    use ua_engine::{MeterPaths, MeterReading, MockEngine, MockOptions, Property};

    let mut tree = fixture();
    tree.set_value("/devices/7/DeviceOnline", true.into());
    let mon = MeterPaths::new("/devices/7/outputs/9/meters/0");
    let hp = MeterPaths::new("/devices/7/outputs/11/meters/0");
    let missing = MeterPaths::new("/devices/7/outputs/11/meters/1");
    tree.set_value(&mon.level(), (-24.0).into());
    tree.set_value(&hp.level(), (-77.0).into());
    tree.set_value(&hp.clip(), false.into());
    let mut unsupported = Property::with_value((-77.0).into());
    unsupported.extra.insert("meter_available".into(), false.into());
    tree.set_property(&missing.level(), unsupported);
    let mut snapshot = mixer(tree.clone());
    snapshot.select_panel_device(7);
    assert_eq!(snapshot.surface_meter_sample(&hp), Some(MeterReading::SILENT));

    let server = MockEngine::start(tree, MockOptions::default()).unwrap();
    let mut m = EngineMixer::connect(server.endpoint(), false);
    m.select_panel_device(7);
    wait(&mut m, &|m| m.surface_live() && m.surface_meter(&hp).updates >= 2);
    let monitor = m.surface_meter_sample(&mon).unwrap();
    assert_eq!(monitor.level_db, -24.0);
    assert!(!m.store().subscribed_paths().contains(&format!("{}/value", missing.level())));
    m.store().meters().ingest(&missing.level(), &(-9.0).into());
    assert_eq!(m.surface_meter_sample(&missing), None);

    server.push(&hp.level(), -8.0);
    server.push(&hp.clip(), true);
    wait(&mut m, &|m| m.surface_meter_sample(&hp).is_some_and(|r| r.level_db == -8.0 && r.clip));
    server.push(&hp.level(), Value::Null);
    wait(&mut m, &|m| m.surface_meter_sample(&hp).is_none());
    server.push(&hp.clip(), false);
    server.push(&hp.level(), -77.0);
    wait(&mut m, &|m| m.surface_meter_sample(&hp).is_some_and(|r| r.level_db == MeterReading::FLOOR && !r.clip));
    server.push(&hp.level(), -18.0);
    wait(&mut m, &|m| m.surface_meter(&hp).level_db == -18.0);
    assert_eq!(m.surface_meter_sample(&mon), Some(monitor));

    // No pulse advertised. Wake still re-reads steady levels missed in sleep.
    m.set_background(true);
    m.store().meters().ingest(&hp.level(), &(-55.0).into());
    m.set_background(false);
    wait(&mut m, &|m| m.surface_meter(&hp).level_db == -18.0);
    assert!(!server.received_commands().iter().any(|c| c.contains("/MeterPulse")));
    assert!(server.write_commands().is_empty());
}

#[test]
fn stock_pulse_gates_only_the_display_and_refreshes_deltas_after_sleep() {
    use ua_engine::{MeterPaths, MockEngine, MockOptions};

    let mut tree = fixture();
    let lane = MeterPaths::new("/devices/7/outputs/9/meters/0");
    tree.set_value("/devices/7/DeviceOnline", true.into());
    tree.set_value("/MeterPulse", 10.0.into());
    tree.set_value(&lane.level(), (-24.0).into());
    tree.set_value(&lane.peak(), (-24.0).into());
    tree.set_value(&lane.clip(), true.into());
    let server = MockEngine::start(tree, MockOptions::default()).unwrap();
    let mut m = EngineMixer::connect(server.endpoint(), true);
    m.select_panel_device(7);
    wait(&mut m, &|m| m.surface_live() && m.store().meters().pulse() == 10);
    assert_eq!(m.surface_meter_sample(&lane), None); // cached subscribe reply
    server.push("/MeterPulse", 11.0);
    wait(&mut m, &|m| m.surface_meter(&lane).level_db == -24.0);

    // Duplicates do not keep a stalled socket fresh. The mixer stays writable.
    server.push("/MeterPulse", 11.0);
    wait(&mut m, &|m| m.surface_meter_sample(&lane).is_none());
    assert!(m.surface_live() && m.store().writer().writes_enabled);
    server.push("/MeterPulse", 12.0);
    wait(&mut m, &|m| m.surface_meter(&lane).level_db == -24.0);

    // A one-tick transient between frames is still in the engine's peak hold.
    server.push(&lane.level(), -3.0);
    server.push(&lane.peak(), -3.0);
    server.push("/MeterPulse", 13.0);
    server.push(&lane.level(), -24.0);
    server.push("/MeterPulse", 14.0);
    wait(&mut m, &|m| m.store().meters().pulse() == 14);
    let sample = m.surface_meter_sample(&lane).unwrap();
    assert_eq!((sample.level_db, sample.peak_db), (-24.0, -3.0));

    m.set_background(true);
    assert_eq!(m.surface_meter_sample(&lane), None);
    // Emulate a stale client cache. The peer now has a different steady level.
    m.store().meters().ingest(&lane.level(), &(-55.0).into());
    m.set_background(false);
    assert_eq!(m.surface_meter_sample(&lane), None);
    wait(&mut m, &|m| m.store().meter(&lane.base).level_db == -24.0);
    server.push("/MeterPulse", 15.0);
    wait(&mut m, &|m| m.surface_meter(&lane).level_db == -24.0);
    assert!(m.surface_meter(&lane).clip);

    // Some peers omit null fields entirely on subscribe. Advancing the
    // counter must not revive pre-sleep level, peak or clip readings.
    m.set_background(true);
    server.set_node(&lane.base, &serde_json::json!({}));
    let pulses = m.store().meters().stats().pulses;
    m.set_background(false);
    wait(&mut m, &|m| m.store().meters().stats().pulses > pulses);
    server.push("/MeterPulse", 16.0);
    wait(&mut m, &|m| m.store().meters().last_panel_progress().is_some());
    assert_eq!(m.surface_meter_sample(&lane), None);
    server.push(&lane.level(), -20.0);
    wait(&mut m, &|m| m.surface_meter(&lane).level_db == -20.0);
    let sample = m.surface_meter_sample(&lane).unwrap();
    assert_eq!(sample.peak_db, ua_engine::MeterReading::FLOOR);
    assert!(!sample.clip);
}
