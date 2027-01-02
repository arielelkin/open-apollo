//! Exercise ordinary panel hits against the same engine as the rack.
use std::time::{Duration, Instant};
use engine_model::{EngineMixer, PanelControl, PanelControl::*};
use rack::{Action, Control, ControlId, MixerModel};
use ua_engine::{Command, CommandSink, ConnectionState, MockEngine, MockOptions, Property, Status, Tree, Value};
use serde_json::json;

fn tree() -> Tree {
    let mut t = Tree::new();
    for (device, model) in [(0, "Apollo x4"), (3, "Apollo x8p")] {
        let unit = format!("/devices/{device}");
        t.set_value(&format!("{unit}/DeviceOnline"), true.into());
        t.set_value(&format!("{unit}/DeviceTypeID"), model.into());
        let knob = |value| Property::from_json(&json!({"type":"float","min":0,"max":1,"value":value}));
        let mon = format!("{unit}/outputs/9");
        t.set_property(&format!("{mon}/CRMonitorLevelTapered"), knob(0.5));
        t.set_value(&format!("{mon}/CRMonitorLevel"), (if device == 0 { -13.5 } else { -12.0 }).into());
        for key in ["Mute", "DimOn", "MixToMono"] {
            t.set_value(&format!("{mon}/{key}"), false.into());
        }
        for index in 0..4 {
            let input = format!("{unit}/inputs/{index}");
            t.set_property(&format!("{input}/IOType"), Property::from_json(&json!({
                "type":"string","value":"Mic","values":["Line","Mic"],"enabled":true
            })));
            t.set_value(&format!("{input}/Mute"), false.into());
            t.set_value(&format!("{input}/Stereo"), (index == 2).into());
            let p = format!("{input}/preamps/0");
            t.set_property(&format!("{p}/GainTapered"), knob(0.0));
            t.set_value(&format!("{p}/Gain"), 10.0.into());
            for key in ["LowCut", "Phase", "Pad", "48V", "HiZ"] {
                t.set_value(&format!("{p}/{key}"), false.into());
            }
        }
    }
    t
}

fn live(server: &MockEngine) -> EngineMixer {
    let mut m = EngineMixer::connect(server.endpoint(), true);
    m.select_panel_device(0);
    wait_live(&mut m);
    m
}

fn wait_live(m: &mut EngineMixer) {
    let deadline = Instant::now() + Duration::from_secs(10);
    loop {
        m.pump();
        if m.store().status() == &Status::Live && m.store().connection().unwrap().status() == ConnectionState::Ready {
            return;
        }
        assert!(Instant::now() < deadline);
        std::thread::sleep(Duration::from_millis(5));
    }
}

fn gesture(m: &mut EngineMixer, id: ControlId, value: f64) {
    m.apply(&Action::GestureBegin(id.clone()));
    m.apply(&Action::Set(id.clone(), value));
    m.apply(&Action::GestureEnd(id));
}

fn trace(panel: bool) -> Vec<String> {
    let server = MockEngine::start(tree(), MockOptions::default()).unwrap();
    let mut m = live(&server);
    for (kind, control, strip) in [
        (Level, Control::MonitorLevel, "monitor"),
        (Gain(0), Control::Preamp("preamp_gain".into()), "/devices/0/inputs/0"),
        (Mute, Control::MonitorMute, "monitor"),
        (Mono, Control::MonitorMono, "monitor"),
        (Dim, Control::MonitorDim, "monitor"),
        (InputMute(0), Control::Mute, "/devices/0/inputs/0"),
        (LowCut(0), Control::Preamp("low_cut".into()), "/devices/0/inputs/0"),
        (Phase(0), Control::Preamp("phase".into()), "/devices/0/inputs/0"),
        (MicPad(0), Control::Preamp("pad".into()), "/devices/0/inputs/0"),
        (MicLine(0), Control::InputSource(0), "/devices/0/inputs/0"),
        (Link(2), Control::Menu(rack::menu::MenuCmd::Link), "/devices/0/inputs/2"),
    ] {
        let id = if panel {
            m.pump();
            let hit = m.surface_control(kind).unwrap();
            assert_eq!(PanelControl::from_surface_id(&hit), Some(kind));
            hit
        } else {
            ControlId { strip: strip.into(), control }
        };
        match kind {
            Level => {
                let t = 28.0 / 54.0;
                let db = ua_engine::tapers::monitor::db_from_tapered(t);
                gesture(&mut m, id, if panel { Level.encoder(db).0 } else { t });
            }
            Gain(_) => gesture(&mut m, id, 11.0 / 55.0),
            _ if panel => m.apply(&Action::Tap(id)),
            _ => m.apply(&Action::Toggle(id)),
        }
    }
    let deadline = Instant::now() + Duration::from_secs(10);
    while server.write_commands().len() < 33 {
        assert!(Instant::now() < deadline, "{:?}", server.write_commands());
        std::thread::sleep(Duration::from_millis(5));
    }
    assert_eq!(m.store().writer().gesture_depth(), 0);
    server.write_commands()
}

