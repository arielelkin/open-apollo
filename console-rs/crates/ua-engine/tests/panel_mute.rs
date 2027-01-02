#![cfg(all(feature = "local-socket", target_os = "linux"))]

mod common;
use common::{drain_until, wait_until};
use serde_json::json;
use std::io::{BufRead, BufReader, Write};
use std::os::unix::fs::{DirBuilderExt, PermissionsExt};
use std::os::unix::net::{UnixListener, UnixStream};
use std::time::Duration;
use ua_engine::{
    Command, Endpoint, Json, Options, PanelGesture, PanelReceipt, PanelRole, PanelValue, PendingPanel, Status, Store,
    Tree, Value,
};

const WAIT: Duration = Duration::from_secs(4);
const NONCE: &str = "0123456789abcdef0123456789abcdef";
const MUTE: &str = "/devices/0/outputs/17/Mute";
const CONTROLS: &str = "/devices/0/PanelControls";
type Peer = BufReader<UnixStream>;

fn tree() -> Json {
    Tree::from_flat_controls(&[
        json!({"path":"/MeterPulse","type":"int64","readonly":true,"value":1}),
        json!({"path":"/devices/0/PanelReadOnly","type":"bool","readonly":true,"value":true}),
        json!({"path":"/devices/0/DeviceOnline","type":"bool","readonly":true,"value":true}),
        json!({"path":CONTROLS,"type":"string","readonly":true,"value":format!("{NONCE} mute"),
            "panel_control":true,"panel_backend":"engine-v1","panel_mute_only":true}),
        json!({"path":"/devices/0/outputs/17/IOType","type":"string","readonly":true,"value":"Monitor"}),
        json!({"path":"/devices/0/outputs/17/CRMonitorLevel","type":"float","readonly":true,
            "panel_readback":true,"value":-24.0}),
        json!({"path":MUTE,"type":"bool","readonly":true,"panel_readback":true,
            "panel_action":"mute-on","value":false}),
    ])
    .node_json("/")
}

fn command(peer: &mut Peer) -> String {
    let mut buf = Vec::new();
    peer.read_until(0, &mut buf).unwrap();
    assert_eq!(buf.pop(), Some(0));
    String::from_utf8(buf).unwrap()
}

fn attach(tree: Json, enabled: bool) -> (Store, Peer) {
    let (mut store, mut peer) = begin(Store::new(), tree, enabled);
    tick(&mut peer, 2);
    drain_until(&mut store, "pulse", WAIT, |s| s.meters().last_panel_progress().is_some());
    (store, peer)
}

fn begin(store: Store, tree: Json, enabled: bool) -> (Store, Peer) {
    connect(store, tree, enabled, false, false)
}

fn connect(mut store: Store, tree: Json, enabled: bool, outputs: bool, gains: bool) -> (Store, Peer) {
    let dir = std::env::temp_dir().join(format!("ua-{}", ua_engine::random_network_id()));
    std::fs::DirBuilder::new().mode(0o700).create(&dir).unwrap();
    let path = dir.join("engine.sock");
    let listener = UnixListener::bind(&path).unwrap();
    std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600)).unwrap();
    store.connect(
        Endpoint::new("127.0.0.1", 0),
        Options {
            local_socket: Some(path.clone()),
            allow_panel_mute: enabled,
            allow_panel_outputs: outputs,
            allow_panel_preamps: gains,
            allow_writes: true,
            send_identity: false,
            reconnect: false,
            ..Options::default()
        },
    );
    drain_until(&mut store, "connection", WAIT, |s| s.status() == &Status::Loading);
    let (stream, _) = listener.accept().unwrap();
    std::fs::remove_file(path).unwrap();
    std::fs::remove_dir(dir).unwrap();
    stream.set_read_timeout(Some(WAIT)).unwrap();
    let mut peer = BufReader::new(stream);
    assert_eq!(command(&mut peer), "get /?func_id=1&recursive=1");
    let root = json!({"path":"/","parameters":{"func_id":1},"data":tree});
    write!(peer.get_mut(), "{root}\0").unwrap();
    drain_until(&mut store, "tree", WAIT, |s| s.status() == &Status::Live);
    assert!(store.panel_offer(PanelRole::Mute).is_none());
    assert_eq!(command(&mut peer), "subscribe mode=multi");
    let batch = command(&mut peer);
    assert!(batch.starts_with("subscribe ") && batch.contains(CONTROLS) && batch.contains(MUTE));
    for (path, property) in store.tree().properties() {
        if property.extra.get("panel_session").and_then(Json::as_bool) == Some(true)
            || (path.ends_with("/DirectMonitor") && store.tree().panel_reports(path))
        {
            assert!(batch.contains(&format!("{path}/value")), "missing subscription to {path}");
        }
    }
    (store, peer)
}

fn tick(peer: &mut Peer, first: u64) {
    for n in [first, first + 1] {
        let tick = json!({"path":"/MeterPulse/value","data":n});
        write!(peer.get_mut(), "{tick}\0").unwrap();
    }
}

fn request(store: &mut Store, peer: &mut Peer) -> (PendingPanel, Json) {
    let offer = store.panel_offer(PanelRole::Mute).unwrap();
    assert_eq!(offer.property(), MUTE);
    assert!(offer.mute_only());
    assert_eq!(offer.current(), PanelValue::Bool(false));
    assert!(store.panel_offer(PanelRole::Level).is_none());
    assert!(store.request_panel(&offer, PanelValue::Bool(false), PanelGesture::begin()).is_err());
    let pending = store.request_panel(&offer, PanelValue::Bool(true), PanelGesture::begin()).unwrap();
    assert!(store.request_panel(&offer, PanelValue::Bool(true), PanelGesture::begin()).is_err());
    let frame = command(peer);
    let (until, id) = frame
        .strip_prefix(&format!("set {MUTE}/value?if_panel={NONCE}&expected=false&until_ns="))
        .unwrap()
        .strip_suffix(" true")
        .unwrap()
        .split_once("&func_id=")
        .unwrap();
    let id = id.parse::<u64>().unwrap();
    assert!(id > 1);
    assert!(until.parse::<i64>().unwrap() > 0);
    (
        pending,
        json!({"path":format!("{MUTE}/value"),"parameters":{
        "if_panel":NONCE,"expected":"false","until_ns":until,"func_id":id},"data":true}),
    )
}

fn receipt(pending: PendingPanel, expected: PanelReceipt) {
    wait_until("receipt", WAIT, || {
        let Some(result) = pending.try_take() else { return false };
        assert_eq!(result, expected);
        true
    });
}

fn same_user() -> bool {
    let uid = rustix::process::getuid();
    !uid.is_root() && uid == rustix::process::geteuid()
}

#[test]
fn shared_meter_activity_does_not_make_another_connection_writable() {
    if !same_user() {
        return;
    }
    let (mut first, mut a) = attach(tree(), true);
    let (mut other, mut b) = begin(Store::with_meters(first.meters().clone()), tree(), true);
    tick(&mut a, 4);
    drain_until(&mut first, "first progressed", WAIT, |s| s.meters().pulse() == 5);
    assert_eq!(other.meters().pulse(), 5);
    assert!(other.panel_offer(PanelRole::Mute).is_none());
    tick(&mut b, 6);
    drain_until(&mut other, "second progressed", WAIT, |s| s.panel_offer(PanelRole::Mute).is_some());
}

#[test]
fn pumping_the_same_live_session_cannot_extend_the_click() {
    if !same_user() {
        return;
    }
    let (mut store, mut peer) = attach(tree(), true);
    let offer = store.panel_offer(PanelRole::Mute).unwrap();
    let click = PanelGesture::begin();
    std::thread::sleep(Duration::from_millis(510));
    tick(&mut peer, 4);
    drain_until(&mut store, "new pulse", WAIT, |s| s.meters().pulse() == 5);
    assert_eq!(store.panel_offer(PanelRole::Mute).as_ref(), Some(&offer));
    assert!(store.request_panel(&offer, PanelValue::Bool(true), click).is_err());
    // Reading the first valid frame also proves that the stale one was
    // never queued, even with no change in the mute state.
    let (pending, frame) = request(&mut store, &mut peer);
    write!(peer.get_mut(), "{frame}\0").unwrap();
    receipt(pending, PanelReceipt::Confirmed);
}

#[test]
fn one_session_no_raw_writes_or_optimism_and_late_receipts_are_inert() {
    if !same_user() {
        return;
    }
    let (mut store, mut peer) = attach(tree(), true);
    store.set_engine_writes(true);
    assert!(!store.writer().writes_enabled);
    assert!(!store.connection().unwrap().allows_writes());
    let handle = store.connection().unwrap();
    assert!(handle.send(Command::set_raw(format!("{MUTE}/value?if_panel={NONCE}"), "true")).is_err());
    assert!(handle.send(Command::get("/\0set /Sleep true")).is_err());
    assert!(handle.request("/\0set /Sleep true", false).wait(WAIT).is_err());
    store.commit(MUTE, true);
    let (pending, ack) = request(&mut store, &mut peer);
    assert_eq!(store.value(MUTE), Some(&Value::Bool(false)));
    let wire = ack.to_string();
    peer.get_mut().write_all(&wire.as_bytes()[..7]).unwrap();
    write!(peer.get_mut(), "{}\0", &wire[7..]).unwrap();
    receipt(pending, PanelReceipt::Confirmed);
    let read = store.connection().unwrap().request(MUTE, false);
    // A refused local request can also consume a function ID.
    let read_id = ack["parameters"]["func_id"].as_u64().unwrap() + 1;
    assert_eq!(command(&mut peer), format!("get {MUTE}?func_id={read_id}"));
    let mut wrong = ack.clone();
    wrong["parameters"]["func_id"] = json!(read_id);
    let reply = json!({"path":MUTE,"parameters":{"func_id":read_id},"data":false});
    write!(peer.get_mut(), "{ack}\0{wrong}\0{reply}\0").unwrap();
    assert_eq!(read.wait(WAIT).unwrap().value(), Some(Value::Bool(false)));
    store.drain();
    assert_eq!(store.value(MUTE), Some(&Value::Bool(false)));
    let push = json!({"path":format!("{MUTE}/value"),"data":true});
    write!(peer.get_mut(), "{push}\0").unwrap();
    drain_until(&mut store, "measured mute", WAIT, |s| s.value(MUTE) == Some(&Value::Bool(true)));
}

