//! Exercise the real read-only connection with a synthetic observer.
mod fake_daemon;
use engine_model::EngineMixer;
use fake_daemon::pump_until;
use rack::{Action, Control, ControlId, MixerModel};
use ua_engine::{MockEngine, MockOptions, Property, Status, Tree, Value, tapers};

fn report(tree: &mut Tree, path: &str, value: impl Into<Value>) {
    let mut p = Property::with_value(value.into());
    p.extra.insert("panel_readback".into(), true.into());
    tree.set_property(path, p);
}

fn map() -> Tree {
    let mut t = Tree::new();
    t.set_value("/devices/0/PanelReadOnly", true.into());
    t.set_value("/devices/0/DeviceOnline", true.into());
    t.set_value("/MeterPulse", 1.0.into());
    for i in 0..2 {
        let input = format!("/devices/0/inputs/{i}");
        report(&mut t, &format!("{input}/IOType"), "Mic");
        report(&mut t, &format!("{input}/DirectMonitor"), if i == 0 { "off" } else { "on" });
        report(&mut t, &format!("{input}/Stereo"), true);
        let pre = format!("{input}/preamps/0");
        report(&mut t, &format!("{pre}/Gain"), 38.0 + i as f64);
        report(&mut t, &format!("{pre}/GainTapered"), 0.5);
        for key in ["48V", "Pad", "LowCut", "Phase"] {
            report(&mut t, &format!("{pre}/{key}"), false);
        }
        t.set_value(&format!("{pre}/HiZ"), true.into());
    }
    t.set_value("/devices/0/outputs/1/CRMonitorLevelTapered", 1.0.into());
    let mon = "/devices/0/outputs/6";
    report(&mut t, &format!("{mon}/CRMonitorLevel"), -54.0);
    report(&mut t, &format!("{mon}/CRMonitorLevelTapered"), 0.2);
    for flag in ["Mute", "DimOn", "MixToMono"] {
        report(&mut t, &format!("{mon}/{flag}"), true);
    }
    t.set_value(&format!("{mon}/meters/0/MeterLevel"), 0.0.into());
    report(&mut t, &format!("{mon}/meters/2/MeterLevel"), Value::Null);
    report(&mut t, &format!("{mon}/meters/4/MeterLevel"), -10.0);
    t.set_value("/devices/0/outputs/9/IOType", "Headphone".into());
    report(&mut t, "/devices/0/outputs/9/CRMonitorLevel", -96.0);
    t
}

#[test]
fn fresh_observations_only() {
    let server = MockEngine::start(map(), MockOptions { daemon_style: true, ..Default::default() }).unwrap();
    let mut m = EngineMixer::connect_panel(server.endpoint());
    pump_until(&mut m, "subscribed", |m| *m.store().status() == Status::Live && m.store().meters().pulse() == 1);
    assert!(!m.panel_live());
    server.push("/MeterPulse", 2.0);
    server.push("/MeterPulse", 3.0);
    pump_until(&mut m, "panel", EngineMixer::panel_live);
    assert_eq!(m.monitor().readout, "-54.0 dB");
    assert!(m.monitor().mute && m.monitor().mono);
    assert_eq!(m.panel_headphone_db().map(tapers::format_headphone_db).as_deref(), Some("MIN"));
    let inputs = &m.store().topology().all_inputs;
    assert_eq!(inputs.len(), 2);
    assert_eq!(m.panel_source(&inputs[0]).as_deref(), Some("MIC"));
    assert_eq!(m.panel_input_monitoring(&inputs[0]), Some(false));
    assert_eq!(m.panel_input_monitoring(&inputs[1]), Some(true));
    assert_eq!(m.panel_number("/devices/0/inputs/1/preamps/0/Gain"), Some(39.0));
    assert_eq!(m.panel_flag("/devices/0/inputs/0/preamps/0/HiZ"), None);
    assert_eq!(m.monitor_meters().left, 0.0);
    assert!(m.monitor_meters().right > 0.0);
    let level = "/devices/0/outputs/6/meters/2/MeterLevel";
    server.push("/devices/0/inputs/0/DirectMonitor", "changing");
    pump_until(&mut m, "unconfirmed send", |m| {
        m.panel_live() && m.panel_input_monitoring(&m.store().topology().all_inputs[0]).is_none()
    });
    server.push(level, -6.0);
    pump_until(&mut m, "meter returns", |m| m.monitor_meters().left > 0.0);
    server.push(level, Value::Null);
    pump_until(&mut m, "meter gap", |m| m.monitor_meters().left == 0.0);
    for control in [Control::WritesEnabled, Control::MonitorMute] {
        m.apply(&Action::Toggle(ControlId { strip: "monitor".into(), control }));
    }
    assert!(m.monitor().mute);
    assert!(!m.store().connection().unwrap().allows_writes());
    server.push("/devices/0/outputs/6/Mute", 0.0);
    pump_until(&mut m, "invalid switch", |m| !m.panel_live());
    assert!(m.monitor().readout.is_empty());
    assert_eq!(m.panel_headphone_db(), None);
    server.push("/devices/0/outputs/6/Mute", false);
    server.push("/MeterPulse", 4.0);
    pump_until(&mut m, "valid switch", EngineMixer::panel_live);
    assert!(!m.monitor().mute);
    pump_until(&mut m, "stalled heartbeat", |m| !m.panel_live());
    assert_eq!(m.monitor_meters().right, 0.0);
    m.quit();
    assert!(server.write_commands().is_empty());
}