#[test]
fn rack_and_panel_emit_the_same_edits_and_undo_brackets() {
    assert_eq!(trace(true), trace(false));
}

#[test]
fn bindings_require_both_write_gates_a_known_online_unit_and_a_current_capability() {
    let mut t = tree();
    let input = "/devices/0/inputs/1";
    t.set_value(&format!("{input}/preamps/0/HiZ"), Value::Null);
    t.set_property("/devices/0/inputs/0/Stereo", Property::from_json(&json!({"value":false,"enabled":false})));
    t.set_property("/devices/0/inputs/2/Stereo", Property::from_json(&json!({"value":true,"readonly":true})));
    t.set_property(&format!("{input}/Mute"), Property::from_json(&json!({"value":true,"readonly":true})));
    t.set_property("/devices/0/inputs/0/Mute", Property::from_json(&json!({"value":false,"read_only":true})));
    t.set_property("/devices/0/outputs/9/DimOn", Property::from_json(&json!({"value":false,"enabled":false})));
    let server = MockEngine::start(t, MockOptions::default()).unwrap();
    let mut m = live(&server);
    assert_eq!(m.surface_encoder(Level, -13.5), (165.0 / 192.0, 192));
    for kind in [Gain(1), MicPad(1), InputMute(0), InputMute(1), Dim, Phantom(0), Link(0), Link(2), Headphones(1), InputMonitoring(0), Direct(0)] {
        assert!(m.surface_control(kind).is_none(), "{kind:?}");
    }
    let stale = m.surface_control(Mute).unwrap();
    m.store_mut().set_writes_enabled(false);
    assert!(m.surface_control(Mute).is_none());
    m.store_mut().set_writes_enabled(true);
    m.store().connection().unwrap().set_allow_writes(false);
    m.apply(&Action::Tap(stale));
    assert_eq!(m.surface_flag("/devices/0/outputs/9/Mute"), Some(false));
    m.store_mut().set_engine_writes(true);
    m.store_mut().apply([("/devices/0/DeviceTypeID".into(), "Unknown".into())]);
    assert!(m.surface_control(Mute).is_none());
    assert!(server.write_commands().is_empty());
}

#[test]
fn link_requires_the_exact_pair_and_a_current_leader_hit() {
    let mut t = tree();
    t.set_value("/devices/0/inputs/1/IOType", Value::Null);
    t.set_value("/devices/3/inputs/3/Active", false.into());
    let server = MockEngine::start(t, MockOptions { withhold_echoes: true, ..MockOptions::default() }).unwrap();
    let mut m = live(&server);
    assert!(m.surface_control(Link(0)).is_none()); // next physical row is 2
    let other = m.surface_control(Link(2)).unwrap();
    m.select_panel_device(3);
    assert!(m.surface_control(Link(1)).is_none());
    m.apply(&Action::Tap(other));
    let leader = "/devices/3/inputs/2/Stereo";
    let stale = m.surface_control(Link(2)).unwrap();
    m.apply(&Action::Tap(stale.clone()));
    m.pump();
    assert_eq!(m.surface_flag(leader), Some(false));
    m.apply(&Action::Tap(stale));
    assert_eq!(m.surface_flag(leader), Some(false));

    refresh_other_input(&mut m);
    let hit = m.surface_control(Link(0)).unwrap();
    server.push("/devices/3/inputs/1/IOType", "Line");
    refresh_other_input(&mut m);
    m.apply(&Action::Tap(hit));
    assert_eq!(m.surface_flag("/devices/3/inputs/0/Stereo"), Some(false));
    assert!(m.surface_control(Link(0)).is_none());
    server.push("/devices/3/inputs/1/IOType", "Mic");
    refresh_other_input(&mut m);
    m.apply(&Action::Tap(m.surface_control(Link(0)).unwrap()));
    m.pump();
    assert_eq!(m.surface_flag("/devices/3/inputs/0/Stereo"), Some(true));
    assert_eq!(m.surface_flag("/devices/3/inputs/1/Stereo"), Some(false));
    m.select_panel_device(0);
    assert_eq!(m.surface_flag("/devices/0/inputs/2/Stereo"), Some(true));
}

