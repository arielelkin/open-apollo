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
