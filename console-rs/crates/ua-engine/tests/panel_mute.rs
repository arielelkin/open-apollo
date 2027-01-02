#![cfg(all(feature = "local-socket", target_os = "linux"))]

mod common;
use common::{drain_until, wait_until};
use serde_json::json;
use std::io::{BufRead, BufReader, Write};
use std::os::unix::fs::{DirBuilderExt, PermissionsExt};
use std::os::unix::net::{UnixListener, UnixStream};
use std::time::Duration;
use ua_engine::{Command, Endpoint, Json, Options, PanelMuteReceipt, PendingPanelMute, Status, Store, Tree, Value};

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
    ]).node_json("/")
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

fn begin(mut store: Store, tree: Json, enabled: bool) -> (Store, Peer) {
    let dir = std::env::temp_dir().join(format!("ua-{}", ua_engine::random_network_id()));
    std::fs::DirBuilder::new().mode(0o700).create(&dir).unwrap();
    let path = dir.join("engine.sock");
    let listener = UnixListener::bind(&path).unwrap();
    std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600)).unwrap();
    store.connect(Endpoint::new("127.0.0.1", 0), Options {
        local_socket: Some(path.clone()), allow_panel_mute: enabled, allow_writes: true,
        send_identity: false, reconnect: false, ..Options::default()
    });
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
    assert!(store.panel_mute_offer().is_none());
    assert_eq!(command(&mut peer), "subscribe mode=multi");
    let batch = command(&mut peer);
    assert!(batch.starts_with("subscribe ") && batch.contains(CONTROLS) && batch.contains(MUTE));
    (store, peer)
}

fn tick(peer: &mut Peer, first: u64) {
    for n in [first, first + 1] {
        let tick = json!({"path":"/MeterPulse/value","data":n});
        write!(peer.get_mut(), "{tick}\0").unwrap();
    }
}

fn request(store: &mut Store, peer: &mut Peer) -> (PendingPanelMute, Json) {
    let offer = store.panel_mute_offer().unwrap();
    assert_eq!(offer.property(), MUTE);
    let pending = store.request_panel_mute(&offer, ua_engine::PanelGesture::begin()).unwrap();
    assert!(store.request_panel_mute(&offer, ua_engine::PanelGesture::begin()).is_err());
    let frame = command(peer);
    let (until, id) = frame.strip_prefix(&format!("set {MUTE}/value?if_panel={NONCE}&expected=false&until_ns="))
        .unwrap().strip_suffix(" true").unwrap().split_once("&func_id=").unwrap();
    let id = id.parse::<u64>().unwrap();
    assert!(id > 1);
    assert!(until.parse::<i64>().unwrap() > 0);
    (pending, json!({"path":format!("{MUTE}/value"),"parameters":{
        "if_panel":NONCE,"expected":"false","until_ns":until,"func_id":id},"data":true}))
}

fn receipt(pending: PendingPanelMute, expected: PanelMuteReceipt) {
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
    if !same_user() { return; }
    let (mut first, mut a) = attach(tree(), true);
    let (mut other, mut b) = begin(Store::with_meters(first.meters().clone()), tree(), true);
    tick(&mut a, 4);
    drain_until(&mut first, "first progressed", WAIT, |s| s.meters().pulse() == 5);
    assert_eq!(other.meters().pulse(), 5);
    assert!(other.panel_mute_offer().is_none());
    tick(&mut b, 6);
    drain_until(&mut other, "second progressed", WAIT, |s| s.panel_mute_offer().is_some());
}