#[test]
fn exact_receipts_and_failed_transport() {
    if !same_user() {
        return;
    }
    use PanelReceipt::*;
    for (case, expected) in [
        ("declined", Declined),
        ("unknown", Unknown),
        ("wrong path", Unknown),
        ("extra", Unknown),
        ("id", Unknown),
        ("nonce", Unknown),
        ("null", Unknown),
        ("lost", Unknown),
        ("duplicate", Unknown),
        ("duplicate id", Unknown),
        ("successor", Unknown),
        ("changed", Unknown),
    ] {
        let (mut store, mut peer) = attach(tree(), true);
        let (pending, mut reply) = request(&mut store, &mut peer);
        match case {
            "declined" | "unknown" | "nonce" => {
                reply.as_object_mut().unwrap().remove("data");
                reply["error"] =
                    json!(if case == "unknown" { "openapollo.panel_unknown" } else { "openapollo.panel_declined" });
                if case == "nonce" {
                    reply["parameters"]["if_panel"] = json!("wrong");
                }
            }
            "wrong path" => reply["path"] = json!(MUTE),
            "successor" => reply["parameters"]["next_panel"] = json!(NEXT),
            "changed" => {
                reply.as_object_mut().unwrap().remove("data");
                reply["error"] = json!("openapollo.panel_changed");
            }
            "extra" => reply["parameters"]["other"] = json!("extra"),
            "id" => reply["parameters"]["func_id"] = json!("2"),
            "null" => reply["data"] = Json::Null,
            "lost" => {
                drop(peer);
                receipt(pending, expected);
                continue;
            }
            "duplicate" | "duplicate id" => {
                let wire = if case == "duplicate" {
                    reply.to_string().replace("\"data\":", "\"data\":false,\"data\":")
                } else {
                    reply.to_string().replace("\"func_id\":", "\"func_id\":10,\"func_id\":")
                };
                write!(peer.get_mut(), "{wire}\0").unwrap();
                drop(peer);
                receipt(pending, expected);
                continue;
            }
            _ => unreachable!(),
        }
        write!(peer.get_mut(), "{reply}\0").unwrap();
        receipt(pending, expected);
        store.drain();
        assert_eq!(store.value(MUTE), Some(&Value::Bool(false)));
        assert!(store.refusals().next().is_none());
    }
}

#[test]
fn typed_role_explicit_consent_and_observed_revision_are_required() {
    if !same_user() {
        return;
    }
    assert!(attach(tree(), false).0.panel_offer(PanelRole::Mute).is_none());
    let mut ambiguous = tree();
    ambiguous["children"]["devices"]["children"]["0"]["children"]["outputs"]["children"]["9"] =
        json!({"properties":{"IOType":{"type":"string","readonly":true,"value":"Monitor"}}});
    assert!(attach(ambiguous, true).0.panel_offer(PanelRole::Mute).is_none());
    for (path, value) in [
        ("/properties/PanelControls/panel_mute_only", json!(1)),
        ("/properties/PanelControls/value", json!(format!("{NONCE} mute "))),
        ("/children/outputs/children/17/properties/Mute/value", json!(0)),
        ("/children/outputs/children/17/properties/Mute/panel_action", json!("toggle")),
        ("/children/outputs/children/17/properties/Mute/readonly", json!(false)),
        ("/children/outputs/children/17/properties/IOType/value", json!("Headphone")),
    ] {
        let mut bad = tree();
        *bad.pointer_mut(&format!("/children/devices/children/0{path}")).unwrap() = value;
        assert!(attach(bad, true).0.panel_offer(PanelRole::Mute).is_none(), "{path}");
    }
    let (mut store, mut peer) = attach(tree(), true);
    let stale = store.panel_offer(PanelRole::Mute).unwrap();
    // Two clients can see precisely the same offer. An interaction that began
    // on one connection must never be resubmitted through the other one.
    let (mut other, _other_peer) = attach(tree(), true);
    assert!(other.panel_offer(PanelRole::Mute).is_some());
    assert!(other.request_panel(&stale, PanelValue::Bool(true), PanelGesture::begin()).is_err());
    store.apply([(CONTROLS.into(), format!("{NONCE} mute").into())]);
    assert_eq!(store.panel_offer(PanelRole::Mute).as_ref(), Some(&stale));
    let changes = json!({"path":"multi","data":[
        {"path":format!("{MUTE}/value"),"data":true},{"path":format!("{MUTE}/value"),"data":false},
        {"path":"/MeterPulse/value","data":4}
    ]});
    write!(peer.get_mut(), "{changes}\0").unwrap();
    wait_until("queued changes", WAIT, || store.meters().pulse() == 4);
    assert!(store.request_panel(&stale, PanelValue::Bool(true), PanelGesture::begin()).is_err());
    drain_until(&mut store, "resumed", WAIT, |s| s.panel_offer(PanelRole::Mute).is_some());
    assert!(store.request_panel(&stale, PanelValue::Bool(true), PanelGesture::begin()).is_err());
    store.apply([(CONTROLS.into(), "".into()), (CONTROLS.into(), format!("{NONCE} mute").into())]);
    assert!(store.panel_offer(PanelRole::Mute).is_none());
}

const NEXT: &str = "11111111111111111111111111111111";
const PROFILE: &str = "outputs level mute hp dim mono";
const LEVEL: &str = "/devices/0/outputs/17/CRMonitorLevel";
const HP: &str = "/devices/0/outputs/9/CRMonitorLevel";
const DIM: &str = "/devices/0/outputs/17/DimOn";
const MONO: &str = "/devices/0/outputs/17/MixToMono";

fn outputs() -> Json {
    let mut root = tree();
    let device = &mut root["children"]["devices"]["children"]["0"];
    let controls = &mut device["properties"]["PanelControls"];
    controls.as_object_mut().unwrap().remove("panel_mute_only");
    controls["value"] = json!(format!("{NONCE} {PROFILE}"));
    let rows = &mut device["children"]["outputs"]["children"];
    rows["9"] = json!({"properties":{
        "IOType":{"type":"string","readonly":true,"value":"Headphone"},
        "CRMonitorLevel":{"type":"float","readonly":true,"panel_readback":true,"panel_action":"hp","value":-20.5}
    }});
    let mon = &mut rows["17"]["properties"];
    mon["Mute"]["panel_action"] = json!("mute");
    mon["Mute"]["value"] = json!(true);
    mon["CRMonitorLevel"]["panel_action"] = json!("level");
    mon["DimOn"] = json!({"type":"bool","readonly":true,"panel_readback":true,"panel_action":"dim","value":false});
    mon["MixToMono"] = json!({"type":"bool","readonly":true,"panel_readback":true,"panel_action":"mono","value":true});
    root
}

fn full(tree: Json) -> (Store, Peer) {
    let (mut store, mut peer) = connect(Store::new(), tree, false, true, false);
    tick(&mut peer, 2);
    drain_until(&mut store, "private pulse", WAIT, |s| s.panel_pulse() == Some(3));
    (store, peer)
}

#[test]
fn complete_profile_and_separate_consent_are_required() {
    if !same_user() {
        return;
    }
    assert!(attach(outputs(), true).0.panel_offer(PanelRole::Level).is_none());
    assert!(full(tree()).0.panel_offer(PanelRole::Mute).is_none());
    let prefix = "/children/devices/children/0";
    for (path, value) in [
        ("/properties/PanelControls/panel_mute_only", json!(false)),
        ("/properties/PanelControls/value", json!(format!("{NONCE} outputs level mute dim hp mono"))),
        ("/properties/PanelControls/value", json!(format!("{} {PROFILE}", NONCE.to_uppercase()))),
        ("/properties/PanelControls/panel_backend", json!("other")),
        ("/children/outputs/children/9/properties/IOType/value", json!("Monitor")),
        ("/children/outputs/children/9/properties/CRMonitorLevel/value", json!(0.5)),
        ("/children/outputs/children/9/properties/CRMonitorLevel/value", json!(-96.5)),
        ("/children/outputs/children/9/properties/CRMonitorLevel/value", json!(-12.25)),
        ("/children/outputs/children/9/properties/CRMonitorLevel/type", json!("int")),
        ("/children/outputs/children/9/properties/CRMonitorLevel/panel_action", json!("level")),
        ("/children/outputs/children/17/properties/MixToMono/panel_readback", json!(false)),
        ("/children/outputs/children/17/properties/DimOn/value", json!(0)),
        ("/children/outputs/children/17/properties/Mute/panel_action", json!("mute-on")),
        ("/children/outputs/children/17/properties/CRMonitorLevel/readonly", json!(false)),
        ("/properties/DeviceOnline/value", json!(false)),
    ] {
        let mut bad = outputs();
        let (base, field) = path.rsplit_once('/').unwrap();
        bad.pointer_mut(&format!("{prefix}{base}")).unwrap()[field] = value;
        assert!(full(bad).0.panel_offer(PanelRole::Level).is_none(), "{path}");
    }
    for prop in [
        json!({"IOType":{"type":"string","readonly":true,"value":"Headphone"}}),
        json!({"CRMonitorLevelTapered":{"type":"float","panel_action":"level","value":0.5}}),
    ] {
        let mut bad = outputs();
        bad.pointer_mut(&format!("{prefix}/children/outputs/children")).unwrap()["6"] = json!({"properties":prop});
        assert!(full(bad).0.panel_offer(PanelRole::Mute).is_none());
    }
}