#[test]
fn linking_never_offers_to_copy_phantom_or_overwrite_a_live_instrument_or_unison() {
    let server = MockEngine::start(tree(), MockOptions::default()).unwrap();
    let mut m = live(&server);
    for channel in [0, 1] {
        let base = format!("/devices/0/inputs/{channel}/preamps/0");
        for field in ["48V", "HiZ"] {
            let path = format!("{base}/{field}");
            let before = m.surface_control(Link(0)).unwrap();
            for value in [Value::Bool(true), Value::Null] {
                m.store_mut().apply([(path.clone(), value)]);
                assert!(m.surface_control(Link(0)).is_none(), "{path}");
            }
            m.store_mut().apply([(path, false.into())]);
            m.apply(&Action::Tap(before));
            assert_eq!(m.surface_flag("/devices/0/inputs/0/Stereo"), Some(false));
        }
        let path = m.store().topology_for_device(0).unwrap().input(channel).unwrap()
            .preamp.as_ref().unwrap().unison.effect_name();
        m.store_mut().apply([(path.clone(), "Preamp".into())]);
        assert!(m.surface_control(Link(0)).is_none());
        m.store_mut().apply([(path, "".into())]);
    }
    // Unlink doesn't copy settings. Don't strand an existing stereo pair.
    m.store_mut().apply([("/devices/0/inputs/2/preamps/0/48V".into(), true.into())]);
    assert!(m.surface_control(Link(2)).is_some());
}

#[test]
fn disconnection_never_becomes_a_displayable_snapshot() {
    let server = MockEngine::start(tree(), MockOptions::default()).unwrap();
    let mut m = live(&server);
    assert!(m.surface_ready());
    m.store_mut().disconnect();
    m.pump();
    assert!(!m.surface_live());
    assert!(!m.surface_ready());
    assert!(m.surface_control(Mute).is_none());
    let mut snap = ua_engine::Snapshot::new(tree(), Default::default());
    snap.info.source = Some("disconnected".into());
    m.store_mut().load(snap);
    m.pump();
    assert!(m.surface_ready());
    assert!(m.surface_control(Mute).is_none());
}

#[test]
fn linked_mute_targets_the_leader_and_monitor_stays_on_the_primary_unit() {
    let server = MockEngine::start(tree(), MockOptions::default()).unwrap();
    let mut m = live(&server);
    let stale = m.surface_control(Mute).unwrap();
    m.select_panel_device(3);
    assert!(m.surface_control(Mute).is_none() && m.surface_control(Level).is_none());
    assert_eq!(m.surface_encoder(Level, -12.0), (168.0 / 192.0, 192));
    assert_eq!(m.surface_ring_position(Headphones(1), -84.0), 0.032520);
    assert!(m.surface_control(Gain(3)).is_none());
    assert!(m.surface_control(Gain(2)).is_some());
    let right = m.surface_control(InputMute(3)).unwrap();
    m.apply(&Action::Tap(right.clone()));
    assert_eq!(m.surface_input_mute(2), Some(true));
    assert_eq!(m.surface_input_mute(3), Some(true));
    assert_eq!(m.surface_flag("/devices/3/inputs/3/Mute"), Some(false));
    m.apply(&Action::Tap(right));
    assert_eq!(m.surface_input_mute(3), Some(true));
    m.select_panel_device(0);
    m.apply(&Action::Tap(stale));
    assert_eq!(m.surface_flag("/devices/0/outputs/9/Mute"), Some(false));
}

#[test]
fn held_turn_survives_own_edits_but_expires_on_source_change_or_owner_change() {
    let server = MockEngine::start(tree(), MockOptions::default()).unwrap();
    let mut m = live(&server);
    let hit = m.surface_control(Gain(0)).unwrap();
    m.apply(&Action::GestureBegin(hit.clone()));
    m.apply(&Action::Set(hit.clone(), 0.2));
    assert_eq!(m.surface_control(Gain(0)).as_ref(), Some(&hit));
    assert!(m.panel_turning(Gain(0)));
    m.store_mut().apply([("/devices/0/inputs/0/preamps/0/HiZ".into(), true.into())]);
    m.apply(&Action::Set(hit.clone(), 1.0));
    assert_eq!(m.store().writer().gesture_depth(), 0);
    assert_eq!(m.surface_number("/devices/0/inputs/0/preamps/0/GainTapered"), Some(0.2));
    assert!(!m.panel_turning(Gain(0)));
    assert_eq!(m.panel_preview(Gain(0)), None);
    assert_eq!(m.panel_monitor_status(), Some("Adjustment interrupted"));
    m.select_panel_device(3);
    assert_eq!(m.panel_monitor_status(), None);
    let mut other = live(&server);
    gesture(&mut other, hit, 1.0);
    assert_eq!(other.store().writer().gesture_depth(), 0);
    assert_ne!(other.surface_number("/devices/0/inputs/0/preamps/0/GainTapered"), Some(1.0));
}

const LEVEL: &str = "/devices/0/outputs/9/CRMonitorLevel";
const TAPERED: &str = "/devices/0/outputs/9/CRMonitorLevelTapered";

