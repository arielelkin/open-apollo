//! Both Console layouts share EngineSlot. These tests use an in-memory
//! parameter map and the real Rust transport over loopback.
use std::time::{Duration, Instant};

use plugin_ui::{EngineSlot, ParamSource};
use serde_json::json;
use ua_engine::{InsertPaths, MockEngine, MockOptions, Options, Property, Status, Store, Tree};

const ID: &str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
const NEXT: &str = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
const SLOT: &str = "/devices/0/inputs/0/effects/0";

#[track_caller]
fn until(store: &mut Store, ready: impl Fn(&Store) -> bool) {
    let deadline = Instant::now() + Duration::from_secs(5);
    loop {
        store.drain();
        if ready(store) { return; }
        assert!(Instant::now() < deadline, "timed out: {store:?}");
        std::thread::sleep(Duration::from_millis(5));
    }
}

fn open() -> (MockEngine, Store, EngineSlot) {
    let mut tree = Tree::new();
    tree.set_value("/errors", "".into());
    tree.set_value("/Sleep", false.into());
    let slot = InsertPaths::from_slot(SLOT);
    for key in ["/NativePluginHosting", "/devices/0/DeviceOnline", "/devices/0/inputs/0/Active"] {
        tree.set_value(key, true.into());
    }
    tree.set_value("/devices/0/inputs/0/IOType", "MicLine".into());
    tree.set_value("/devices/0/inputs/0/Stereo", true.into());
    tree.set_value(&slot.power(), true.into());
    tree.set_value(&slot.status(), "".into());
    tree.set_value(&slot.effect_instance(), 1.0.into());
    tree.set_value(&slot.effect_name(), "Gain".into());
    tree.set_property(&slot.load_id(), Property::from_json(&json!({"readonly":true,"type":"string","value":ID})));
    for (k, access) in [
        json!({"type":"float","value":0.5}),
        json!({"type":"float","value":0.5,"read_only":true}),
        json!({"type":"float","value":0.5,"enabled":false}),
        json!({"type":"float","value":true}),
    ].into_iter().enumerate() {
        let param = slot.parameter(k);
        tree.set_value(&param.name(), format!("Param{k}").into());
        tree.set_property(&param.normalized(), Property::from_json(&access));
    }
    let server = MockEngine::start(tree, MockOptions::default()).unwrap();
    let mut store = Store::new();
    store.connect(server.endpoint(), Options::default());
    until(&mut store, |s| s.native_plugin_load(&slot) == Some(ID));
    let rev = store.node_revision();
    let editor = EngineSlot::open(&mut store, slot);
    until(&mut store, |s| s.node_revision() > rev);
    (server, store, editor)
}

#[test]
fn drag_obeys_both_gates_coalesces_and_never_opens_undo() {
    let (server, mut store, editor) = open();
    assert!(!editor.can_edit(&store));
    store.set_writes_enabled(true);
    assert!(!editor.can_edit(&store));
    editor.view_mut(&mut store).commit(0, 0.6);
    store.set_engine_writes(true);
    store.set_writes_enabled(false);
    editor.view_mut(&mut store).commit(0, 0.65);
    store.set_writes_enabled(true);
    assert!(editor.can_edit(&store));
    let mut params = editor.view_mut(&mut store);
    for index in 1..=4 {
        assert!(!params.writable(index));
        params.set(index, 0.8);
    }
    params.set(0, f64::NAN);
    params.begin_gesture();
    for step in 1..=83 { params.set(0, step as f64 / 100.0); }
    params.end_gesture();
    assert_eq!(params.normalized(0), Some(0.5), "the requested value is not a readback");
    assert_eq!(params.pending(0), Some(0.83));
    let rev = store.node_revision();
    until(&mut store, |s| s.node_revision() > rev);
    assert_eq!(editor.view(&store).normalized(0), Some(0.83));
    assert_eq!(editor.view(&store).pending(0), None);
    let writes = server.raw_write_commands();
    assert_eq!(writes.len(), 2, "{writes:?}");
    for (cmd, value) in writes.iter().zip(["0.01", "0.83"]) {
        assert!(cmd.starts_with(&format!("set {SLOT}/parameters/0/NormalizedValue/value?if_plugin={ID}&func_id=")));
        assert!(cmd.ends_with(&format!(" {value}")));
    }
}

#[test]
fn confirmed_position_remains_available_to_reverse_before_slot_readback() {
    let (server, mut store, mut editor) = open();
    store.set_engine_writes(true);
    // Drop the value subscription to model a SET acknowledged without a push.
    // One ordered GET waits for the ACK without draining the slot readback.
    editor.close(&mut store);
    assert!(store.edit_plugin(&editor.slot, ID, 0, 0.8));
    store.connection().unwrap().request("/NativePluginHosting/value", false).wait(Duration::from_secs(5)).unwrap();
    store.drain();
    assert_eq!(editor.view(&store).normalized(0), Some(0.5));
    assert_eq!(editor.view(&store).pending(0), Some(0.8));
    assert!(store.edit_plugin(&editor.slot, ID, 0, 0.5));
    until(&mut store, |s| editor.view(s).pending(0).is_none());
    assert_eq!(server.raw_write_commands().len(), 2);
    assert_eq!(editor.view(&store).normalized(0), Some(0.5));
    assert!(store.last_error().is_none(), "{:?}", store.last_error());
}