#[test]
fn all_roles_have_canonical_absolute_sets_and_require_observed_successors() {
    if !same_user() {
        return;
    }
    use PanelRole::*;
    use PanelValue::*;
    for (role, property, before, expected, target, raw, data) in [
        (Level, LEVEL, Db(-24.0), "-24.0", Db(-23.5), "-23.5", json!(-23.5)),
        (Mute, MUTE, Bool(true), "true", Bool(false), "false", json!(false)),
        (Hp, HP, Db(-20.5), "-20.5", Db(0.0), "0.0", json!(0.0)),
        (Dim, DIM, Bool(false), "false", Bool(true), "true", json!(true)),
        (Mono, MONO, Bool(true), "true", Bool(false), "false", json!(false)),
        (Level, LEVEL, Db(-24.0), "-24.0", Db(-96.0), "-96.0", json!(-96.0)),
    ] {
        let (mut store, mut peer) = full(outputs());
        let offer = store.panel_offer(role).unwrap();
        assert_eq!(offer.current(), before);
        assert_eq!(offer.property(), property);
        assert_eq!(offer.role(), role);
        assert!(!offer.mute_only());
        let wrong_type = if matches!(before, Bool(_)) { Db(-20.0) } else { Bool(true) };
        for bad in [before, wrong_type, Db(f64::NAN), Db(f64::INFINITY), Db(-0.0), Db(0.5), Db(-96.5), Db(-13.1)] {
            assert!(store.request_panel(&offer, bad, PanelGesture::begin()).is_err());
        }
        let gesture = PanelGesture::begin();
        let until = gesture.until_ns();
        let pending = store.request_panel(&offer, target, gesture).unwrap();
        assert!(store.panel_offer(Dim).is_none());
        assert_eq!(
            command(&mut peer),
            format!("set {property}/value?if_panel={NONCE}&expected={expected}&until_ns={until}&func_id=2 {raw}")
        );
        let ack = json!({"path":format!("{property}/value"),"parameters":{
            "if_panel":NONCE,"expected":expected,"until_ns":until.to_string(),"func_id":2,"next_panel":NEXT},"data":data});
        write!(peer.get_mut(), "{ack}\0").unwrap();
        receipt(pending, PanelReceipt::Applied(NEXT.into()));
        store.drain();
        assert!(store.panel_offer(role).is_none());
        assert_ne!(store.value(property), Some(&Value::from_json(&data)));
        let changes = json!({"path":"multi","data":[
            {"path":format!("{CONTROLS}/value"),"data":""},
            {"path":format!("{property}/value"),"data":data},
            {"path":format!("{CONTROLS}/value"),"data":format!("{NEXT} {PROFILE}")}
        ]});
        write!(peer.get_mut(), "{changes}\0").unwrap();
        drain_until(&mut store, "successor", WAIT, |s| s.panel_offer(role).is_some());
        let next = store.panel_offer(role).unwrap();
        assert!(next.continues(&offer, target, NEXT));
        assert!(!next.continues(&offer, target, NONCE));
        assert_eq!(store.panel_pulse(), Some(3));
        tick(&mut peer, 4);
        drain_until(&mut store, "later pulse", WAIT, |s| s.panel_pulse() == Some(5));
        assert_eq!(store.panel_offer(role), Some(next));
    }
}

#[test]
fn malformed_and_superseded_output_receipts_are_distinct() {
    if !same_user() {
        return;
    }
    use PanelReceipt::*;
    for (case, expected) in [
        ("missing", Unknown),
        ("wrong role", Unknown),
        ("wrong type", Unknown),
        ("wrong value", Unknown),
        ("wrong baseline", Unknown),
        ("negative zero", Unknown),
        ("reused", Unknown),
        ("uppercase", Unknown),
        ("duplicate", Unknown),
        ("exponent", Unknown),
        ("changed", Changed),
        ("declined", Declined),
        ("unknown", Unknown),
        ("changed with successor", Unknown),
        ("changed with data", Unknown),
    ] {
        let (mut store, mut peer) = full(outputs());
        let offer = store.panel_offer(PanelRole::Level).unwrap();
        let gesture = PanelGesture::begin();
        let until = gesture.until_ns();
        let pending = store.request_panel(&offer, PanelValue::Db(0.0), gesture).unwrap();
        assert!(command(&mut peer).ends_with("&func_id=2 0.0"));
        let mut reply = json!({"path":format!("{LEVEL}/value"),"parameters":{
            "if_panel":NONCE,"expected":"-24.0","until_ns":until.to_string(),"func_id":2,"next_panel":NEXT},"data":0.0});
        match case {
            "missing" => {
                reply["parameters"].as_object_mut().unwrap().remove("next_panel");
            }
            "wrong role" => reply["path"] = json!(format!("{HP}/value")),
            "wrong type" => reply["data"] = json!(false),
            "wrong value" => reply["data"] = json!(-0.5),
            "wrong baseline" => reply["parameters"]["expected"] = json!("-24"),
            "negative zero" => reply["data"] = json!(-0.0),
            "reused" => reply["parameters"]["next_panel"] = json!(NONCE),
            "uppercase" => reply["parameters"]["next_panel"] = json!(NONCE.to_uppercase()),
            "duplicate" | "exponent" => {
                let wire = if case == "duplicate" {
                    reply.to_string().replace("\"next_panel\":", "\"next_panel\":null,\"next_panel\":")
                } else {
                    reply.to_string().replace("\"data\":0.0", "\"data\":0e0")
                };
                write!(peer.get_mut(), "{wire}\0").unwrap();
                drop(peer);
                receipt(pending, expected);
                continue;
            }
            _ => {
                if case != "changed with data" {
                    reply.as_object_mut().unwrap().remove("data");
                }
                if case != "changed with successor" {
                    reply["parameters"].as_object_mut().unwrap().remove("next_panel");
                }
                reply["error"] = json!(format!("openapollo.panel_{}", case.split_whitespace().next().unwrap()));
            }
        }
        write!(peer.get_mut(), "{reply}\0").unwrap();
        drop(peer);
        receipt(pending, expected);
        store.drain();
        assert_eq!(store.value(LEVEL), Some(&Value::Number(-24.0)));
    }
}

#[test]
fn queued_movement_fences_submission_and_coalesced_reversals_break_continuation() {
    if !same_user() {
        return;
    }
    let (mut store, mut peer) = full(outputs());
    let offer = store.panel_offer(PanelRole::Level).unwrap();
    let changes = json!({"path":"multi","data":[
        {"path":format!("{DIM}/value"),"data":true},
        {"path":format!("{DIM}/value"),"data":false},
        {"path":"/MeterPulse/value","data":4}
    ]});
    write!(peer.get_mut(), "{changes}\0").unwrap();
    wait_until("pending changes", WAIT, || store.meters().pulse() == 4);
    let target = PanelValue::Db(-21.0);
    assert!(store.request_panel(&offer, target, PanelGesture::begin()).is_err());
    drain_until(&mut store, "new observation", WAIT, |s| s.panel_offer(PanelRole::Level).is_some());
    assert!(store.request_panel(&offer, target, PanelGesture::begin()).is_err());
    for movement in [true, false] {
        let (mut store, _peer) = full(outputs());
        let offer = store.panel_offer(PanelRole::Level).unwrap();
        if movement {
            store.apply([(HP.into(), (-20.0).into()), (HP.into(), (-20.5).into())]);
        } else {
            store.apply([(CONTROLS.into(), format!("{} {PROFILE}", "c".repeat(32)).into())]);
        }
        store.apply([(LEVEL.into(), (-21.0).into()), (CONTROLS.into(), format!("{NEXT} {PROFILE}").into())]);
        let next = store.panel_offer(PanelRole::Level).unwrap();
        assert!(next.same_session(&offer));
        assert!(!next.continues(&offer, target, NEXT));
    }
}