// An unrelated GET also lets initial subscription values arrive before
// injecting changes directly into the store.
fn refresh_other_input(m: &mut EngineMixer) {
    let before = m.store().node_revision();
    assert!(m.store_mut().refresh("/devices/0/inputs/1"));
    let deadline = Instant::now() + Duration::from_secs(10);
    while m.store().node_revision() == before {
        assert!(Instant::now() < deadline);
        m.pump();
        std::thread::sleep(Duration::from_millis(2));
    }
}

#[test]
fn stock_turn_tints_only_the_edited_knob_while_echoes_are_delayed() {
    let server = MockEngine::start(tree(), MockOptions { withhold_echoes: true, ..MockOptions::default() }).unwrap();
    let mut m = live(&server);
    refresh_other_input(&mut m);
    for (kind, other, targets) in [(Gain(0), Gain(1), [21.0, 32.0]), (Level, Gain(0), [-18.0, -18.5])] {
        let id = m.surface_control(kind).unwrap();
        m.apply(&Action::GestureBegin(id.clone()));
        assert!(!m.panel_turning(kind));
        for db in targets {
            m.apply(&Action::Set(id.clone(), kind.encoder(db).0));
            assert!(m.panel_turning(kind));
            assert_eq!(m.panel_preview(kind), Some(db));
            assert!(!m.panel_turning(other));
            assert_eq!(m.panel_preview(other), None);
            assert_eq!(m.surface_control(kind).as_ref(), Some(&id));
            assert!(!m.panel_change_pending());
        }
        m.apply(&Action::GestureEnd(id));
        assert!(!m.panel_turning(kind));
        assert_eq!(m.panel_preview(kind), None);
        assert_eq!(m.panel_monitor_status(), None);
        assert_eq!(m.store().writer().gesture_depth(), 0);
    }
}

struct Queue(std::sync::mpsc::Sender<Command>);
impl CommandSink for Queue {
    fn send_command(&self, command: Command) -> bool { self.0.send(command).is_ok() }
}

#[test]
fn refused_gain_is_visible_across_release_and_unrelated_actions() {
    // Defer delivery to the mock so even the pump inside GestureEnd
    // cannot see the refusal until the next action is in place.
    let gain = "/devices/0/inputs/0/preamps/0/GainTapered";
    let db = "/devices/0/inputs/0/preamps/0/Gain";
    for case in ["held", "released", "before MON", "during MON", "tap", "cancel", "regrab", "selection", "tree"] {
        let server = MockEngine::start(tree(), MockOptions::default()).unwrap();
        server.refuse(gain, 0.2);
        let mut m = live(&server);
        refresh_other_input(&mut m);
        let (tx, rx) = std::sync::mpsc::channel();
        m.store_mut().set_sink(Queue(tx));
        let id = m.surface_control(Gain(0)).unwrap();
        m.apply(&Action::GestureBegin(id.clone()));
        m.apply(&Action::Set(id.clone(), 0.2));
        assert_eq!(m.panel_preview(Gain(0)), Some(21.0));
        if case != "held" {
            m.apply(&Action::GestureEnd(id.clone()));
            assert_eq!(m.store().writer().gesture_depth(), 0);
            assert!(!m.panel_turning(Gain(0)));
            assert!(!m.panel_change_pending());
            assert_eq!(m.panel_preview(Gain(0)), None);
            assert_eq!(m.panel_monitor_status(), None);
        }
        let mon = m.surface_control(Level).unwrap();
        let start_mon = |m: &mut EngineMixer| {
            m.apply(&Action::GestureBegin(mon.clone()));
            m.apply(&Action::Set(mon.clone(), Level.encoder(-18.0).0));
        };
        match case {
            "during MON" => start_mon(&mut m),
            "tap" => m.apply(&Action::Tap(m.surface_control(Mute).unwrap())),
            "cancel" => { m.cancel_surface_drag(); }
            "regrab" => m.apply(&Action::GestureBegin(m.surface_control(Gain(0)).unwrap())),
            "selection" => { m.select_panel_device(3); m.select_panel_device(0); }
            "tree" => {
                let before = m.store().tree_revision();
                m.store_mut().connect(server.endpoint(), ua_engine::Options {
                    allow_writes: true, ..Default::default()
                });
                wait_live(&mut m);
                assert!(m.store().tree_revision() > before);
            }
            _ => (),
        }
        let set = rx.try_iter().find(|c| matches!(c, Command::Set { path, .. } if path.starts_with(gain))).unwrap();
        m.store().connection().unwrap().send(set).unwrap();
        let deadline = Instant::now() + Duration::from_secs(10);
        while m.store().refusals().next().is_none() || m.surface_number(db) != Some(10.0) {
            assert!(Instant::now() < deadline, "{case}");
            m.pump();
            std::thread::sleep(Duration::from_millis(2));
        }
        if matches!(case, "selection" | "tree") {
            assert_eq!(m.panel_monitor_status(), None);
            continue;
        }
        if case == "before MON" { start_mon(&mut m); }
        assert_eq!(m.panel_monitor_status(), Some("Change refused"), "{case}");
        assert!(!m.panel_turning(Gain(0)));
        assert_eq!(m.panel_preview(Gain(0)), None);
        let monitor = case.ends_with("MON");
        assert_eq!(m.panel_turning(Level), monitor);
        assert_eq!(m.store().writer().gesture_depth(), if monitor { 1 } else { 0 });
        let sent = m.store().writer().sent_count();
        m.apply(&Action::Set(id, 1.0));
        assert_eq!(m.surface_encoder(Gain(0), 21.0), Gain(0).encoder(10.0));
        assert_eq!(m.store().writer().sent_count(), sent);
        if monitor { m.apply(&Action::GestureEnd(mon)); }
        if case == "released" {
            std::thread::sleep(Duration::from_secs(2));
            m.pump();
            assert_eq!(m.panel_monitor_status(), None);
        }
    }
}