#[test]
fn rack_and_panel_share_readings_but_only_the_rack_accepts_a_normal_engine() {
    let observer = MockEngine::start(map(), MockOptions::default()).unwrap();
    let mut regular = map();
    regular.set_value("/devices/0/PanelReadOnly", false.into());
    let engine = MockEngine::start(regular, MockOptions::default()).unwrap();
    let options = ua_engine::Options { console_hello: false, ..Default::default() };
    let mut store = ua_engine::Store::new();
    store.connect(observer.endpoint(), options.clone());
    let mut rack = EngineMixer::new(store);
    let mut panel = EngineMixer::connect_panel(observer.endpoint());
    for model in [&mut rack, &mut panel] {
        pump_until(model, "subscribed", |m| *m.store().status() == Status::Live && m.store().meters().pulse() == 1);
    }
    observer.push("/MeterPulse", 2.0);
    observer.push("/MeterPulse", 3.0);
    for model in [&mut rack, &mut panel] {
        pump_until(model, "panel", EngineMixer::panel_live);
        let inputs = model.inputs();
        assert_eq!(inputs.len(), 2);
        assert_eq!(model.preamp(&inputs[1]).unwrap().gain_text, "39 dB");
        assert!(model.session_name().contains("HP MIN"));
        model.store_mut().connect(engine.endpoint(), options.clone());
        pump_until(model, "replacement", |m| *m.store().status() == Status::Live);
        assert!(!model.panel_live());
        assert_eq!(model.inputs().len(), 1);
        assert!(!model.store().writer().writes_enabled);
        assert!(!model.store().connection().unwrap().allows_writes());
    }
    assert!(rack.session_name().contains("Engine changed"));
    assert!(panel.monitor().readout.is_empty());
    assert!(panel.panel_headphone_db().is_none());
}

#[test]
fn marker_correction_rebuilds_preamp_and_meter_layout() {
    let mut tree = map();
    tree.set_value("/devices/0/PanelReadOnly", 1.0.into());
    let mon = "/devices/0/outputs/6";
    tree.remove_subtree(&format!("{mon}/meters/4"));
    report(&mut tree, &format!("{mon}/meters/2/MeterLevel"), -6.0);
    report(&mut tree, &format!("{mon}/meters/2/MeterPeakLevel"), -3.0);
    report(&mut tree, &format!("{mon}/meters/2/MeterClip"), true);
    let server = MockEngine::start(tree, MockOptions::default()).unwrap();
    let mut store = ua_engine::Store::new();
    store.connect(server.endpoint(), ua_engine::Options { console_hello: false, ..Default::default() });
    let mut rack = EngineMixer::new(store);
    pump_until(&mut rack, "initial map", |m| *m.store().status() == Status::Live && m.store().meters().pulse() == 1);
    assert_eq!(rack.inputs().len(), 1);
    assert!(!rack.panel_live());
    rack.set_background(true);
    server.push("/devices/0/PanelReadOnly", true);
    server.push("/MeterPulse", 2.0);
    server.push("/MeterPulse", 3.0);
    pump_until(&mut rack, "corrected observer", EngineMixer::panel_live);
    assert_eq!(rack.inputs().len(), 2);
    let frame = rack.monitor_meters();
    assert!(frame.left > 0.0 && frame.peak_left > 0.0 && frame.clip_left);
    assert_eq!((frame.right, frame.peak_right, frame.clip_right), (0.0, 0.0, false));
    assert!(!server.received_commands().iter().any(|c| c.starts_with("set /Sleep true")));
}