#[test]
fn signed_zero_measurements_share_one_positive_wire_baseline() {
    if !same_user() {
        return;
    }
    for (role, row, property, first, second) in [
        (PanelRole::Level, "17", LEVEL, json!(-0.0), json!(0.0)),
        (PanelRole::Hp, "9", HP, json!(0.0), json!(-0.0)),
        (PanelRole::Hp, "9", HP, json!(0), json!(-0.0)),
    ] {
        let mut root = outputs();
        let rows = &mut root["children"]["devices"]["children"]["0"]["children"]["outputs"]["children"];
        rows[row]["properties"]["CRMonitorLevel"]["value"] = first;
        let (mut store, mut peer) = full(root);
        let offer = store.panel_offer(role).unwrap();
        let PanelValue::Db(db) = offer.current() else { panic!() };
        assert_eq!(db.to_bits(), 0.0_f64.to_bits());
        let push = json!({"path":format!("{property}/value"),"data":second});
        write!(peer.get_mut(), "{push}\0").unwrap();
        tick(&mut peer, 4);
        drain_until(&mut store, "zero push", WAIT, |s| s.panel_pulse() == Some(5));
        assert_eq!(store.panel_offer(role).as_ref(), Some(&offer));
        assert!(store.panel_offer(PanelRole::Mute).is_some());
        let _pending = store.request_panel(&offer, PanelValue::Db(-0.5), PanelGesture::begin()).unwrap();
        assert!(command(&mut peer).starts_with(&format!("set {property}/value?if_panel={NONCE}&expected=0.0&")));
    }
}

#[test]
fn a_second_writer_ends_the_turn_before_its_readback_arrives() {
    if !same_user() {
        return;
    }
    let (mut store, mut peer) = full(outputs());
    let offer = store.panel_offer(PanelRole::Hp).unwrap();
    let target = PanelValue::Db(-21.0);
    let request = store.request_panel(&offer, target, PanelGesture::begin()).unwrap();
    assert!(command(&mut peer).ends_with("&func_id=2 -21.0"));

    // The first withdrawal belongs to our own turn. Another client can
    // use its successor before we get a second pulse.
    store.apply([(CONTROLS.into(), "".into()), (HP.into(), (-21.0).into())]);
    assert!(!request.interrupted(&store));
    store.apply([(CONTROLS.into(), format!("{NEXT} {PROFILE}").into())]);
    assert!(!request.interrupted(&store));
    store.apply([(CONTROLS.into(), "".into())]);
    assert!(request.interrupted(&store));
    assert_eq!(store.value(HP), Some(&Value::Number(-21.0)));

    // All four updates can also arrive together, before the next repaint.
    let (mut store, mut peer) = full(outputs());
    let offer = store.panel_offer(PanelRole::Hp).unwrap();
    let request = store.request_panel(&offer, target, PanelGesture::begin()).unwrap();
    assert!(command(&mut peer).ends_with("&func_id=2 -21.0"));
    let changes = json!({"path":"multi","data":[
        {"path":format!("{CONTROLS}/value"),"data":""},
        {"path":format!("{HP}/value"),"data":-21.0},
        {"path":format!("{CONTROLS}/value"),"data":format!("{NEXT} {PROFILE}")},
        {"path":format!("{CONTROLS}/value"),"data":""}
    ]});
    write!(peer.get_mut(), "{changes}\0").unwrap();
    tick(&mut peer, 4);
    drain_until(&mut store, "joint withdrawal", WAIT, |s| s.panel_pulse() == Some(5));
    assert_eq!(store.value(HP), Some(&Value::Number(-21.0)));
    assert!(request.interrupted(&store));
}

#[test]
fn a_reread_of_another_output_breaks_continuation() {
    if !same_user() {
        return;
    }
    let (mut store, mut peer) = full(outputs());
    let offer = store.panel_offer(PanelRole::Level).unwrap();
    let target = PanelValue::Db(-21.0);
    let pending = store.request_panel(&offer, target, PanelGesture::begin()).unwrap();
    assert!(!pending.interrupted(&store));
    assert!(command(&mut peer).ends_with("&func_id=2 -21.0"));
    let measured = json!({"path":format!("{LEVEL}/value"),"data":-21.0});
    write!(peer.get_mut(), "{measured}\0").unwrap();
    drain_until(&mut store, "measured level", WAIT, |s| s.value(LEVEL) == Some(&Value::Number(-21.0)));

    assert!(!pending.interrupted(&store));
    assert!(store.reread(DIM));
    assert_eq!(command(&mut peer), format!("get {DIM}/value?func_id=3"));
    let reply = json!({"path":format!("{DIM}/value"),"parameters":{"func_id":3},"data":true});
    write!(peer.get_mut(), "{reply}\0").unwrap();
    drain_until(&mut store, "reread dim", WAIT, |s| s.value(DIM) == Some(&Value::Bool(true)));
    assert!(pending.interrupted(&store));
    let grant = json!({"path":format!("{CONTROLS}/value"),"data":format!("{NEXT} {PROFILE}")});
    write!(peer.get_mut(), "{grant}\0").unwrap();
    drain_until(&mut store, "new grant", WAIT, |s| s.panel_offer(PanelRole::Level).is_some());
    let next = store.panel_offer(PanelRole::Level).unwrap();
    assert!(next.same_session(&offer));
    assert!(!next.continues(&offer, target, NEXT));
}

#[test]
fn grants_replaced_by_reread_or_recursive_refresh_cannot_return_by_push() {
    if !same_user() {
        return;
    }
    for recursive in [false, true] {
        let (mut store, mut peer) = full(outputs());
        assert_eq!(store.panel_offer(PanelRole::Mute).unwrap().nonce(), NONCE);
        let new_grant = format!("{NEXT} {PROFILE}");
        let reply = if recursive {
            assert!(store.refresh("/devices/0"));
            store.drain();
            assert_eq!(command(&mut peer), "get /devices/0?func_id=2&recursive=1");
            let mut device = store.tree().node_json("/devices/0");
            device["properties"]["PanelControls"]["value"] = json!(new_grant);
            json!({"path":"/devices/0","parameters":{"func_id":2},"data":device})
        } else {
            assert!(store.reread(CONTROLS));
            assert_eq!(command(&mut peer), format!("get {CONTROLS}/value?func_id=2"));
            json!({"path":format!("{CONTROLS}/value"),"parameters":{"func_id":2},"data":new_grant})
        };
        write!(peer.get_mut(), "{reply}\0").unwrap();
        drain_until(&mut store, "grant replaced", WAIT, |s| {
            s.panel_offer(PanelRole::Mute).is_some_and(|offer| offer.nonce() == NEXT)
        });

        let old_grant = format!("{NONCE} {PROFILE}");
        let replay = json!({"path":format!("{CONTROLS}/value"),"data":old_grant});
        write!(peer.get_mut(), "{replay}\0").unwrap();
        tick(&mut peer, 4);
        drain_until(&mut store, "replayed grant", WAIT, |s| s.panel_pulse() == Some(5));
        assert_eq!(store.value(CONTROLS), Some(&Value::String(old_grant)));
        assert!(store.panel_offer(PanelRole::Mute).is_none());
    }
}

#[test]
fn a_misaddressed_headphone_reply_cannot_replace_the_monitor_baseline() {
    if !same_user() {
        return;
    }
    let (mut store, mut peer) = full(outputs());
    assert!(store.reread(LEVEL));
    assert!(store.reread(DIM));
    assert_eq!(command(&mut peer), format!("get {LEVEL}/value?func_id=2"));
    assert_eq!(command(&mut peer), format!("get {DIM}/value?func_id=3"));
    let wrong = json!({"path":format!("{HP}/value"),"parameters":{"func_id":2},"data":-20.5});
    let correct = json!({"path":format!("{DIM}/value"),"parameters":{"func_id":3},"data":true});
    write!(peer.get_mut(), "{wrong}\0{correct}\0").unwrap();
    drain_until(&mut store, "reread dim", WAIT, |s| s.value(DIM) == Some(&Value::Bool(true)));
    assert_eq!(store.value(LEVEL), Some(&Value::Number(-24.0)));
}

#[test]
fn refresh_of_a_different_device_cannot_install_a_new_panel_grant() {
    if !same_user() {
        return;
    }
    let (mut store, mut peer) = full(outputs());
    assert!(store.refresh("/devices/0"));
    store.drain();
    assert_eq!(command(&mut peer), "get /devices/0?func_id=2&recursive=1");
    assert!(store.reread(DIM));
    assert_eq!(command(&mut peer), format!("get {DIM}/value?func_id=3"));
    let mut device = store.tree().node_json("/devices/0");
    device["properties"]["PanelControls"]["value"] = json!(format!("{NEXT} {PROFILE}"));
    let other = json!({"path":"/devices/1","parameters":{"func_id":2},"data":device});
    let correct = json!({"path":format!("{DIM}/value"),"parameters":{"func_id":3},"data":true});
    write!(peer.get_mut(), "{other}\0{correct}\0").unwrap();
    drain_until(&mut store, "readback after refresh", WAIT, |s| s.value(DIM) == Some(&Value::Bool(true)));
    store.drain();
    assert_eq!(store.value(CONTROLS), Some(&Value::String(format!("{NONCE} {PROFILE}"))));
}