#[test]
fn monitor_drag_never_raises_an_intermediate_readback_on_a_cut_or_return() {
    use rack::{Hit, HitKind, Interaction, Rect};
    use ua_engine::tapers::monitor;
    for model in ["Apollo x4", "Apollo x8p"] {
        let options = MockOptions { withhold_echoes: true, ..MockOptions::default() };
        let mut t = tree();
        t.set_value("/devices/0/DeviceTypeID", model.into());
        let server = MockEngine::start(t, options).unwrap();
        let mut m = live(&server);
        refresh_other_input(&mut m);
        m.store_mut().set_echo_hold(Duration::ZERO);
        let taper = monitor::for_model(model).unwrap();
        for code in 0..=192 {
            let db = monitor::db_from_hw(code);
            let value = taper.tapered_from_db(db);
            for fine in [false, true] {
                m.store_mut().apply([(LEVEL.into(), db.into()), (TAPERED.into(), value.into())]);
                let id = m.surface_control(Level).unwrap();
                let (value, steps) = m.surface_encoder(Level, db);
                assert_eq!((value, steps), (f64::from(code) / 192.0, 192));
                let hit = Hit {
                    id, rect: Rect::new(0.0, 0.0, 20.0, 20.0),
                    kind: HitKind::Encoder { value, steps, span: 300.0 },
                };
                let mut input = Interaction::default();
                for a in input.pointer_down(&[hit], 1.0, 1.0, false) { m.apply(&a); }
                let before = m.store().writer().sent_count();
                for a in input.pointer_move(10.0, 1.0, fine) { m.apply(&a); }
                assert_eq!(m.store().writer().sent_count(), before);
                for y in [1.05, 4000.0, 4000.0, 1.0] {
                    let before = m.store().writer().sent_count();
                    let previous = m.surface_number(LEVEL).unwrap();
                    for a in input.pointer_move(10.0, y, fine) { m.apply(&a); }
                    let level = m.surface_number(LEVEL).unwrap();
                    assert!(level <= db, "{model}, code {code}, fine={fine}, y={y}, {level} > {db}");
                    if y == 4000.0 { assert_eq!(level, -96.0); }
                    if level == previous { assert_eq!(m.store().writer().sent_count(), before); }
                    assert_eq!(m.store().writer().gesture_depth(), 1);
                }
                assert_eq!(m.surface_number(LEVEL), Some(db), "return from cut");
                for a in input.pointer_up() { m.apply(&a); }
                assert_eq!(m.store().writer().gesture_depth(), 0);
                let id = m.surface_control(Level).unwrap();
                gesture(&mut m, id, (value + 1.0 / 192.0).min(1.0));
                assert_eq!(m.surface_number(LEVEL), Some((db + 0.5).min(0.0)), "{model} {code}");
            }
        }
    }
}

#[test]
fn primary_x8p_requires_coherent_readings_and_survives_the_daemon_companion() {
    let mut t = tree();
    t.set_value("/devices/0/DeviceTypeID", "Apollo x8p".into());
    t.set_value(TAPERED, (14.0 / 48.0).into());
    t.set_value(LEVEL, (-30.0).into());
    let server = MockEngine::start(t, MockOptions::default()).unwrap();
    let mut m = live(&server);
    refresh_other_input(&mut m);
    assert!(m.surface_control(Level).is_none());
    m.store_mut().apply([(LEVEL.into(), (-28.0).into())]);
    let id = m.surface_control(Level).unwrap();
    m.store_mut().set_echo_hold(Duration::from_millis(40));
    m.apply(&Action::GestureBegin(id.clone()));
    m.apply(&Action::Set(id.clone(), Level.encoder(-12.0).0));
    assert_eq!(m.surface_number(LEVEL), Some(-12.0));
    server.push(LEVEL, -12.0);
    refresh_other_input(&mut m);
    std::thread::sleep(Duration::from_millis(50));
    m.pump();
    assert_eq!(m.surface_control(Level).as_ref(), Some(&id));
    m.apply(&Action::Set(id.clone(), Level.encoder(-11.5).0));
    assert_eq!(m.surface_number(LEVEL), Some(-11.5));
    m.apply(&Action::GestureEnd(id));
}