#[test]
fn unlink_or_withdrawal_of_permission_cancels_the_unsent_drag_tail() {
    for unlink in [true, false] {
        let (server, mut store, editor) = open();
        store.set_engine_writes(true);
        let rev = store.node_revision();
        editor.view_mut(&mut store).set(0, 0.4);
        editor.view_mut(&mut store).set(0, 0.7);
        if unlink {
            let stereo = "/devices/0/inputs/0/Stereo";
            server.push(stereo, false);
            store.apply([(stereo.to_owned(), false.into())]);
        } else {
            store.set_engine_writes(false);
            store.set_engine_writes(true);
        }
        until(&mut store, |s| s.node_revision() > rev && editor.view(s).pending(0).is_none());
        assert_eq!(server.raw_write_commands().len(), 1);
        assert_eq!(editor.view(&store).normalized(0), Some(0.4));
    }
}

#[test]
fn new_position_after_unlink_is_an_edit_on_the_mono_strip() {
    let (server, mut store, editor) = open();
    store.set_engine_writes(true);
    let rev = store.node_revision();
    editor.view_mut(&mut store).set(0, 0.4);
    let stereo = "/devices/0/inputs/0/Stereo";
    server.push(stereo, false);
    store.apply([(stereo.to_owned(), false.into())]);
    editor.view_mut(&mut store).set(0, 0.9);
    until(&mut store, |s| s.node_revision() > rev && editor.view(s).pending(0).is_none());
    assert_eq!(server.raw_write_commands().len(), 2);
    assert_eq!(editor.view(&store).normalized(0), Some(0.9));
}

#[test]
fn opening_a_bypassed_insert_still_pins_its_identity() {
    let (server, mut store, mut first) = open();
    let slot = first.slot.clone();
    first.close(&mut store);
    store.set_engine_writes(true);
    server.push(&slot.power(), false);
    until(&mut store, |s| s.value(&slot.power()).and_then(|v| v.as_bool()) == Some(false));
    let mut bypassed = EngineSlot::open(&mut store, slot.clone());
    assert!(bypassed.matches_load(&store));
    assert!(!bypassed.can_edit(&store));
    server.push(&slot.load_id(), NEXT);
    until(&mut store, |s| s.value(&slot.load_id()).and_then(|v| v.as_str()) == Some(NEXT));
    bypassed.sync(&mut store);
    assert!(!bypassed.matches_load(&store));
    bypassed.set_power(&mut store, true);
    assert_eq!(store.value(&slot.power()).and_then(|v| v.as_bool()), Some(false));
    let rev = store.node_revision();
    store.refresh(SLOT);
    until(&mut store, |s| s.node_revision() > rev);
    assert!(server.raw_write_commands().is_empty());
}

#[test]
fn replacement_needs_a_coherent_slot_refresh_and_a_new_editor() {
    let (server, mut store, mut editor) = open();
    store.set_engine_writes(true);
    let slot = editor.slot.clone();
    assert!(editor.can_edit(&store));
    let rev = store.node_revision();
    // Same title and instance number. A new load ID alone can signal a replacement.
    server.push(&slot.load_id(), NEXT);
    until(&mut store, |s| s.value(&slot.load_id()).unwrap().as_str() == Some(NEXT));
    assert!(!editor.can_edit(&store));
    assert!(store.native_plugin_load(&slot).is_none());
    editor.view_mut(&mut store).set(0, 0.7);
    until(&mut store, |s| s.node_revision() > rev);
    assert_eq!(store.native_plugin_load(&slot), Some(NEXT));
    editor.sync(&mut store);
    editor.view_mut(&mut store).set(0, 0.9);
    editor.set_power(&mut store, false);
    assert_eq!(store.value(&slot.power()).and_then(|v| v.as_bool()), Some(true));
    assert!(!editor.can_edit(&store));
    editor.close(&mut store);
    let mut current = EngineSlot::open(&mut store, slot.clone());
    assert!(current.can_edit(&store));
    store.disconnect();
    current.view_mut(&mut store).set(0, 0.1);
    store.connect(server.endpoint(), Options { allow_writes: true, ..Options::default() });
    until(&mut store, |s| *s.status() == Status::Live);
    current.sync(&mut store);
    assert!(!current.can_edit(&store));
    current.view_mut(&mut store).set(0, 0.4);
    let rev = store.node_revision();
    store.refresh(SLOT);
    until(&mut store, |s| s.node_revision() > rev);
    assert!(server.raw_write_commands().is_empty());
}

#[test]
fn refused_edit_discards_the_queued_position_without_retry() {
    let (server, mut store, editor) = open();
    let path = editor.slot.parameter(0).normalized();
    server.refuse(&path, 0.4);
    store.set_engine_writes(true);
    let rev = store.node_revision();
    editor.view_mut(&mut store).set(0, 0.4);
    editor.view_mut(&mut store).set(0, 0.8);
    until(&mut store, |s| s.node_revision() > rev);
    assert_eq!(store.refusals().count(), 1);
    assert!(store.last_error().unwrap().contains("Unconfirmed plug-in edit"));
    assert_eq!(server.raw_write_commands().len(), 1);
    assert_eq!(editor.view(&store).normalized(0), Some(0.5));
}