#[test]
fn queued_success_does_not_authorize_an_expired_drag_after_resume() {
    if !same_user() {
        return;
    }
    let (mut store, mut peer) = full(outputs());
    let offer = store.panel_offer(PanelRole::Hp).unwrap();
    let first = PanelGesture::begin();
    let until = first.until_ns();
    let pending = store.request_panel(&offer, PanelValue::Db(-24.0), first).unwrap();
    assert!(command(&mut peer).ends_with("&func_id=2 -24.0"));
    let last = PanelGesture::begin();
    let ack = json!({"path":format!("{HP}/value"),"parameters":{
        "if_panel":NONCE,"expected":"-20.5","until_ns":until.to_string(),"func_id":2,"next_panel":NEXT},
        "data":-24.0});
    let updates = json!({"path":"multi","data":[
        {"path":format!("{HP}/value"),"data":-24.0},
        {"path":format!("{CONTROLS}/value"),"data":format!("{NEXT} {PROFILE}")},
        {"path":"/MeterPulse/value","data":4}
    ]});
    write!(peer.get_mut(), "{ack}\0{updates}\0").unwrap();
    wait_until("reply queued", WAIT, || store.meters().pulse() == 4);
    // Keep both the reply and fresh grant queued until after the gesture
    // expires. A newer pulse must not give the released drag a new deadline.
    wait_until("gesture deadline", WAIT, || last.expired());
    tick(&mut peer, 5);
    drain_until(&mut store, "new pulse", WAIT, |s| s.panel_pulse() == Some(6));
    let after = store.panel_offer(PanelRole::Hp).unwrap();
    assert!(after.continues(&offer, PanelValue::Db(-24.0), NEXT));
    receipt(pending, PanelReceipt::Unknown);
    assert!(store.request_panel(&after, PanelValue::Db(-17.0), last).is_err());
    let _fresh = store.request_panel(&after, PanelValue::Db(-28.0), PanelGesture::begin()).unwrap();
    assert!(command(&mut peer).ends_with("&func_id=3 -28.0"));
}

const MIXER: &str = "mixer level mute hp dim mono";
const GAIN1: &str = "/devices/0/inputs/0/preamps/0/Gain";
const GAIN4: &str = "/devices/0/inputs/3/preamps/0/Gain";

fn mixer(gains: &str) -> Json {
    let mut root = outputs();
    let device = &mut root["children"]["devices"]["children"]["0"];
    device["properties"]["PanelControls"]["value"] = json!(format!("{NONCE} {MIXER}{gains}"));
    // Sparse physical input indices. A gain control is never selected by
    // order of discovery, strip name or hardware encoder focus.
    for (index, source, tag, db) in [("0", "Line", "gain1", 0), ("3", "Mic", "gain4", 38)] {
        device["children"]["inputs"]["children"][index] = json!({
            "properties":{"IOType":{"type":"string","readonly":true,"panel_readback":true,"value":source}},
            "children":{"preamps":{"children":{"0":{"properties":{
                "Gain":{"type":"float","readonly":true,"panel_readback":true,"panel_action":tag,"value":db},
                "GainTapered":{"type":"float","readonly":true,"panel_readback":true,"value":0.0}
            }}}}}
        });
    }
    root
}

fn gains(tree: Json, outputs: bool) -> (Store, Peer) {
    let (mut store, mut peer) = connect(Store::new(), tree, false, outputs, true);
    tick(&mut peer, 2);
    drain_until(&mut store, "private pulse", WAIT, |s| s.panel_pulse() == Some(3));
    (store, peer)
}

#[test]
fn gain_permissions_and_channels_come_from_the_active_profile() {
    if !same_user() {
        return;
    }
    let tree = mixer(" gain1 gain4");
    let (outputs_only, _peer) = full(tree.clone());
    assert!(outputs_only.panel_offer(PanelRole::Mute).is_some());
    assert!(outputs_only.panel_offer(PanelRole::Gain(0)).is_none());
    let (gain_only, _peer) = gains(tree, false);
    assert!(gain_only.panel_offer(PanelRole::Mute).is_none());
    assert!(gain_only.panel_offer(PanelRole::Gain(3)).is_some());
    for (allowed, first, fourth) in [("", false, false), (" gain1", true, false), (" gain4", false, true)] {
        let (store, _peer) = gains(mixer(allowed), true);
        assert!(store.panel_offer(PanelRole::Dim).is_some());
        assert_eq!(store.panel_offer(PanelRole::Gain(0)).is_some(), first);
        assert_eq!(store.panel_offer(PanelRole::Gain(3)).is_some(), fourth);
        assert!(store.panel_offer(PanelRole::Gain(1)).is_none());
    }

    for suffix in [" gain01", " gain2", " gain4 gain1", " gain4 gain4", " gain1 ", " gain1 gain40", "gain1"] {
        let (store, _peer) = gains(mixer(suffix), true);
        assert!(store.panel_offer(PanelRole::Mute).is_none(), "{suffix:?}");
    }
    for (input, field, bad) in [
        ("0", "panel_action", json!("gain4")),
        ("3", "panel_readback", json!(false)),
        ("3", "type", json!("bool")),
        ("3", "value", json!(0.0)),
        ("3", "value", json!(37.5)),
    ] {
        let mut tree = mixer(" gain1 gain4");
        let p = format!(
            "/children/devices/children/0/children/inputs/children/{input}/children/preamps/children/0/properties/Gain"
        );
        tree.pointer_mut(&p).unwrap()[field] = bad;
        assert!(gains(tree, true).0.panel_offer(PanelRole::Gain(0)).is_none());
    }
}

#[test]
fn mixer_requires_each_physical_input_exactly_once_even_when_unavailable() {
    if !same_user() {
        return;
    }
    for mutation in ["alias", "missing", "unmarked", "absent", "marked-override", "unknown-override"] {
        let mut tree = mixer(" gain1");
        let rows = &mut tree["children"]["devices"]["children"]["0"]["children"]["inputs"]["children"];
        match mutation {
            "alias" => rows["00"] = rows["0"].clone(),
            "missing" => rows["3"]["children"] = json!({}),
            "unmarked" => {
                let gain = &mut rows["3"]["children"]["preamps"]["children"]["0"]["properties"]["Gain"];
                gain.as_object_mut().unwrap().remove("panel_action");
                gain.as_object_mut().unwrap().remove("panel_readback");
            }
            "absent" => {
                rows["3"]["children"]["preamps"]["children"]["0"]["properties"]["Gain"] = Json::Null;
            }
            _ => {
                let active = if mutation == "marked-override" { json!(true) } else { Json::Null };
                rows["0"]["children"]["preamps"]["children"]["0"]["properties"]["HiZ"] = json!({
                    "type":"bool","readonly":true,"panel_readback":true,"value":active
                });
            }
        }
        let (store, _peer) = gains(tree, true);
        assert!(store.panel_offer(PanelRole::Gain(0)).is_none(), "{mutation}");
    }
}

#[test]
fn peer_gain_requires_stable_eligibility_and_no_intervening_focus_change() {
    if !same_user() {
        return;
    }
    for (old, new, focus) in [
        (" gain1 gain4", " gain1", ""),
        (" gain1", " gain1 gain4", ""),
        (" gain1", " gain1", "/devices/0/FrontPanelFocus"),
        (" gain1", " gain1", "/devices/0/inputs/0/SelectedOnFront"),
        (" gain1", " gain1", "/devices/0/outputs/9/SelectedOnFront"),
    ] {
        let (mut store, _peer) = gains(mixer(old), true);
        let role = PanelRole::Gain(0);
        let before = store.panel_offer(role).unwrap();
        if !focus.is_empty() {
            store.apply([(focus.into(), true.into()), (focus.into(), false.into())]);
            assert_ne!(before, store.panel_offer(role).unwrap(), "{focus}");
        }
        store.apply([(GAIN1.into(), 10.0.into()), (CONTROLS.into(), format!("{NEXT} {MIXER}{new}").into())]);
        let after = store.panel_offer(role).unwrap();
        assert!(!after.continues(&before, PanelValue::Db(10.0), NEXT), "{old} -> {new} {focus}");
    }
}

#[test]
fn mixer_switches_resolve_only_offered_physical_paths() {
    if !same_user() {
        return;
    }
    let switches = |keys| {
        let mut tree = mixer(keys);
        let rows = &mut tree["children"]["devices"]["children"]["0"]["children"]["inputs"]["children"];
        for (index, field, tag) in [("0", "Phase", "phase1"), ("3", "LowCut", "lowcut4"), ("3", "Phase", "phase4")] {
            rows[index]["children"]["preamps"]["children"]["0"]["properties"][field] =
                json!({"type":"bool","readonly":true,"panel_readback":true,"panel_action":tag,"value":false});
        }
        tree
    };
    let keys = " phase1 gain4 lowcut4";
    let (mut store, _peer) = gains(switches(keys), false);
    let role = PanelRole::LowCut(3);
    let before = store.panel_offer(role).unwrap();
    assert_eq!(before.property(), "/devices/0/inputs/3/preamps/0/LowCut");
    assert_eq!(before.current(), PanelValue::Bool(false));
    for action in [PanelRole::Phase(0), PanelRole::Gain(3), role] {
        assert!(before.included(action));
        assert!(store.panel_offer(action).is_some());
    }
    for withheld in [PanelRole::Gain(0), PanelRole::LowCut(0), PanelRole::Phase(3)] {
        assert!(!before.included(withheld));
        assert!(store.panel_offer(withheld).is_none());
    }
    assert!(store.request_panel(&before, PanelValue::Db(25.0), PanelGesture::begin()).is_err());
    store.apply([(before.property().into(), true.into()), (CONTROLS.into(), format!("{NEXT} {MIXER}{keys}").into())]);
    assert!(store.panel_offer(role).unwrap().continues(&before, PanelValue::Bool(true), NEXT));
    for bad in [" lowcut1", " phase4 lowcut4", " phase4 phase4", " lowcut04", " phase2", " phase1 gain1"] {
        assert!(gains(switches(bad), true).0.panel_offer(PanelRole::Mute).is_none(), "{bad}");
    }
    for (field, invalid) in [
        ("type", json!("float")),
        ("readonly", json!(false)),
        ("value", json!(1)),
        ("panel_readback", json!(false)),
        ("panel_action", json!("lowcut1")),
    ] {
        let mut tree = switches(keys);
        let input = &mut tree["children"]["devices"]["children"]["0"]["children"]["inputs"]["children"]["3"];
        input["children"]["preamps"]["children"]["0"]["properties"]["LowCut"][field] = invalid;
        assert!(gains(tree, true).0.panel_offer(role).is_none(), "{field}");
    }
}