const LEFT_GAIN: &str = "/devices/0/inputs/2/preamps/0/GainTapered";
const RIGHT_GAIN: &str = "/devices/0/inputs/3/preamps/0/GainTapered";
const RIGHT_DB: &str = "/devices/0/inputs/3/preamps/0/Gain";

#[test]
fn custom_gain_text_blocks_standard_turns_on_linked_and_unlinked_inputs() {
    let custom = "/devices/0/inputs/3/preamps/0/PreampGainCustomDisplayText";
    let link = "/devices/0/inputs/2/Stereo";
    let mut t = tree();
    t.set_value(custom, "---".into());
    let server = MockEngine::start(t, MockOptions::default()).unwrap();
    let mut m = live(&server);
    refresh_other_input(&mut m);
    let stale = m.surface_control(Gain(2)).unwrap();
    assert_eq!(m.surface_gain_custom_text(3), None);

    server.push(custom, "Step  4");
    refresh_other_input(&mut m);
    assert_eq!(m.surface_gain_custom_text(2), None);
    assert_eq!(m.surface_gain_custom_text(3), Some("Step  4"));
    assert!(m.surface_control(Gain(2)).is_none());
    gesture(&mut m, stale, 0.2);
    assert_eq!(m.store().writer().gesture_depth(), 0);

    server.push(link, false);
    refresh_other_input(&mut m);
    assert_eq!(m.surface_gain_custom_text(3), Some("Step  4"));
    assert!(m.surface_control(Gain(2)).is_some());
    assert!(m.surface_control(Gain(3)).is_none());

    m.store_mut().apply([(custom.into(), Value::Null)]);
    assert_eq!(m.surface_gain_custom_text(3), None);
    assert!(m.surface_control(Gain(3)).is_some());
    assert!(server.write_commands().is_empty());
}

#[test]
fn linked_gain_accepts_staggered_or_batched_echoes_and_cancels_on_conflict() {
    for order in ["tapered first", "db first", "together"] {
        let server = MockEngine::start(tree(), MockOptions::default()).unwrap();
        let mut m = live(&server);
        refresh_other_input(&mut m);
        let id = m.surface_control(Gain(2)).unwrap();
        m.apply(&Action::GestureBegin(id.clone()));
        m.apply(&Action::Set(id.clone(), 0.2));
        let mut pair = [(RIGHT_GAIN.into(), 0.2.into()), (RIGHT_DB.into(), 21.0.into())];
        if order == "db first" { pair.reverse(); }
        if order == "together" {
            m.store_mut().apply(pair);
        } else {
            for change in pair {
                m.store_mut().apply([change]);
                m.pump();
                assert_eq!(m.surface_control(Gain(2)).as_ref(), Some(&id), "{order}");
            }
        }
        m.apply(&Action::Set(id.clone(), 0.4));
        assert_eq!(m.surface_number(LEFT_GAIN), Some(0.4));
        // The second pair can arrive in the opposite order. A conflicting
        // change on either stream must still end the gesture.
        let conflict = if order == "db first" { (RIGHT_GAIN, 0.6) } else { (RIGHT_DB, 31.0) };
        m.store_mut().apply([(conflict.0.into(), conflict.1.into())]);
        m.apply(&Action::Set(id, 1.0));
        assert_eq!(m.store().writer().gesture_depth(), 0);
        assert_eq!(m.surface_number(LEFT_GAIN), Some(0.4));
        refresh_other_input(&mut m);
        let writes: Vec<_> = server.write_commands().into_iter().filter(|s| s.contains("/Gain")).collect();
        assert_eq!(writes, [format!("set {LEFT_GAIN}/value 0.2"), format!("set {LEFT_GAIN}/value 0.4")]);
    }
}

#[test]
fn last_linked_echo_between_render_and_press_preserves_the_drawn_hit() {
    let server = MockEngine::start(tree(), MockOptions::default()).unwrap();
    let mut m = live(&server);
    refresh_other_input(&mut m);
    let id = m.surface_control(Gain(2)).unwrap();
    gesture(&mut m, id, 0.2);
    let id = m.surface_control(Gain(2)).unwrap();
    m.store_mut().apply([(RIGHT_GAIN.into(), 0.2.into()), (RIGHT_DB.into(), 21.0.into())]);
    m.apply(&Action::GestureBegin(id.clone()));
    assert_eq!(m.store().writer().gesture_depth(), 1);
    m.apply(&Action::Set(id.clone(), 0.4));
    assert_eq!(m.surface_number(LEFT_GAIN), Some(0.4));
    m.apply(&Action::GestureEnd(id));
    assert_eq!(m.store().writer().gesture_depth(), 0);
}