#[test]
fn pumping_the_same_live_session_cannot_extend_the_click() {
    if !same_user() { return; }
    let (mut store, mut peer) = attach(tree(), true);
    let offer = store.panel_mute_offer().unwrap();
    let click = ua_engine::PanelGesture::begin();
    std::thread::sleep(Duration::from_millis(510));
    tick(&mut peer, 4);
    drain_until(&mut store, "new pulse", WAIT, |s| s.meters().pulse() == 5);
    assert_eq!(store.panel_mute_offer().as_ref(), Some(&offer));
    assert!(store.request_panel_mute(&offer, click).is_err());
    // Reading the first valid frame also proves that the stale one was
    // never queued, even with no change in the mute state.
    let (pending, frame) = request(&mut store, &mut peer);
    write!(peer.get_mut(), "{frame}\0").unwrap();
    receipt(pending, PanelMuteReceipt::Confirmed);
}

#[test]
fn one_session_no_raw_writes_or_optimism_and_late_receipts_are_inert() {
    if !same_user() { return; }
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
    receipt(pending, PanelMuteReceipt::Confirmed);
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
    if !same_user() { return; }
    use PanelMuteReceipt::*;
    for (case, expected) in [("declined", Declined), ("unknown", Unknown), ("wrong path", Unknown),
        ("extra", Unknown), ("id", Unknown), ("nonce", Unknown), ("null", Unknown), ("lost", Unknown),
        ("duplicate", Unknown), ("duplicate id", Unknown)]
    {
        let (mut store, mut peer) = attach(tree(), true);
        let (pending, mut reply) = request(&mut store, &mut peer);
        match case {
            "declined" | "unknown" | "nonce" => {
                reply.as_object_mut().unwrap().remove("data");
                reply["error"] = json!(if case == "unknown" { "openapollo.panel_unknown" } else { "openapollo.panel_declined" });
                if case == "nonce" { reply["parameters"]["if_panel"] = json!("wrong"); }
            }
            "wrong path" => reply["path"] = json!(MUTE),
            "extra" => reply["parameters"]["other"] = json!("extra"),
            "id" => reply["parameters"]["func_id"] = json!("2"),
            "null" => reply["data"] = Json::Null,
            "lost" => { drop(peer); receipt(pending, expected); continue; }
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
    if !same_user() { return; }
    assert!(attach(tree(), false).0.panel_mute_offer().is_none());
    let mut ambiguous = tree();
    ambiguous["children"]["devices"]["children"]["0"]["children"]["outputs"]["children"]["9"] =
        json!({"properties":{"IOType":{"type":"string","readonly":true,"value":"Monitor"}}});
    assert!(attach(ambiguous, true).0.panel_mute_offer().is_none());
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
        assert!(attach(bad, true).0.panel_mute_offer().is_none(), "{path}");
    }
    let (mut store, mut peer) = attach(tree(), true);
    let stale = store.panel_mute_offer().unwrap();
    // Two clients can see precisely the same offer. An interaction that began
    // on one connection must never be resubmitted through the other one.
    let (mut other, _other_peer) = attach(tree(), true);
    assert!(other.panel_mute_offer().is_some());
    assert!(other.request_panel_mute(&stale, ua_engine::PanelGesture::begin()).is_err());
    store.apply([(CONTROLS.into(), format!("{NONCE} mute").into())]);
    assert_eq!(store.panel_mute_offer().as_ref(), Some(&stale));
    let changes = json!({"path":"multi","data":[
        {"path":format!("{MUTE}/value"),"data":true},{"path":format!("{MUTE}/value"),"data":false},
        {"path":"/MeterPulse/value","data":4}
    ]});
    write!(peer.get_mut(), "{changes}\0").unwrap();
    wait_until("queued changes", WAIT, || store.meters().pulse() == 4);
    assert!(store.request_panel_mute(&stale, ua_engine::PanelGesture::begin()).is_err());
    drain_until(&mut store, "resumed", WAIT, |s| s.panel_mute_offer().is_some());
    assert!(store.request_panel_mute(&stale, ua_engine::PanelGesture::begin()).is_err());
    store.apply([(CONTROLS.into(), "".into()), (CONTROLS.into(), format!("{NONCE} mute").into())]);
    assert!(store.panel_mute_offer().is_none());
}