#[test]
fn mixer_checks_withheld_readbacks_independently_of_the_switch_offer() {
    if !same_user() {
        return;
    }
    for (field, value, ok) in [
        ("value", Json::Null, true),
        ("value", json!(false), true),
        ("value", json!(true), true),
        ("value", json!(0), false),
        ("readonly", json!(false), false),
        ("type", json!("int"), false),
    ] {
        let mut tree = mixer(" gain1");
        let other = &mut tree["children"]["devices"]["children"]["0"]["children"]["inputs"]["children"]["3"];
        let sense = &mut other["children"]["preamps"]["children"]["0"]["properties"]["HiZ"];
        *sense = json!({"value":false,"type":"bool","readonly":true,"panel_readback":true});
        sense[field] = value;
        assert_eq!(gains(tree, true).0.panel_offer(PanelRole::Gain(0)).is_some(), ok, "{field}");
    }
    for index in ["0", "1", "00"] {
        let mut tree = mixer(" gain1");
        let row = &mut tree["children"]["devices"]["children"]["0"]["children"]["inputs"]["children"]["6"];
        row["children"]["preamps"]["children"][index]["properties"]["LowCut"] =
            json!({"value":false,"type":"bool","readonly":true,"panel_readback":true});
        assert!(gains(tree, true).0.panel_offer(PanelRole::Gain(0)).is_none(), "{index}");
    }
}

#[test]
fn malformed_sensor_or_flattened_alias_keeps_the_panel_passive() {
    if !same_user() {
        return;
    }
    for alias in [false, true] {
        let mut tree = mixer(" gain1");
        let input = &mut tree["children"]["devices"]["children"]["0"]["children"]["inputs"]["children"]["0"];
        let props = &mut input["children"]["preamps"]["children"]["0"]["properties"];
        if alias {
            let gain = props["Gain"].clone();
            input["properties"]["preamps/0/Gain"] = gain;
        } else {
            props["HiZ"] = json!({"value":true,"type":"bool","readonly":true,"panel_readback":1});
        }
        let (store, _peer) = gains(tree, true);
        assert!(store.panel_offer(PanelRole::Gain(0)).is_none());
    }
}

#[test]
fn gain_uses_exact_integral_db_and_never_targets_the_observed_zero() {
    if !same_user() {
        return;
    }
    for (index, path, baseline, target) in [(0, GAIN1, 0.0, 10.0), (3, GAIN4, 38.0, 65.0)] {
        let (mut store, mut peer) = gains(mixer(" gain1 gain4"), true);
        let role = PanelRole::Gain(index);
        let before = store.panel_offer(role).unwrap();
        assert_eq!(before.property(), path);
        assert_eq!(before.current(), PanelValue::Db(baseline));
        for db in [-96.0, -0.0, 0.0, 9.0, 11.5, 66.0, f64::NAN] {
            assert!(store.request_panel(&before, PanelValue::Db(db), PanelGesture::begin()).is_err());
        }
        let gesture = PanelGesture::begin();
        let until = gesture.until_ns();
        let pending = store.request_panel(&before, PanelValue::Db(target), gesture).unwrap();
        assert_eq!(
            command(&mut peer),
            format!("set {path}/value?if_panel={NONCE}&expected={baseline:.1}&until_ns={until}&func_id=2 {target:.1}")
        );
        let ack = json!({"path":format!("{path}/value"),"parameters":{
            "if_panel":NONCE,"expected":format!("{baseline:.1}"),"until_ns":until.to_string(),
            "func_id":2,"next_panel":NEXT},"data":target});
        write!(peer.get_mut(), "{ack}\0").unwrap();
        receipt(pending, PanelReceipt::Applied(NEXT.into()));
        assert_eq!(store.value(path), Some(&Value::Number(baseline)));
        store.apply([
            (path.into(), target.into()),
            (format!("{path}Tapered"), 0.7.into()),
            (CONTROLS.into(), format!("{NEXT} {MIXER} gain1 gain4").into()),
        ]);
        let next = store.panel_offer(role).unwrap();
        assert!(next.continues(&before, PanelValue::Db(target), NEXT));
    }
}

#[test]
fn source_switch_away_and_back_retires_a_gain_turn() {
    if !same_user() {
        return;
    }
    let (mut store, _peer) = gains(mixer(" gain1 gain4"), true);
    let role = PanelRole::Gain(3);
    let before = store.panel_offer(role).unwrap();
    let source = "/devices/0/inputs/3/IOType";
    store.apply([
        (source.into(), "Line".into()),
        (source.into(), "Mic".into()),
        (GAIN4.into(), 39.0.into()),
        (CONTROLS.into(), format!("{NEXT} {MIXER} gain1 gain4").into()),
    ]);
    let next = store.panel_offer(role).unwrap();
    assert!(!next.continues(&before, PanelValue::Db(39.0), NEXT));
    assert!(store.request_panel(&before, PanelValue::Db(25.0), PanelGesture::begin()).is_err());
}

fn relays(keys: &str) -> Json {
    let mut tree = mixer(keys);
    let rows = &mut tree["children"]["devices"]["children"]["0"]["children"]["inputs"]["children"];
    for (index, n) in [("0", 1), ("3", 4)] {
        rows[index]["properties"]["IOType"]["panel_action"] = json!(format!("source{n}"));
        let props = &mut rows[index]["children"]["preamps"]["children"]["0"]["properties"];
        props["Gain"]["value"] = json!(if n == 4 { 47 } else { 22 });
        props["Pad"] = json!({"type":"bool","readonly":true,"panel_readback":true,
                              "panel_action":format!("pad{n}"),"value":true});
    }
    tree
}

const RELAYS: &str = " gain1 source1 gain4 source4 pad4";

#[test]
fn source_and_pad_use_different_wire_types_and_require_target_readback() {
    if !same_user() {
        return;
    }
    use PanelRole::{Pad, Source};
    use PanelValue::{Bool, Line, Mic};
    for (role, baseline, target, after, wrong, echoed) in [
        (Source(3), Mic, Line, " gain1 source1 gain4 source4", Bool(true), json!("Line")),
        (Source(0), Line, Mic, " gain1 source1 pad1 gain4 source4 pad4", Bool(false), json!("Mic")),
        (Pad(3), Bool(true), Bool(false), RELAYS, Line, json!(false)),
    ] {
        let (mut store, mut peer) = gains(relays(RELAYS), true);
        assert!(store.panel_offer(Pad(0)).is_none());
        let before = store.panel_offer(role).unwrap();
        let path = before.property();
        let expected = match role {
            Source(3) => "Mic",
            Source(0) => "Line",
            Pad(3) => "true",
            _ => unreachable!(),
        };
        assert_eq!(before.current(), baseline);
        for invalid in [baseline, wrong, PanelValue::Db(10.0)] {
            assert!(store.request_panel(&before, invalid, PanelGesture::begin()).is_err());
        }
        let gesture = PanelGesture::begin();
        let until = gesture.until_ns();
        let request = store.request_panel(&before, target, gesture).unwrap();
        assert_eq!(command(&mut peer),
            format!("set {path}/value?if_panel={NONCE}&expected={expected}&until_ns={until}&func_id=2 {echoed}"));
        let ack = json!({"path":format!("{path}/value"),"parameters":{
            "if_panel":NONCE,"expected":expected,"until_ns":until.to_string(),
            "func_id":2,"next_panel":NEXT},"data":echoed});
        write!(peer.get_mut(), "{ack}\0").unwrap();
        receipt(request, PanelReceipt::Applied(NEXT.into()));
        assert_eq!(store.panel_offer(role), None);
        store.apply([
            (path.into(), Value::from_json(&echoed)),
            (CONTROLS.into(), format!("{NEXT} {MIXER}{after}").into()),
        ]);
        let next = store.panel_offer(role).unwrap();
        assert!(next.continues(&before, target, NEXT), "{role:?}");
        assert_eq!(next.same_session(&before), role == Pad(3));
    }
}

#[test]
fn relay_edits_require_consistent_role_metadata_and_cannot_retarget_another_channel() {
    if !same_user() {
        return;
    }
    let role = PanelRole::Source(0);
    for keys in [" gain1 source1 pad1 gain4", " source1 source1", " source2", " pad4 source4"] {
        let (store, _peer) = gains(relays(keys), true);
        assert!(store.panel_offer(role).is_none());
    }
    for (prop, bad) in [("panel_action", "source4"), ("type", "bool"), ("value", "MIC")] {
        let mut tree = relays(RELAYS);
        let io = &mut tree["children"]["devices"]["children"]["0"]["children"]["inputs"]["children"]["0"];
        io["properties"]["IOType"][prop] = json!(bad);
        let (store, _peer) = gains(tree, true);
        assert!(store.panel_offer(role).is_none(), "{prop}");
    }
    for (keys, motion) in [
        (" gain1 source1 pad1 gain4 source4", false),
        (" gain1 source1 pad1 gain4 source4 pad4", true),
    ] {
        let (mut store, _peer) = gains(relays(RELAYS), true);
        let before = store.panel_offer(role).unwrap();
        if motion {
            store.apply([(GAIN4.into(), 46.0.into()), (GAIN4.into(), 47.0.into())]);
        }
        store.apply([
            (before.property().into(), "Mic".into()),
            (CONTROLS.into(), format!("{NEXT} {MIXER}{keys}").into()),
        ]);
        let after = store.panel_offer(role).unwrap();
        assert!(!after.continues(&before, PanelValue::Mic, NEXT));
    }
}