#[test]
fn linked_gain_regrab_accepts_only_outstanding_echoes_from_the_previous_turn() {
    for staggered in [false, true] {
        let server = MockEngine::start(tree(), MockOptions::default()).unwrap();
        let mut m = live(&server);
        refresh_other_input(&mut m);
        let id = m.surface_control(Gain(2)).unwrap();
        gesture(&mut m, id, 0.2);
        assert_eq!(m.store().writer().gesture_depth(), 0);
        if staggered {
            m.store_mut().apply([(RIGHT_GAIN.into(), 0.2.into())]);
            m.pump();
        }
        let id = m.surface_control(Gain(2)).unwrap();
        m.apply(&Action::GestureBegin(id.clone()));
        m.apply(&Action::Set(id.clone(), 0.4));
        m.store_mut().apply([(RIGHT_GAIN.into(), 0.2.into()), (RIGHT_DB.into(), 21.0.into())]);
        m.apply(&Action::Set(id.clone(), 0.6));
        assert_eq!(m.surface_number(LEFT_GAIN), Some(0.6));
        assert_eq!(m.store().writer().gesture_depth(), 1);
        // After a newer echo the old value is an external edit.
        m.store_mut().apply([(RIGHT_GAIN.into(), 0.4.into()), (RIGHT_DB.into(), 32.0.into())]);
        m.pump();
        assert_eq!(m.store().writer().gesture_depth(), 1);
        m.store_mut().apply([(RIGHT_GAIN.into(), 0.2.into())]);
        m.apply(&Action::Set(id, 0.8));
        assert_eq!(m.store().writer().gesture_depth(), 0);
        assert_eq!(m.surface_number(LEFT_GAIN), Some(0.6));
    }
}

#[test]
fn linked_echoes_expire_on_owner_tree_or_link_change_even_with_identical_paths() {
    for changed in ["owner", "tree", "selection", "link", "timeout"] {
        let server = MockEngine::start(tree(), MockOptions::default()).unwrap();
        let mut m = live(&server);
        refresh_other_input(&mut m);
        let id = m.surface_control(Gain(2)).unwrap();
        gesture(&mut m, id, 0.2);
        match changed {
            "owner" => m = live(&server),
            "tree" => {
                let before = m.store().tree_revision();
                m.store_mut().connect(server.endpoint(), ua_engine::Options {
                    allow_writes: true, ..Default::default()
                });
                wait_live(&mut m);
                assert!(m.store().tree_revision() > before);
            }
            "selection" => {
                m.select_panel_device(3);
                m.select_panel_device(0);
            }
            "link" => {
                let link = "/devices/0/inputs/2/Stereo";
                m.store_mut().apply([(link.into(), false.into()), (link.into(), true.into())]);
            }
            _ => std::thread::sleep(Duration::from_millis(365)),
        }
        refresh_other_input(&mut m);
        let id = m.surface_control(Gain(2)).unwrap();
        m.apply(&Action::GestureBegin(id.clone()));
        m.apply(&Action::Set(id.clone(), 0.4));
        assert_eq!(m.store().writer().gesture_depth(), 1, "{changed}");
        m.store_mut().apply([(RIGHT_GAIN.into(), 0.2.into()), (RIGHT_DB.into(), 21.0.into())]);
        m.apply(&Action::Set(id, 0.6));
        assert_eq!(m.store().writer().gesture_depth(), 0, "{changed}");
        assert_eq!(m.surface_number(LEFT_GAIN), Some(0.4), "{changed}");
    }
}

#[test]
fn conflicting_push_after_echo_cancels_before_hold_release() {
    let server = MockEngine::start(tree(), MockOptions::default()).unwrap();
    let mut m = live(&server);
    refresh_other_input(&mut m);
    // Record the cut locally. The mock must still report the restored
    // pair when the store rereads both properties after the hold.
    let (tx, rx) = std::sync::mpsc::channel();
    m.store_mut().set_sink(Queue(tx));
    m.store_mut().set_echo_hold(Duration::from_millis(150));
    let id = m.surface_control(Level).unwrap();
    m.apply(&Action::GestureBegin(id.clone()));
    m.apply(&Action::Set(id.clone(), 0.0));
    m.store_mut().apply([
        (TAPERED.into(), 0.0.into()), (LEVEL.into(), (-96.0).into()),
        (TAPERED.into(), 0.5.into()), (LEVEL.into(), (-13.5).into()),
    ]);
    m.apply(&Action::Set(id, 1.0));
    assert_eq!(m.store().writer().gesture_depth(), 0);
    assert_eq!(m.surface_number(TAPERED), Some(0.0));
    assert_eq!(m.panel_monitor_status(), Some("Adjustment interrupted"));
    assert!(!m.panel_turning(Level));
    assert_eq!(m.panel_preview(Level), None);
    std::thread::sleep(Duration::from_millis(160));
    m.pump();
    refresh_other_input(&mut m);
    let writes = rx.try_iter().filter(|c| matches!(c, Command::Set { path, .. } if path.starts_with(TAPERED)));
    assert_eq!(writes.count(), 1);
    assert_eq!(m.surface_number(TAPERED), Some(0.5));
    assert_eq!(m.surface_number(LEVEL), Some(-13.5));
}