#[test]
fn newly_ineligible_relays_do_not_interrupt_a_gain_gesture() {
    if !same_user() {
        return;
    }
    for (after_keys, valid) in [(" gain1 gain4", true), (" gain4", false), (" gain1 gain4 source4 pad4", true)] {
        let (mut store, _peer) = gains(relays(RELAYS), true);
        let role = PanelRole::Gain(3);
        let before = store.panel_offer(role).expect("eligible gain at 47 dB");
        store.apply([
            (GAIN4.into(), 48.0.into()),
            (CONTROLS.into(), format!("{NEXT} {MIXER}{after_keys}").into()),
        ]);
        let after = store.panel_offer(role).unwrap();
        assert_eq!(after.continues(&before, PanelValue::Db(48.0), NEXT), valid, "{after_keys}");
    }
}

const STEREO1: &str = "/devices/0/inputs/0/Stereo";
const STEREO2: &str = "/devices/0/inputs/1/Stereo";

fn paired(keys: &str, linked: bool) -> Json {
    let mut tree = mixer(keys);
    let inputs = &mut tree["children"]["devices"]["children"]["0"]["children"]["inputs"]["children"];
    inputs["1"] = inputs["0"].clone();
    for index in 0..2 {
        let row = &mut inputs[&index.to_string()];
        row["properties"]["Stereo"] = json!({
            "type":"bool", "readonly":true, "panel_readback":true, "value":linked
        });
        let gain = &mut row["children"]["preamps"]["children"]["0"]["properties"]["Gain"];
        gain["value"] = json!(38);
        gain["panel_action"] = json!(format!("gain{}", index + 1));
    }
    inputs["0"]["properties"]["Stereo"]["panel_action"] = json!("link1");
    tree
}

#[test]
fn link_addresses_only_the_physical_leader_and_requires_two_matching_reports() {
    if !same_user() {
        return;
    }
    use PanelRole::{Gain, Link};
    for linked in [false, true] {
        let keys = |state| if state { " link1 gain4" } else { " gain1 link1 gain2 gain4" };
        let (mut store, mut peer) = gains(paired(keys(linked), linked), true);
        let before = store.panel_offer(Link(0)).unwrap();
        assert_eq!(before.property(), STEREO1);
        assert!(store.panel_offer(Link(1)).is_none());
        for i in [0, 1] {
            assert_eq!(store.panel_offer(Gain(i)).is_some(), !linked);
        }
        let target = PanelValue::Bool(!linked);
        let gesture = PanelGesture::begin();
        let until = gesture.until_ns();
        let request = store.request_panel(&before, target, gesture).unwrap();
        assert_eq!(command(&mut peer), format!(
            "set {STEREO1}/value?if_panel={NONCE}&expected={linked}&until_ns={until}&func_id=2 {}", !linked));
        let ack = json!({"path":format!("{STEREO1}/value"),"parameters":{
            "if_panel":NONCE,"expected":linked.to_string(),"until_ns":until.to_string(),
            "func_id":2,"next_panel":NEXT},"data":!linked});
        let [first, second] = if linked { [STEREO1, STEREO2] } else { [STEREO2, STEREO1] };
        store.apply([(first.into(), (!linked).into())]);
        assert!(!request.interrupted(&store));
        assert!(store.panel_offer(Link(0)).is_none());
        assert!(store.panel_offer(Gain(1)).is_none());
        store.apply([
            (second.into(), (!linked).into()),
            (CONTROLS.into(), format!("{NEXT} {MIXER}{}", keys(!linked)).into()),
        ]);
        assert!(!request.interrupted(&store));
        write!(peer.get_mut(), "{ack}\0").unwrap();
        receipt(request, PanelReceipt::Applied(NEXT.into()));
        let after = store.panel_offer(Link(0)).unwrap();
        assert!(after.continues(&before, target, NEXT));
        assert!(store.panel_offer(Gain(3)).is_some());
        assert!(store.request_panel(&before, target, PanelGesture::begin()).is_err());
    }
}

#[test]
fn unexpected_motion_during_link_wins_even_when_both_members_later_reach_the_target() {
    if !same_user() {
        return;
    }
    let (mut store, mut peer) = gains(paired(" gain1 link1 gain2 gain4", false), true);
    let role = PanelRole::Link(0);
    let before = store.panel_offer(role).unwrap();
    let target = PanelValue::Bool(true);
    let request = store.request_panel(&before, target, PanelGesture::begin()).unwrap();
    assert!(command(&mut peer).starts_with(&format!("set {STEREO1}/")));
    store.apply([(STEREO2.into(), true.into()), (STEREO2.into(), false.into())]);
    assert!(request.interrupted(&store));
    store.apply([
        (STEREO1.into(), true.into()), (STEREO2.into(), true.into()),
        (CONTROLS.into(), format!("{NEXT} {MIXER} link1 gain4").into()),
    ]);
    assert!(request.interrupted(&store));
    assert!(!store.panel_offer(role).unwrap().continues(&before, target, NEXT));
}

#[test]
fn pair_offers_refuse_sparse_unmeasured_or_malformed_peers_and_individual_grants_while_linked() {
    if !same_user() {
        return;
    }
    use PanelRole::{Gain, Link, Level};
    let mut cases = vec![paired(" gain1 link1", true), paired(" link1 gain2", true), paired(" link2", false)];
    for (field, bad) in [
        ("type", json!("string")), ("value", json!(true)), ("readonly", json!(false)),
        ("panel_readback", json!(false)), ("panel_action", json!("link2")),
    ] {
        let mut tree = paired(" link1", false);
        tree.pointer_mut("/children/devices/children/0/children/inputs/children/1/properties/Stereo")
            .unwrap()[field] = bad;
        cases.push(tree);
    }
    let mut sparse = paired(" link1", false);
    sparse.pointer_mut("/children/devices/children/0/children/inputs/children")
        .unwrap().as_object_mut().unwrap().remove("1");
    cases.push(sparse);
    for tree in cases {
        let (store, _peer) = gains(tree, true);
        for role in [Link(0), Link(1), Gain(1), Level] {
            assert!(store.panel_offer(role).is_none(), "{role:?}");
        }
    }
}

#[test]
fn pair_eligibility_can_change_during_a_gain_turn_only_on_its_own_pair() {
    if !same_user() {
        return;
    }
    use PanelRole::Gain;
    for (lane, turn) in [(0, GAIN1), (3, GAIN4)] {
        let (mut store, _peer) = gains(paired(" gain1 link1 gain2 gain4", false), true);
        let before = store.panel_offer(Gain(lane)).unwrap();
        store.apply([
            (turn.into(), 39.0.into()),
            (CONTROLS.into(), format!("{NEXT} {MIXER} gain1 gain2 gain4").into()),
        ]);
        let next = store.panel_offer(Gain(lane)).unwrap();
        assert_eq!(next.continues(&before, PanelValue::Db(39.0), NEXT), lane == 0);
    }
}

const SENDS: &str = " gain1 lowcut1 phase1 link1 monitor1 imute1 gain2 gain4 source4";
const ACTIVE_SENDS: &str = " gain1 lowcut1 phase1 monitor1 imute1 gain2 gain4";
const DIRECT: &str = "/devices/0/inputs/0/DirectMonitor";
const OTHER_DIRECT: &str = "/devices/0/inputs/1/DirectMonitor";

fn sends(keys: &str, monitoring: bool, muted: bool) -> Json {
    let mut tree = paired(keys, false);
    let inputs = tree.pointer_mut("/children/devices/children/0/children/inputs/children").unwrap();
    inputs["3"]["properties"]["IOType"]["panel_action"] = json!("source4");
    inputs["1"]["properties"]["DirectMonitor"] =
        json!({"type":"string","readonly":true,"panel_readback":true,"value":"off"});
    add_send(&mut inputs["0"], 1, monitoring, muted);
    tree
}

fn add_send(input: &mut Json, n: usize, monitoring: bool, muted: bool) {
    for (field, action) in [("LowCut", "lowcut"), ("Phase", "phase")] {
        input["children"]["preamps"]["children"]["0"]["properties"][field] =
            json!({"type":"bool","readonly":true,"panel_readback":true,"panel_action":format!("{action}{n}"),"value":false});
    }
    for (field, action, value) in [("InputMonitoring", "monitor", monitoring), ("MonitorMute", "imute", muted)] {
        input["properties"][field] =
            json!({"type":"bool","readonly":true,"panel_session":true,"panel_action":format!("{action}{n}"),"value":value});
    }
    let effective = if monitoring && !muted { "on" } else { "off" };
    input["properties"]["DirectMonitor"] =
        json!({"type":"string","readonly":true,"panel_readback":true,"value":effective});
}

#[test]
fn send_edits_write_one_intent_and_require_confirmed_effective_readback() {
    if !same_user() {
        return;
    }
    use PanelRole::{InputMonitoring, InputMute};
    for (role, field, monitoring, muted, effective) in [
        (InputMonitoring(0), "InputMonitoring", false, false, "on"),
        (InputMonitoring(0), "InputMonitoring", false, true, "off"),
        (InputMute(0), "MonitorMute", true, false, "off"),
        (InputMute(0), "MonitorMute", false, false, "off"),
    ] {
        let keys = if monitoring && !muted { ACTIVE_SENDS } else { SENDS };
        let (mut store, mut peer) = gains(sends(keys, monitoring, muted), false);
        let before = store.panel_offer(role).unwrap();
        let target = PanelValue::Bool(true);
        let gesture = PanelGesture::begin();
        let until = gesture.until_ns();
        let request = store.request_panel(&before, target, gesture).unwrap();
        let path = format!("/devices/0/inputs/0/{field}/value");
        assert_eq!(command(&mut peer), format!(
            "set {path}?if_panel={NONCE}&expected=false&until_ns={until}&func_id=2 true"));
        let next = if effective == "on" { ACTIVE_SENDS } else { SENDS };
        store.apply([
            (CONTROLS.into(), "".into()),
            (DIRECT.into(), "unknown".into()),
            (before.property().into(), true.into()),
            (CONTROLS.into(), format!("{NEXT} {MIXER}{next}").into()),
        ]);
        assert!(!request.interrupted(&store));
        assert!(store.panel_offer(role).is_none());
        store.apply([(DIRECT.into(), effective.into())]);
        assert!(store.panel_offer(role).unwrap().continues(&before, target, NEXT));
        let ack = json!({"path":path,"parameters":{
            "if_panel":NONCE,"expected":"false","until_ns":until.to_string(),
            "func_id":2,"next_panel":NEXT},"data":true});
        write!(peer.get_mut(), "{ack}\0").unwrap();
        receipt(request, PanelReceipt::Applied(NEXT.into()));
    }
}

#[test]
fn invalid_send_pairs_lock_the_whole_profile() {
    if !same_user() {
        return;
    }
    for omit in [" monitor1", " imute1", " lowcut1", " phase1", " gain1"] {
        let tree = sends(&SENDS.replace(omit, ""), false, false);
        assert!(gains(tree, true).0.panel_offer(PanelRole::Mute).is_none(), "{omit}");
    }
    for forbidden in [" link1", " source4"] {
        let tree = sends(&SENDS.replace(forbidden, ""), true, false);
        assert!(gains(tree, true).0.panel_offer(PanelRole::Mute).is_none());
    }
    for (field, attr, value) in [
        ("InputMonitoring", "panel_readback", json!(true)),
        ("MonitorMute", "panel_session", json!(1)),
        ("MonitorMute", "value", json!(0)),
        ("MonitorMute", "panel_action", json!("imute2")),
        ("DirectMonitor", "value", json!("on")),
        ("DirectMonitor", "panel_readback", json!(false)),
        ("DirectMonitor", "readonly", json!(false)),
        ("Stereo", "panel_readback", json!(false)),
    ] {
        let mut tree = sends(ACTIVE_SENDS, false, false);
        tree.pointer_mut("/children/devices/children/0/children/inputs/children/0/properties")
            .unwrap()[field][attr] = value;
        assert!(gains(tree, true).0.panel_offer(PanelRole::Mute).is_none(), "{field} {attr}");
    }
}

#[test]
fn send_pushes_fence_stale_offers_and_distinguish_intent_from_effective_changes() {
    if !same_user() {
        return;
    }
    let (mut store, mut peer) = gains(sends(SENDS, false, false), true);
    let role = PanelRole::InputMonitoring(0);
    let stale = store.panel_offer(role).unwrap();
    let changes = json!({"path":"multi","data":[
        {"path":format!("{OTHER_DIRECT}/value"),"data":"unknown"},
        {"path":format!("{OTHER_DIRECT}/value"),"data":"off"},
        {"path":format!("{OTHER_DIRECT}/value"),"data":"off"},
        {"path":format!("{}/value", stale.property()),"data":false},
        {"path":"/devices/0/inputs/0/MonitorMute/value","data":false}
    ]});
    write!(peer.get_mut(), "{changes}\0").unwrap();
    tick(&mut peer, 4);
    drain_until(&mut store, "send observations", WAIT, |s| s.panel_pulse() == Some(5));
    let before = store.panel_offer(role).unwrap();
    assert_eq!(before.movement(), stale.movement());
    let target = PanelValue::Bool(true);
    assert!(store.request_panel(&stale, target, PanelGesture::begin()).is_err());
    store.apply([
        (before.property().into(), true.into()),
        ("/devices/0/inputs/0/MonitorMute".into(), true.into()),
        (CONTROLS.into(), format!("{NEXT} {MIXER}{SENDS}").into()),
    ]);
    assert!(!store.panel_offer(role).unwrap().continues(&before, target, NEXT));
}

fn assert_route_guards_session(tree: Json, route: &str) {
    let role = PanelRole::InputMonitoring(0);
    let (mut store, _peer) = gains(tree, true);
    let before = store.panel_offer(role).unwrap();
    for state in ["unknown", "on"] {
        store.apply([(route.into(), state.into())]);
        assert!(store.panel_offer(role).is_none());
    }
    store.apply([
        (before.property().into(), true.into()),
        (DIRECT.into(), "on".into()),
        (CONTROLS.into(), format!("{NEXT} {MIXER}{ACTIVE_SENDS}").into()),
    ]);
    let after = store.panel_offer(role).unwrap();
    assert!(!after.continues(&before, PanelValue::Bool(true), NEXT));
}

#[test]
fn direct_routes_without_a_preamp_still_guard_session_edits() {
    if !same_user() {
        return;
    }
    let mut tree = sends(SENDS, false, false);
    let inputs = tree.pointer_mut("/children/devices/children/0/children/inputs/children").unwrap();
    inputs["7"] = json!({"properties":{"DirectMonitor":{
        "type":"string","readonly":true,"panel_readback":true,"value":"off"
    }}});
    assert_route_guards_session(tree, "/devices/0/inputs/7/DirectMonitor");
}

#[test]
fn mixed_profiles_require_stable_measured_routes_even_without_session_actions() {
    if !same_user() {
        return;
    }
    assert_route_guards_session(sends(SENDS, false, false), OTHER_DIRECT);

    let mut legacy = paired(" gain1 link1 gain2 gain4", false);
    legacy.pointer_mut("/children/devices/children/0/children/inputs/children/1/properties").unwrap()["DirectMonitor"] =
        json!({"type":"string","readonly":true,"panel_readback":true,"value":"unknown"});
    let (legacy, _peer) = gains(legacy, true);
    assert!(legacy.panel_offer(PanelRole::Link(0)).is_some());
    assert!(legacy.panel_offer(PanelRole::InputMonitoring(0)).is_none());
    assert!(legacy.panel_offer(PanelRole::InputMute(0)).is_none());
}

#[test]
fn silent_send_edits_do_not_authorize_relay_changes() {
    if !same_user() {
        return;
    }
    for (role, muted, removed) in [
        (PanelRole::InputMute(0), false, " link1"),
        (PanelRole::InputMonitoring(0), true, " source4"),
    ] {
        let (mut store, _peer) = gains(sends(SENDS, false, muted), true);
        let before = store.panel_offer(role).unwrap();
        let keys = SENDS.replace(removed, "");
        store.apply([
            (before.property().into(), true.into()),
            (CONTROLS.into(), format!("{NEXT} {MIXER}{keys}").into()),
        ]);
        assert!(!store.panel_offer(role).unwrap().continues(&before, PanelValue::Bool(true), NEXT));
    }
}

#[test]
fn link_withdraws_and_restores_both_send_pairs_without_resetting_intent() {
    if !same_user() {
        return;
    }
    let separate = SENDS.replace("gain2", "gain2 lowcut2 phase2 monitor2 imute2");
    let mut tree = sends(&separate, false, false);
    let right = tree.pointer_mut("/children/devices/children/0/children/inputs/children/1").unwrap();
    add_send(right, 2, true, true);
    let (mut store, _peer) = gains(tree, true);
    let role = PanelRole::Link(0);
    let before = store.panel_offer(role).unwrap();
    store.apply([
        (STEREO1.into(), true.into()),
        (STEREO2.into(), true.into()),
        (CONTROLS.into(), format!("{NEXT} {MIXER} link1 gain4 source4").into()),
    ]);
    let linked = store.panel_offer(role).unwrap();
    assert!(linked.continues(&before, PanelValue::Bool(true), NEXT));
    for i in [0, 1] {
        assert!(store.panel_offer(PanelRole::InputMonitoring(i)).is_none());
        assert!(store.panel_offer(PanelRole::InputMute(i)).is_none());
    }
    let last = "66666666666666666666666666666666";
    store.apply([
        (STEREO1.into(), false.into()),
        (STEREO2.into(), false.into()),
        (CONTROLS.into(), format!("{last} {MIXER}{separate}").into()),
    ]);
    assert!(store.panel_offer(role).unwrap().continues(&linked, PanelValue::Bool(false), last));
    for i in [0, 1] {
        for action in [PanelRole::InputMonitoring(i), PanelRole::InputMute(i)] {
            assert_eq!(store.panel_offer(action).unwrap().current(), PanelValue::Bool(i == 1));
        }
    }
}