#[test]
fn monitor_switches_require_the_sibling_and_a_consistent_role() {
    let base = "/devices/0/outputs/9";
    for (missing, present) in [("Mute", "MixToMono"), ("MixToMono", "Mute")] {
        for null in [false, true] {
            let mut t = tree();
            t.remove_subtree(base);
            t.set_value(TAPERED, 0.5.into());
            t.set_value(&format!("{base}/{present}"), false.into());
            if null { t.set_value(&format!("{base}/{missing}"), Value::Null); }
            let server = MockEngine::start(t, MockOptions::default()).unwrap();
            let m = live(&server);
            assert!(m.surface_control(Mute).is_none());
            assert!(m.surface_control(Mono).is_none());
        }
    }
    let mut t = tree();
    t.set_value(&format!("{base}/IOType"), "Cue".into());
    let server = MockEngine::start(t, MockOptions::default()).unwrap();
    let m = live(&server);
    for kind in [Mute, Mono, Level, Dim] { assert!(m.surface_control(kind).is_none()); }
}

#[test]
fn changes_to_the_other_register_bit_or_linked_switch_invalidate_a_hit() {
    let server = MockEngine::start(tree(), MockOptions::default()).unwrap();
    let mut m = live(&server);
    refresh_other_input(&mut m);
    for (kind, sibling) in [
        (Mute, "/devices/0/outputs/9/MixToMono"),
        (Mono, "/devices/0/outputs/9/Mute"),
        (Phase(2), "/devices/0/inputs/3/preamps/0/Phase"),
        (MicPad(2), "/devices/0/inputs/3/preamps/0/Pad"),
        (LowCut(2), "/devices/0/inputs/3/preamps/0/LowCut"),
    ] {
        let id = m.surface_control(kind).unwrap();
        m.store_mut().apply([(sibling.into(), true.into())]);
        m.apply(&Action::Tap(id));
        assert_eq!(m.store().writer().sent_count(), 0);
    }
}

#[test]
fn os_defaults_are_independent_live_confirmations_for_the_single_current_unit() {
    use rack::model::OsDefaults;
    const SOURCE: &str = "/openapollo/pipewire/DefaultSource";
    const SINK: &str = "/openapollo/pipewire/DefaultSink";
    const AVAILABLE: &str = "/openapollo/pipewire/Available";
    let mut t = tree();
    t.set_value(SOURCE, "apollo_mic_1".into());
    t.set_value(SINK, "apollo_headphones".into());
    let ambiguous = MockEngine::start(t.clone(), MockOptions::default()).unwrap();
    assert_eq!(live(&ambiguous).os_defaults(), OsDefaults::default());

    t.remove_subtree("/devices/3");
    let server = MockEngine::start(t, MockOptions::default()).unwrap();
    let mut m = EngineMixer::connect(server.endpoint(), false);
    wait_live(&mut m);
    let both = OsDefaults { input: true, output: true };
    assert_eq!(m.os_defaults(), both);
    m.select_panel_device(3);
    assert_eq!(m.os_defaults(), OsDefaults::default());
    m.select_panel_device(0);
    assert_eq!(m.os_defaults(), both);
    m.store_mut().apply([(SOURCE.into(), "".into())]);
    assert_eq!(m.os_defaults(), OsDefaults { input: false, output: true });
    m.store_mut().apply([(SOURCE.into(), "apollo_mic_1".into()), (SINK.into(), "other".into())]);
    assert_eq!(m.os_defaults(), OsDefaults { input: true, output: false });
    m.store_mut().apply([(SOURCE.into(), Value::Null), (SINK.into(), true.into())]);
    assert_eq!(m.os_defaults(), OsDefaults::default());
    m.store_mut().apply([(SOURCE.into(), "apollo_mic_1".into()), (SINK.into(), "apollo_monitor".into())]);
    for value in [false.into(), "true".into(), Value::Null] {
        m.store_mut().apply([(AVAILABLE.into(), value)]);
        assert_eq!(m.os_defaults(), OsDefaults::default());
    }
    m.store_mut().apply([(AVAILABLE.into(), true.into())]);
    m.pump();
    assert_eq!(m.os_defaults(), both);
    m.store_mut().disconnect();
    assert_eq!(m.os_defaults(), OsDefaults::default());
    assert!(server.write_commands().is_empty());
}
