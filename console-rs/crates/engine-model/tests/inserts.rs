//! Insert operations on the wire, against MockEngine: assign, remove, Copy / Paste
//! (`/CopyInsert`, `/PasteInsert`), Unison Copy / Paste Settings (`/PluginBarCopySettings`,
//! `/PluginBarPasteSettings`) and drag and drop (`/MoveInsert`, browser rows). Provenance is in
//! `engine-model/src/inserts.rs` and `rack/src/dnd.rs`.

use std::time::{Duration, Instant};

use engine_model::{EngineMixer, UNISON_SLOT};
use houston::Rect;
use rack::dnd::DragPayload;
use rack::input::{Hit, HitKind};
use rack::menu::{MenuCmd, PopupEntry, PopupItem, PopupMenu, insert_menu, preamp_menu};
use rack::model::{InsertState, MixerModel};
use rack::surfaces::{Effect, ViewState};
use rack::{Action, Control, ControlId};
use ua_engine::{MockEngine, MockOptions, Snapshot, Status};

/// The Apollo x4 fixture plus a two-entry plug-in catalogue: a Unison preamp and a
/// non-Unison compressor.
fn tree() -> ua_engine::Tree {
    let p = format!("{}/../ua-engine/tests/fixtures/apollo-x4-12.0.0.snapshot.json", env!("CARGO_MANIFEST_DIR"));
    let mut t = Snapshot::load(p).unwrap().tree;
    let plugin = |name: &str, unison: bool| {
        serde_json::json!({"properties": {
            "Name": {"type": "string", "value": name},
            "Unison": {"type": "bool", "value": unison},
            "Authorized": {"type": "bool", "value": true},
            "Categories": {"type": "string", "value": "Channel Strip & Preamp"},
        }})
    };
    t.insert_node(&serde_json::json!({"children": {"0": plugin("UAD Neve 1073 Preamp", true), "1": plugin("UAD 1176LN Rev E", false)}}), "/plugins");
    t
}

fn live(server: &MockEngine) -> EngineMixer {
    let mut m = EngineMixer::connect(server.endpoint(), true);
    pump_until(&mut m, "live", |m| *m.store().status() == Status::Live);
    m
}

fn pump_until(m: &mut EngineMixer, what: &str, ok: impl Fn(&EngineMixer) -> bool) {
    let end = Instant::now() + Duration::from_secs(10);
    while !ok(m) {
        assert!(Instant::now() < end, "timed out: {what}");
        m.pump();
        std::thread::sleep(Duration::from_millis(5));
    }
}

fn writes_after(server: &MockEngine, n: usize) -> Vec<String> {
    let end = Instant::now() + Duration::from_secs(10);
    while server.write_commands().len() < n {
        assert!(Instant::now() < end, "timed out waiting for {n} writes: {:?}", server.write_commands());
        std::thread::sleep(Duration::from_millis(5));
    }
    server.write_commands()
}

const SLOT0: &str = "/devices/0/inputs/0/effects/0";
const UNISON0: &str = "/devices/0/inputs/0/preamps/0/effects/0";

fn in0(m: &EngineMixer) -> rack::model::StripInfo {
    m.inputs()[0].clone()
}

fn items(m: &PopupMenu) -> impl Iterator<Item = &PopupItem> {
    m.entries.iter().filter_map(|e| match e {
        PopupEntry::Item(i) => Some(i),
        _ => None,
    })
}

fn id(strip: &str, control: Control) -> ControlId {
    ControlId { strip: strip.into(), control }
}

#[test]
fn assign_is_unbracketed_and_remove_is_bracketed() {
    let server = MockEngine::start(tree(), MockOptions::default()).unwrap();
    let mut m = live(&server);
    let s = in0(&m);
    m.set_text(&id(&s.id, Control::Insert(0)), "UAD 1176LN Rev E");
    m.set_text(&id(&s.id, Control::Insert(UNISON_SLOT)), "UAD Neve 1073 Preamp");
    let w = writes_after(&server, 2);
    assert_eq!(w, [format!("set {SLOT0}/EffectName/value \"UAD 1176LN Rev E\""), format!("set {UNISON0}/EffectName/value \"UAD Neve 1073 Preamp\"")]);
    pump_until(&mut m, "loaded", |m| matches!(m.inserts(&in0(m))[0], InsertState::Loaded { .. }));
    m.apply(&Action::Tap(id(&s.id, Control::InsertRemove(0))));
    let w = writes_after(&server, 5);
    assert_eq!(w[2..], ["set /UndoRecording/value true".to_owned(), format!("set {SLOT0}/EffectName/value \"\""), "set /UndoRecording/value false".to_owned()]);
}

#[test]
fn copy_and_paste_are_engine_commands() {
    let server = MockEngine::start(tree(), MockOptions::default()).unwrap();
    server.push(&format!("{SLOT0}/EffectName"), "UAD 1176LN Rev E");
    let mut m = live(&server);
    pump_until(&mut m, "loaded", |m| matches!(m.inserts(&in0(m))[0], InsertState::Loaded { .. }));
    let s = in0(&m);
    // Before a Copy, Paste is disabled.
    let menu = insert_menu(&m, &s.id, 3);
    assert!(items(&menu).any(|i| i.label == "Paste" && !i.enabled), "{menu:?}");
    let mut v = ViewState::default();
    v.dispatch(Action::Tap(id(&s.id, Control::InsertCopy(0))), &mut m);
    let w = writes_after(&server, 1);
    assert_eq!(w, [format!(r#"post /CopyInsert {{"effectPath":"{SLOT0}"}}"#)]);
    // Paste "<name>" into an insert; the Unison slot refuses a non-Unison plug-in.
    let menu = insert_menu(&m, &s.id, 3);
    assert!(items(&menu).any(|i| i.label == "Paste \"1176LN Rev E\"" && i.enabled), "{menu:?}");
    let menu = insert_menu(&m, &s.id, UNISON_SLOT);
    assert!(items(&menu).any(|i| i.label == "Paste" && !i.enabled), "{menu:?}");
    v.dispatch(Action::Tap(id(&s.id, Control::Menu(MenuCmd::InsertPaste(3)))), &mut m);
    v.dispatch(Action::Tap(id(&s.id, Control::Menu(MenuCmd::InsertPaste(UNISON_SLOT)))), &mut m);
    // The COPY modifier on an empty slot pastes too.
    v.dispatch(Action::Tap(id(&s.id, Control::InsertCopy(5))), &mut m);
    let w = writes_after(&server, 3);
    assert_eq!(
        w[1..],
        [
            r#"post /PasteInsert {"effectPaths":["/devices/0/inputs/0/effects/3"]}"#.to_owned(),
            r#"post /PasteInsert {"effectPaths":["/devices/0/inputs/0/effects/5"]}"#.to_owned(),
        ]
    );
}

#[test]
fn unison_copy_and_paste_settings() {
    let server = MockEngine::start(tree(), MockOptions::default()).unwrap();
    server.push(&format!("{UNISON0}/EffectName"), "UAD Neve 1073 Preamp");
    let mut m = live(&server);
    pump_until(&mut m, "unison", |m| matches!(m.unison(&in0(m)), InsertState::Loaded { .. }));
    let s = in0(&m);
    let menu = preamp_menu(&m, &s.id);
    assert!(items(&menu).any(|i| i.label == "Paste Settings" && !i.enabled), "CanPastePluginBarSettings is false: {menu:?}");
    server.push(&format!("{UNISON0}/CanPastePluginBarSettings"), true);
    pump_until(&mut m, "can paste", |m| m.strip_menu_state(&in0(m)).unison_paste_settings);
    let mut v = ViewState::default();
    v.dispatch(Action::Tap(id(&s.id, Control::Menu(MenuCmd::CopySettings(UNISON_SLOT)))), &mut m);
    v.dispatch(Action::Tap(id(&s.id, Control::Menu(MenuCmd::PasteSettings(UNISON_SLOT)))), &mut m);
    let w = writes_after(&server, 2);
    assert_eq!(w, [format!(r#"post /PluginBarCopySettings {{"effectPath":"{UNISON0}"}}"#), format!(r#"post /PluginBarPasteSettings {{"effectPath":"{UNISON0}"}}"#)]);
}

fn hit(strip: &str, control: Control, r: Rect) -> Hit {
    Hit { rect: r, id: id(strip, control), kind: HitKind::Tap }
}

fn apply(fx: Vec<Effect>, m: &mut EngineMixer) {
    for e in fx {
        match e {
            Effect::Model(a) => m.apply(&a),
            Effect::SetText(id, t) => m.set_text(&id, &t),
        }
    }
}

#[test]
fn dragging_an_insert_moves_or_copies_it() {
    let server = MockEngine::start(tree(), MockOptions::default()).unwrap();
    server.push(&format!("{SLOT0}/EffectName"), "UAD 1176LN Rev E");
    let mut m = live(&server);
    pump_until(&mut m, "loaded", |m| matches!(m.inserts(&in0(m))[0], InsertState::Loaded { .. }));
    let s = in0(&m);
    let in1 = m.inputs()[1].id.clone();
    let hits = [hit(&s.id, Control::Insert(0), Rect::new(0.0, 0.0, 80.0, 48.0)), hit(&s.id, Control::Insert(2), Rect::new(0.0, 100.0, 80.0, 48.0)), hit(&in1, Control::Insert(1), Rect::new(100.0, 50.0, 80.0, 48.0))];
    let mut v = ViewState::default();
    // A press that doesn't move is a tap (no drag).
    assert!(v.drag_press(&hits, 10.0, 10.0, &m));
    assert!(!v.drag_motion(&hits, 12.0, 11.0, false, &m));
    assert_eq!(v.drag_release(&m), None);
    // Press, move past the threshold, hover the target, drop: a move.
    assert!(v.drag_press(&hits, 10.0, 10.0, &m));
    assert!(v.drag_motion(&hits, 20.0, 110.0, false, &m));
    let d = v.drag.as_ref().unwrap();
    assert_eq!(d.payload, DragPayload::Insert { strip: s.id.clone(), slot: 0, name: "UAD 1176LN Rev E".into() });
    assert_eq!(d.target.as_ref().map(|t| t.id.control.clone()), Some(Control::Insert(2)));
    let fx = v.drag_release(&m).expect("a drag");
    apply(fx, &mut m);
    // With the copy modifier onto another strip: a copy.
    assert!(v.drag_press(&hits, 10.0, 10.0, &m));
    v.drag_motion(&hits, 120.0, 60.0, true, &m);
    apply(v.drag_release(&m).unwrap(), &mut m);
    // Dropping on itself does nothing.
    assert!(v.drag_press(&hits, 10.0, 10.0, &m));
    v.drag_motion(&hits, 30.0, 30.0, false, &m);
    assert_eq!(v.drag_release(&m), Some(Vec::new()));
    let w = writes_after(&server, 2);
    assert_eq!(
        w,
        [
            format!(r#"post /MoveInsert {{"copy":false,"dstPath":"/devices/0/inputs/0/effects/2","srcPath":"{SLOT0}"}}"#),
            format!(r#"post /MoveInsert {{"copy":true,"dstPath":"/devices/0/inputs/1/effects/1","srcPath":"{SLOT0}"}}"#),
        ]
    );
}

#[test]
fn dragging_a_browser_row_assigns_and_respects_unison() {
    let server = MockEngine::start(tree(), MockOptions::default()).unwrap();
    let mut m = live(&server);
    pump_until(&mut m, "catalogue", |m| m.plugin_catalog().len() == 2);
    let s = in0(&m);
    let hits = [
        hit("browser", Control::BrowserItem(1), Rect::new(0.0, 0.0, 300.0, 40.0)),
        hit(&s.id, Control::Insert(UNISON_SLOT), Rect::new(400.0, 0.0, 80.0, 48.0)),
        hit(&s.id, Control::Insert(4), Rect::new(400.0, 100.0, 80.0, 48.0)),
    ];
    let mut v = ViewState::default();
    // The 1176 is no Unison plug-in: the Unison slot is no target.
    assert!(v.drag_press(&hits, 20.0, 20.0, &m));
    assert!(v.drag_motion(&hits, 420.0, 20.0, false, &m));
    assert!(v.drag.as_ref().unwrap().target.is_none());
    assert!(v.drag_motion(&hits, 420.0, 120.0, false, &m));
    apply(v.drag_release(&m).unwrap(), &mut m);
    let w = writes_after(&server, 1);
    assert_eq!(w, [r#"set /devices/0/inputs/0/effects/4/EffectName/value "UAD 1176LN Rev E""#]);
}

#[test]
fn native_capabilities_gate_catalog_slot_rate_and_occupied_insert() {
    let mut t = tree();
    t.set_value("/NativePluginHosting", true.into());
    t.set_value("/SampleRate", 48000.into());
    let capability = serde_json::json!({"properties": {
        "NativeLoadSupported": {"type": "bool", "value": true},
        "NativeLoadSlots": {"type": "string", "value": SLOT0},
        "NativeSampleRate": {"type": "int", "value": 48000},
        "NativeLoadHint": {"type": "string", "value": "Native DSP: input 1, insert 1; mono, 48 kHz."}
    }});
    for (key, value) in capability["properties"].as_object().unwrap() {
        t.set_value(&format!("/plugins/1/{key}"), ua_engine::Value::from_json(&value["value"]));
    }
    t.set_value("/plugins/0/NativeLoadSupported", false.into());
    t.set_value("/plugins/0/NativeLoadHint", "No native DSP loader for this plug-in.".into());
    let server = MockEngine::start(t, MockOptions::default()).unwrap();
    let mut m = live(&server);
    let s = in0(&m);
    assert_eq!(m.plugin_catalog()[0].native_supported, Some(false));
    assert!(m.plugin_catalog()[0].enabled, "licence status stays separate");
    m.set_text(&id(&s.id, Control::Insert(0)), "UAD Neve 1073 Preamp");
    assert!(m.plugin_notice().unwrap().contains("No native DSP loader"));
    m.set_text(&id(&s.id, Control::Insert(1)), "UAD 1176LN Rev E");
    assert!(m.plugin_notice().unwrap().contains("input 1, insert 1"));
    m.store_mut().apply([("/SampleRate".into(), 44100.into())]);
    m.set_text(&id(&s.id, Control::Insert(0)), "UAD 1176LN Rev E");
    assert!(m.plugin_notice().unwrap().contains("Sample rate"));
    assert!(server.write_commands().is_empty(), "refusals must never reach the writer");
    m.store_mut().apply([("/SampleRate".into(), 48000.into())]);
    m.set_text(&id(&s.id, Control::Insert(0)), "UAD 1176LN Rev E");
    assert!(m.plugin_notice().is_none());
    assert_eq!(writes_after(&server, 1), [format!("set {SLOT0}/EffectName/value \"UAD 1176LN Rev E\"")]);
    m.set_text(&id(&s.id, Control::Insert(0)), "UAD 1176LN Rev E");
    assert!(m.plugin_notice().unwrap().contains("Remove the current native insert"));
    assert_eq!(server.write_commands().len(), 1);
}

fn native_tree(maximum: i32) -> ua_engine::Tree {
    let mut t = tree();
    t.set_value("/NativePluginHosting", true.into());
    t.set_value("/NativeMaxInstances", maximum.into());
    t.set_value("/NativeReplacementSupported", false.into());
    t.set_value("/SampleRate", 48000.into());
    let mono = (0..4).map(|n| format!("/devices/0/inputs/{n}/effects/0")).collect::<Vec<_>>().join(",");
    let stereo = "/devices/0/inputs/0/effects/0,/devices/0/inputs/2/effects/0";
    for p in 0..2 {
        t.set_value(&format!("/plugins/{p}/NativeLoadSupported"), true.into());
        t.set_value(&format!("/plugins/{p}/NativeLoadSlots"), mono.clone().into());
        t.set_value(&format!("/plugins/{p}/NativeMonoSlots"), mono.clone().into());
        t.set_value(&format!("/plugins/{p}/NativeStereoSlots"), stereo.into());
        t.set_value(&format!("/plugins/{p}/NativeSampleRate"), 48000.into());
    }
    for n in 0..4 {
        t.set_value(&format!("/devices/0/inputs/{n}/Stereo"), false.into());
        for effect in 0..4 {
            t.set_value(&format!("/devices/0/inputs/{n}/effects/{effect}/EffectName"), "".into());
        }
    }
    t
}

fn assign_native(m: &mut EngineMixer, input: usize, effect: u8) {
    let target = id(&format!("/devices/0/inputs/{input}"), Control::Insert(effect));
    m.set_text(&target, "UAD 1176LN Rev E");
}

#[test]
fn native_stereo_requires_the_advertised_layout_and_pair_leader() {
    let mut t = native_tree(4);
    for n in 2..4 { t.set_value(&format!("/devices/0/inputs/{n}/Stereo"), true.into()); }
    t.set_value("/plugins/1/NativeStereoSlots", "".into());
    let server = MockEngine::start(t, MockOptions::default()).unwrap();
    let mut m = live(&server);
    assign_native(&mut m, 2, 0);
    // A mono-only bundle on a linked (stereo) input: the reason says what to do.
    assert_eq!(
        m.plugin_notice(),
        Some("UAD 1176LN Rev E: mono only — unlink the input or use a stereo bundle.")
    );
    // Linked followers are absent from the assignable topology.
    assert!(m.insert_slot(&id("/devices/0/inputs/3", Control::Insert(0))).is_none());
    assign_native(&mut m, 3, 0);
    assert!(server.write_commands().is_empty());
    m.store_mut().apply([("/plugins/1/NativeStereoSlots".into(), "/devices/0/inputs/2/effects/0".into())]);
    assign_native(&mut m, 2, 0);
    assert!(m.plugin_notice().is_none());
    assert_eq!(writes_after(&server, 1), ["set /devices/0/inputs/2/effects/0/EffectName/value \"UAD 1176LN Rev E\""]);
}

#[test]
fn native_mono_does_not_use_a_stereo_only_capability() {
    let mut t = native_tree(4);
    t.set_value("/plugins/1/NativeMonoSlots", "".into());
    let server = MockEngine::start(t, MockOptions::default()).unwrap();
    let mut m = live(&server);
    assign_native(&mut m, 0, 0);
    assert_eq!(
        m.plugin_notice(),
        Some("UAD 1176LN Rev E: stereo only — link the input or use a mono bundle.")
    );
    assert!(server.write_commands().is_empty());
}

#[test]
fn a_browser_drag_onto_an_input_without_the_bundles_layout_is_forbidden_and_explained() {
    let mut t = native_tree(4);
    t.set_value("/devices/0/inputs/0/Stereo", true.into());
    t.set_value("/devices/0/inputs/1/Stereo", true.into());
    t.set_value("/plugins/1/NativeStereoSlots", "".into());
    let server = MockEngine::start(t, MockOptions::default()).unwrap();
    let mut m = live(&server);
    pump_until(&mut m, "catalogue", |m| m.plugin_catalog().len() == 2);
    let s = in0(&m);
    let hits = [
        hit("browser", Control::BrowserItem(1), Rect::new(0.0, 0.0, 300.0, 40.0)),
        hit(&s.id, Control::Insert(0), Rect::new(400.0, 0.0, 80.0, 48.0)),
    ];
    let mut v = ViewState::default();
    assert!(v.drag_press(&hits, 20.0, 20.0, &m));
    assert!(v.drag_motion(&hits, 420.0, 20.0, false, &m));
    let d = v.drag.as_ref().unwrap();
    assert!(d.target.is_none(), "no image-targeted highlight");
    let why = "UAD 1176LN Rev E: mono only — unlink the input or use a stereo bundle.";
    assert_eq!(d.forbidden.as_ref().map(|(_, r)| r.as_str()), Some(why));
    // The drop: refused without a write, the reason in the browser notice and under the slot.
    apply(v.drag_release(&m).unwrap(), &mut m);
    assert_eq!(m.plugin_notice(), Some(why));
    assert!(v.drop_notice.is_some());
    std::thread::sleep(Duration::from_millis(100));
    assert!(server.write_commands().is_empty());
}

#[test]
fn native_capacity_counts_a_stereo_pair_once_and_deduplicates_catalogue_slots() {
    let mut t = native_tree(2);
    for n in 2..4 { t.set_value(&format!("/devices/0/inputs/{n}/Stereo"), true.into()); }
    t.set_value("/devices/0/inputs/2/effects/0/EffectName", "UAD Neve 1073 Preamp".into());
    let server = MockEngine::start(t, MockOptions::default()).unwrap();
    let mut m = live(&server);
    // The existing stereo lease occupies two channels but consumes one instance.
    assign_native(&mut m, 0, 0);
    assert!(m.plugin_notice().is_none());
    writes_after(&server, 1);
    assign_native(&mut m, 1, 0);
    assert!(m.plugin_notice().unwrap().contains("2 simultaneous inserts"));
    assert_eq!(server.write_commands().len(), 1);
}

#[test]
fn native_occupancy_and_replacement_are_independent_of_instance_capacity() {
    let mut t = native_tree(4);
    t.set_value(&format!("{SLOT0}/EffectName"), "UAD Neve 1073 Preamp".into());
    // A second advertised slot still cannot own an already occupied channel.
    let slots = format!("{SLOT0},/devices/0/inputs/0/effects/1");
    t.set_value("/plugins/1/NativeMonoSlots", slots.into());
    let server = MockEngine::start(t, MockOptions::default()).unwrap();
    let mut m = live(&server);
    assign_native(&mut m, 0, 1);
    assert!(m.plugin_notice().unwrap().contains("already uses this input"), "{:?}", m.plugin_notice());
    assign_native(&mut m, 0, 0);
    assert!(m.plugin_notice().unwrap().contains("Remove the current native insert"));
    assert!(server.write_commands().is_empty());
    m.store_mut().apply([("/NativeReplacementSupported".into(), true.into()), ("/NativeMaxInstances".into(), 1.into())]);
    assign_native(&mut m, 0, 0);
    assert!(m.plugin_notice().is_none(), "replacement does not consume another lease");
    assert_eq!(writes_after(&server, 1), [format!("set {SLOT0}/EffectName/value \"UAD 1176LN Rev E\"")]);
}

#[test]
fn native_stereo_refuses_a_loaded_member_even_when_capacity_is_available() {
    let mut t = native_tree(4);
    for n in 2..4 { t.set_value(&format!("/devices/0/inputs/{n}/Stereo"), true.into()); }
    // A stale occupied member must not be hidden by the linked leader selection.
    t.set_value("/devices/0/inputs/3/effects/0/EffectName", "UAD Neve 1073 Preamp".into());
    let server = MockEngine::start(t, MockOptions::default()).unwrap();
    let mut m = live(&server);
    assign_native(&mut m, 2, 0);
    assert!(m.plugin_notice().unwrap().contains("already uses this input or linked pair"));
    assert!(server.write_commands().is_empty());
}

fn native_chain_tree(maximum_chains: i32, maximum_inserts: i32) -> ua_engine::Tree {
    let mut t = native_tree(maximum_chains);
    t.set_value("/NativeChainSupported", true.into());
    t.set_value("/NativeMaxInserts", maximum_inserts.into());
    // Advertise all four slots; the separate maximum must still be honored.
    let mono = (0..4).flat_map(|n| (0..4).map(move |e| format!("/devices/0/inputs/{n}/effects/{e}"))).collect::<Vec<_>>().join(",");
    let stereo = [0, 2].into_iter().flat_map(|n| (0..4).map(move |e| format!("/devices/0/inputs/{n}/effects/{e}"))).collect::<Vec<_>>().join(",");
    for p in 0..2 {
        t.set_value(&format!("/plugins/{p}/NativeLoadSlots"), mono.clone().into());
        t.set_value(&format!("/plugins/{p}/NativeMonoSlots"), mono.clone().into());
        t.set_value(&format!("/plugins/{p}/NativeStereoSlots"), stereo.clone().into());
    }
    t
}

#[test]
fn native_chain_accepts_four_logical_inserts_with_one_physical_instance() {
    let server = MockEngine::start(native_chain_tree(1, 4), MockOptions::default()).unwrap();
    let mut m = live(&server);
    for effect in 0..4 {
        assign_native(&mut m, 0, effect);
        assert!(m.plugin_notice().is_none(), "{:?}", m.plugin_notice());
        writes_after(&server, usize::from(effect) + 1);
    }
    assign_native(&mut m, 1, 0);
    assert!(m.plugin_notice().unwrap().contains("1 simultaneous input chain"));
    assert_eq!(server.write_commands().len(), 4);
}

#[test]
fn native_chain_requires_both_capabilities_and_honors_the_slot_limit() {
    let mut t = native_chain_tree(4, 4);
    t.set_value("/NativeChainSupported", false.into());
    let server = MockEngine::start(t, MockOptions::default()).unwrap();
    let mut m = live(&server);
    assign_native(&mut m, 0, 1);
    assert!(m.plugin_notice().unwrap().contains("1 insert per input chain"));
    m.store_mut().apply([("/NativeChainSupported".into(), true.into()), ("/NativeMaxInserts".into(), ua_engine::Value::Null)]);
    assign_native(&mut m, 0, 1);
    assert!(m.plugin_notice().unwrap().contains("1 insert per input chain"));
    m.store_mut().apply([("/NativeMaxInserts".into(), 2.into())]);
    assign_native(&mut m, 0, 2);
    assert!(m.plugin_notice().unwrap().contains("2 inserts per input chain"));
    assert!(server.write_commands().is_empty());
    assign_native(&mut m, 0, 1);
    assert!(m.plugin_notice().is_none(), "slot gaps remain valid");
    assert_eq!(writes_after(&server, 1), ["set /devices/0/inputs/0/effects/1/EffectName/value \"UAD 1176LN Rev E\""]);
}

#[test]
fn native_stereo_chain_counts_as_one_and_still_refuses_member_overlap() {
    let mut t = native_chain_tree(2, 4);
    for n in 2..4 { t.set_value(&format!("/devices/0/inputs/{n}/Stereo"), true.into()); }
    for effect in 0..3 { t.set_value(&format!("/devices/0/inputs/2/effects/{effect}/EffectName"), "UAD Neve 1073 Preamp".into()); }
    let server = MockEngine::start(t, MockOptions::default()).unwrap();
    let mut m = live(&server);
    assign_native(&mut m, 0, 0);
    assert!(m.plugin_notice().is_none());
    writes_after(&server, 1);
    assign_native(&mut m, 2, 3);
    assert!(m.plugin_notice().is_none(), "adding within a chain needs no additional physical instance");
    writes_after(&server, 2);
    assign_native(&mut m, 1, 0);
    assert!(m.plugin_notice().unwrap().contains("2 simultaneous input chains"));
    m.store_mut().apply([("/devices/0/inputs/3/effects/0/EffectName".into(), "UAD Neve 1073 Preamp".into()),
                         ("/NativeReplacementSupported".into(), true.into())]);
    assign_native(&mut m, 2, 3);
    assert!(m.plugin_notice().unwrap().contains("already uses this input or linked pair"));
    assert_eq!(server.write_commands().len(), 2);
}

#[test]
fn native_chain_replacement_keeps_the_explicit_replacement_gate() {
    let mut t = native_chain_tree(1, 4);
    for effect in 0..4 { t.set_value(&format!("/devices/0/inputs/0/effects/{effect}/EffectName"), "UAD Neve 1073 Preamp".into()); }
    let server = MockEngine::start(t, MockOptions::default()).unwrap();
    let mut m = live(&server);
    assign_native(&mut m, 0, 2);
    assert!(m.plugin_notice().unwrap().contains("Remove the current native insert"));
    assert!(server.write_commands().is_empty());
    m.store_mut().apply([("/NativeReplacementSupported".into(), true.into())]);
    assign_native(&mut m, 0, 2);
    assert!(m.plugin_notice().is_none());
    assert_eq!(writes_after(&server, 1), ["set /devices/0/inputs/0/effects/2/EffectName/value \"UAD 1176LN Rev E\""]);
}

#[test]
fn native_unison_and_inserts_share_one_physical_input_chain() {
    let mut t = native_chain_tree(1, 4);
    for field in ["NativeLoadSlots", "NativeMonoSlots", "NativeStereoSlots"] {
        t.set_value(&format!("/plugins/0/{field}"), UNISON0.into());
    }
    t.set_value(&format!("{UNISON0}/EffectName"), "UAD Neve 1073 Preamp".into());
    let server = MockEngine::start(t, MockOptions::default()).unwrap();
    let mut m = live(&server);
    assign_native(&mut m, 0, 0);
    assert!(m.plugin_notice().is_none(), "{:?}", m.plugin_notice());
    assert_eq!(writes_after(&server, 1), [format!("set {SLOT0}/EffectName/value \"UAD 1176LN Rev E\"")]);
    assign_native(&mut m, 1, 0);
    assert!(m.plugin_notice().unwrap().contains("1 simultaneous input chain"));
    assert_eq!(server.write_commands().len(), 1);
}

#[test]
fn native_unison_uses_input_stereo_state_and_has_no_follower_slot() {
    let mut t = native_chain_tree(1, 4);
    let follower = "/devices/0/inputs/1/preamps/0/effects/0";
    t.set_value("/plugins/0/NativeMonoSlots", "".into());
    t.set_value("/plugins/0/NativeStereoSlots", format!("{UNISON0},{follower}").into());
    for n in 0..2 { t.set_value(&format!("/devices/0/inputs/{n}/Stereo"), true.into()); }
    let server = MockEngine::start(t, MockOptions::default()).unwrap();
    let mut m = live(&server);
    m.set_text(&id("/devices/0/inputs/0", Control::Insert(UNISON_SLOT)), "UAD Neve 1073 Preamp");
    assert!(m.plugin_notice().is_none(), "{:?}", m.plugin_notice());
    assert_eq!(writes_after(&server, 1), [format!("set {UNISON0}/EffectName/value \"UAD Neve 1073 Preamp\"")]);
    m.set_text(&id("/devices/0/inputs/1", Control::Insert(UNISON_SLOT)), "UAD Neve 1073 Preamp");
    assert_eq!(server.write_commands().len(), 1);
}

/// Four-plug-in catalogue: A mono + stereo, B mono only, C stereo only, D neither.
fn filter_tree(hosting: bool) -> ua_engine::Tree {
    let mut t = tree();
    if hosting {
        t.set_value("/NativePluginHosting", true.into());
    }
    let node = |name: &str, mono: &str, stereo: &str| {
        serde_json::json!({"properties": {
            "Name": {"type": "string", "value": name},
            "Authorized": {"type": "bool", "value": true},
            "Categories": {"type": "string", "value": "Compressors"},
            "NativeMonoSlots": {"type": "string", "value": mono},
            "NativeStereoSlots": {"type": "string", "value": stereo},
        }})
    };
    t.insert_node(
        &serde_json::json!({"children": {
            "0": node("A", SLOT0, "/devices/0/inputs/0/effects/1"),
            "1": node("B", SLOT0, ""),
            "2": node("C", "", "/devices/0/inputs/0/effects/1"),
            "3": node("D", "", ""),
        }}),
        "/plugins",
    );
    t
}

fn visible(m: &EngineMixer) -> Vec<String> {
    let catalog = m.plugin_catalog();
    let mut view = ViewState::default();
    view.browser.assign_to = Some(id("x", Control::Insert(0)));
    let shown = rack::surfaces::browser::filtered(&catalog, &m.plugin_categories(), &view);
    shown.into_iter().map(|i| catalog[i].name.clone()).collect()
}

#[test]
fn browser_lists_only_plugins_native_in_both_layouts_when_hosting() {
    let server = MockEngine::start(filter_tree(true), MockOptions::default()).unwrap();
    let mut m = live(&server);
    assert_eq!(m.plugin_catalog().len(), 4, "indices stay those of the full catalogue");
    assert_eq!(visible(&m), ["A"]);
    m.store_mut().apply([("/NativeMonoOnly".into(), false.into())]);
    assert_eq!(visible(&m), ["A"]);
}

#[test]
fn mono_only_host_lists_its_supported_insert_and_checks_the_destination() {
    let mut t = native_tree(1);
    t.set_value("/NativeMonoOnly", true.into());
    t.set_value("/plugins/0/NativeLoadSupported", false.into());
    for field in ["NativeLoadSlots", "NativeMonoSlots", "NativeStereoSlots"] {
        t.set_value(&format!("/plugins/0/{field}"), "".into());
    }
    t.set_value("/plugins/1/NativeLoadSlots", SLOT0.into());
    t.set_value("/plugins/1/NativeMonoSlots", SLOT0.into());
    t.set_value("/plugins/1/NativeStereoSlots", "".into());
    let server = MockEngine::start(t, MockOptions::default()).unwrap();
    let mut m = live(&server);
    assert_eq!(visible(&m), ["UAD 1176LN Rev E"]);
    m.store_mut().apply([("/NativeMonoOnly".into(), false.into())]);
    assert!(visible(&m).is_empty());
    m.store_mut().apply([("/NativeMonoOnly".into(), true.into())]);
    assert_eq!(visible(&m), ["UAD 1176LN Rev E"]);
    assign_native(&mut m, 1, 0);
    assert!(m.plugin_notice().unwrap().contains("no native mono loader"));
    assert!(server.write_commands().is_empty());
    assign_native(&mut m, 0, 0);
    assert_eq!(writes_after(&server, 1), [format!("set {SLOT0}/EffectName/value \"UAD 1176LN Rev E\"")]);
    m.store_mut().apply([("/plugins/1/NativeLoadSupported".into(), false.into())]);
    assert!(visible(&m).is_empty());
    m.store_mut().apply([
        ("/plugins/1/NativeLoadSupported".into(), true.into()),
        ("/plugins/1/NativeMonoSlots".into(), "".into()),
    ]);
    assert!(visible(&m).is_empty());
}

#[test]
fn browser_lists_everything_without_native_hosting() {
    let server = MockEngine::start(filter_tree(false), MockOptions::default()).unwrap();
    let m = live(&server);
    assert_eq!(visible(&m), ["A", "B", "C", "D"]);
}

/// A load in flight draws as an active plug-in, not a bypassed one: the slot keeps the empty
/// slot's `Power` false until the daemon commits the load (seconds for a native plug-in). A
/// `Power` false that arrives with or after the plug-in is a real bypass.
#[test]
fn a_loading_insert_is_not_drawn_bypassed() {
    use ua_engine::{Store, Value};
    let mut m = EngineMixer::new(Store::from_snapshot(Snapshot::new(tree(), Default::default())));
    let strip = m.inputs()[0].clone();
    let slot = "/devices/0/inputs/0/effects/0";
    m.store_mut().apply([(format!("{slot}/Power"), Value::Bool(false))]);
    assert_eq!(m.inserts(&strip)[0], InsertState::Empty);
    // The console's optimistic name (writes gated: local only), no answer yet.
    m.store_mut().set(&format!("{slot}/EffectName"), "UAD 1176LN Rev E");
    assert_eq!(m.inserts(&strip)[0], InsertState::Loaded { name: "UAD 1176LN Rev E".into(), power: true });
    // The daemon commits: name, then Power true.
    m.store_mut().apply([(format!("{slot}/EffectName"), Value::String("UAD 1176LN Rev E".into())), (format!("{slot}/Power"), Value::Bool(true))]);
    assert!(matches!(m.inserts(&strip)[0], InsertState::Loaded { power: true, .. }));
    // A bypass after the load is drawn as one.
    m.store_mut().apply([(format!("{slot}/Power"), Value::Bool(false))]);
    assert!(matches!(m.inserts(&strip)[0], InsertState::Loaded { power: false, .. }));
    assert!(!m.insert_labels(&strip)[0].clone().unwrap().text.ends_with('…'));
    // A daemon that publishes Status "Loading" (and Power false) while a load runs: active,
    // with the loading look, until Status clears.
    m.store_mut().apply([(format!("{slot}/Status"), Value::String("Loading".into()))]);
    assert!(matches!(m.inserts(&strip)[0], InsertState::Loaded { power: true, .. }));
    assert!(m.insert_labels(&strip)[0].clone().unwrap().text.ends_with('…'));
    m.store_mut().apply([(format!("{slot}/Status"), Value::String(String::new()))]);
    assert!(matches!(m.inserts(&strip)[0], InsertState::Loaded { power: false, .. }));
}

mod guarded_artwork {
    use super::*;
    use ua_engine::{ConnectionState, Tree};

    const INPUT: &str = "/devices/0/inputs/0";
    const EMPTY: &str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    const LOADED: &str = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
    const LOAD: &str = "cccccccccccccccccccccccccccccccc";
    const TITLE: &str = "Test EQ";

    fn hosted(chain: &str, load: &str) -> Tree {
        let mut t = Tree::new();
        t.set_value("/NativePluginHosting", true.into());
        t.set_value("/NativeReplacementSupported", true.into());
        t.set_value("/NativeMaxInstances", 1.into());
        t.set_value("/NativeChainSupported", true.into());
        t.set_value("/NativeMaxInserts", 4.into());
        t.set_value("/SampleRate", 48000.into());
        t.set_value("/devices/0/DeviceOnline", true.into());
        t.insert_node(&serde_json::json!({
            "properties": {
                "Active": {"type":"bool","value":true},
                "Stereo": {"type":"bool","value":false},
                "IOType": {"type":"string","value":"Line"},
                "RecordPreEffects": {"type":"bool","value":true},
                "NativeChainId": {"type":"string","value":chain,"readonly":true}
            },
            "children":{"effects":{"children":{"0":{"properties":{
                "EffectName":{"type":"string","value":if load.is_empty() {""} else {TITLE}},
                "Status":{"type":"string","value":""},
                "Power":{"type":"bool","value":false},
                "EffectInstance":{"type":"pointer","value":if load.is_empty() {0} else {99}},
                "PluginLoadId":{"type":"string","value":load,"readonly":true}
            }}}}}
        }), INPUT);
        for (i, title) in [TITLE, "Other EQ"].into_iter().enumerate() {
            let base = format!("/plugins/{i}");
            t.set_value(&format!("{base}/Name"), title.into());
            t.set_value(&format!("{base}/Authorized"), true.into());
            t.set_value(&format!("{base}/NativeLoadSupported"), true.into());
            for field in ["NativeLoadSlots", "NativeMonoSlots", "NativeStereoSlots"] {
                t.set_value(&format!("{base}/{field}"), SLOT0.into());
            }
            t.set_value(&format!("{base}/NativeSampleRate"), 48000.into());
        }
        t
    }

    fn start(t: Tree) -> (MockEngine, EngineMixer) {
        let server = MockEngine::start(t, MockOptions::default()).unwrap();
        let mut m = live(&server);
        pump_until(&mut m, "ready", |m| m.store().connection().unwrap().status() == ConnectionState::Ready);
        (server, m)
    }

    fn browser_row(m: &EngineMixer, i: u16) -> ControlId {
        id("browser", m.plugin_catalog()[i as usize].browser_control(i))
    }

    fn row(m: &EngineMixer, label: &str) -> ControlId {
        let menu = insert_menu(m, &in0(m).id, 0);
        menu.find(label).unwrap().id.clone().unwrap()
    }

    #[test]
    fn hosted_record_switch_names_the_exact_chain_and_waits_for_readback() {
        let mut tree = hosted(LOADED, LOAD);
        tree.set_value("/NativeRecordTapSupported", true.into());
        let (server, mut m) = start(tree);
        let slot = m.insert_slot(&id(INPUT, Control::Insert(0))).unwrap();
        let hit = m.switch_binding(id(INPUT, Control::RecMon)).id.unwrap();
        assert!(matches!(hit.control, Control::BoundRecMon(_)));
        m.apply(&Action::Toggle(hit.clone()));
        assert!(m.store().insert_change_pending(&slot));
        assert!(m.records_pre_effects(&in0(&m)), "no optimistic REC");
        assert!(m.switch_binding(id(INPUT, Control::RecMon)).id.is_none());
        writes_after(&server, 1);
        let mut current = hosted(EMPTY, LOAD);
        current.set_value(&format!("{INPUT}/RecordPreEffects"), false.into());
        server.set_node(INPUT, &current.node_json(INPUT));
        pump_until(&mut m, "confirmed REC", |m| !m.store().insert_change_pending(&slot));
        assert!(!m.records_pre_effects(&in0(&m)));
        assert_eq!(m.store().insert_change_error(&slot), None);
        m.apply(&Action::Toggle(hit));
        m.apply(&Action::Toggle(id(INPUT, Control::RecMon)));
        m.apply(&Action::Tap(id("nav", Control::AllRecordPreEffects(true))));
        assert!(!m.store().insert_change_pending(&slot));
        assert!(!m.records_pre_effects(&in0(&m)));
        let writes = server.raw_write_commands();
        assert_eq!(writes.len(), 1);
        assert!(writes[0].starts_with(&format!("set {INPUT}/RecordPreEffects/value?if_chain={LOADED}&func_id=")));
        assert!(writes[0].ends_with(" false"));
    }

    #[test]
    fn initial_policy_cannot_race_a_peers_load_or_an_incomplete_release() {
        let mut tree = hosted(EMPTY, "");
        tree.set_value("/NativeRecordTapSupported", true.into());
        let (server, mut m) = start(tree);
        let hit = m.switch_binding(id(INPUT, Control::RecMon)).id.unwrap();
        for (field, value) in [("Status", "Loading".into()), ("Status", "Preparing plug-in…".into()),
                               ("EffectInstance", 47.into()), ("PluginLoadId", LOAD.into())] {
            let path = format!("{SLOT0}/{field}");
            let old = m.store().value(&path).unwrap().clone();
            publish(&server, &mut m, &path, value);
            assert!(m.switch_binding(hit.clone()).id.is_none(), "{field}");
            m.apply(&Action::Toggle(hit.clone()));
            m.apply(&Action::Tap(id("nav", Control::AllRecordPreEffects(false))));
            assert!(m.records_pre_effects(&in0(&m)), "{field}");
            publish(&server, &mut m, &path, old);
        }
        assert!(server.raw_write_commands().is_empty());
    }

    #[test]
    fn a_peer_selecting_mon_on_an_empty_input_must_not_rearm_rec() {
        let mut tree = hosted(EMPTY, "");
        tree.set_value("/NativeRecordTapSupported", true.into());
        let policy = format!("{INPUT}/RecordPreEffects");
        tree.set_value(&policy, false.into());
        let (server, mut m) = start(tree);
        let old = m.switch_binding(id(INPUT, Control::RecMon)).id.unwrap();
        server.push(&policy, true);
        // Order the peer's push before the tap pump without refreshing the view.
        m.store().connection().unwrap().get(&policy, false).unwrap();
        assert!(!m.records_pre_effects(&in0(&m)));
        m.apply(&Action::Toggle(old));
        assert!(m.records_pre_effects(&in0(&m)));
        assert!(m.plugin_notice().unwrap().contains("recording mode changed"));
        assert!(server.raw_write_commands().is_empty());
    }

    #[test]
    fn stock_record_switch_and_vacant_policy_do_not_require_hosted_extensions() {
        for loaded in [false, true] {
            let mut t = if loaded { hosted(LOADED, LOAD) } else { hosted(EMPTY, "") };
            if !loaded { t.set_value("/NativeRecordTapSupported", true.into()); }
            let (server, mut m) = start(t);
            let target = id(INPUT, Control::RecMon);
            assert_eq!(m.switch_binding(target.clone()).id, Some(target.clone()));
            m.apply(&Action::Toggle(target));
            let writes = writes_after(&server, 3);
            assert_eq!(writes, ["set /UndoRecording/value true".into(),
                format!("set {INPUT}/RecordPreEffects/value false"), "set /UndoRecording/value false".into()]);
        }
    }

    #[test]
    fn browser_add_and_bypassed_menu_remove_wait_for_readback() {
        let (server, mut m) = start(hosted(EMPTY, ""));
        let hit = m.insert_binding(id(INPUT, Control::Insert(0)));
        let slot = m.insert_slot(&hit).unwrap();
        let mut v = ViewState::default();
        v.dispatch(Action::Tap(hit), &mut m);
        v.dispatch(Action::Tap(browser_row(&m, 0)), &mut m);
        assert!(m.store().insert_change_pending(&slot), "{:?}", m.plugin_notice());
        assert_eq!(m.inserts(&in0(&m))[0], InsertState::Empty);
        writes_after(&server, 1);
        server.set_node(INPUT, &hosted(LOADED, LOAD).node_json(INPUT));
        pump_until(&mut m, "authoritative Add", |m| !m.store().insert_change_pending(&slot));
        assert_eq!(m.plugin_notice(), None);
        v.dispatch(Action::Tap(row(&m, "Remove")), &mut m);
        assert!(m.store().insert_change_pending(&slot));
        assert!(matches!(m.inserts(&in0(&m))[0], InsertState::Loaded { power: false, .. }));
        writes_after(&server, 2);
        server.set_node(INPUT, &hosted(EMPTY, "").node_json(INPUT));
        pump_until(&mut m, "authoritative Remove", |m| !m.store().insert_change_pending(&slot));
        assert_eq!(m.plugin_notice(), None);
        let writes = server.raw_write_commands();
        assert_eq!(writes.len(), 2);
        for (request, chain, name) in [(&writes[0], EMPTY, TITLE), (&writes[1], LOADED, "")] {
            assert!(request.starts_with(&format!("set {SLOT0}/EffectName/value?if_chain={chain}&func_id=")));
            assert!(request.ends_with(&format!(" {}", serde_json::json!(name))));
        }
    }

    #[test]
    fn stale_menu_browser_and_drag_never_become_a_replacement() {
        let (server, mut m) = start(hosted(EMPTY, ""));
        let mut v = ViewState::default();
        v.dispatch(Action::Tap(row(&m, "Assign...")), &mut m);
        let hit = m.insert_binding(id(INPUT, Control::Insert(0)));
        let slot = m.insert_slot(&hit).unwrap();
        let drop = rack::dnd::drop_effects(&DragPayload::Plugin { name: TITLE.into() }, &hit, false, &m);
        server.set_node(INPUT, &hosted(EMPTY, LOAD).node_json(INPUT));
        server.push(&format!("{INPUT}/NativeChainId"), LOADED);
        pump_until(&mut m, "another client's Add", |m| m.store().can_change_insert(&slot, LOADED, Some(LOAD)));
        v.dispatch(Action::Tap(browser_row(&m, 1)), &mut m);
        assert!(m.plugin_notice().unwrap().contains("changed"));
        apply(drop, &mut m);
        assert!(m.plugin_notice().unwrap().contains("changed"));
        let remove = row(&m, "Remove");
        server.push(&slot.load_id(), EMPTY);
        pump_until(&mut m, "same title and instance, new load", |m| m.store().can_change_insert(&slot, LOADED, Some(EMPTY)));
        v.dispatch(Action::Tap(remove), &mut m);
        assert!(m.plugin_notice().unwrap().contains("changed"));
        v.dispatch(Action::Tap(row(&m, "Remove All")), &mut m);
        assert!(m.last_refusal().unwrap().0.contains("one at a time"));
        assert!(!m.store().insert_change_pending(&slot));
        // A newly armed replacement also binds the prior load. No optimistic title.
        v.dispatch(Action::Tap(row(&m, "Assign...")), &mut m);
        v.dispatch(Action::Tap(browser_row(&m, 1)), &mut m);
        assert_eq!(writes_after(&server, 1), [
            format!("set {SLOT0}/EffectName/value?if_chain={LOADED}&if_plugin={EMPTY} \"Other EQ\"")
        ]);
        assert!(server.raw_write_commands()[0].contains("&func_id="));
        assert_eq!(m.store().value(&slot.effect_name()), Some(&ua_engine::Value::from(TITLE)));
    }

    #[test]
    fn repaint_does_not_retarget_an_open_insert_menu() {
        let (server, mut m) = start(hosted(LOADED, LOAD));
        let target = m.insert_binding(id(INPUT, Control::Insert(0)));
        let slot = m.insert_slot(&target).unwrap();
        let hits = [Hit { rect: Rect::new(0., 0., 80., 48.), id: target, kind: HitKind::Tap }];
        let mut v = ViewState::default();
        assert!(v.context_click(&hits, 10., 10.));
        let repaint = |m: &EngineMixer| rack::menu::build_menu(m, &v, &v.menu.as_ref().unwrap().target, false).0;
        assert!(repaint(&m).find("Remove").is_some());
        server.push(&slot.load_id(), EMPTY);
        pump_until(&mut m, "reused title and instance", |m| m.store().can_change_insert(&slot, LOADED, Some(EMPTY)));
        let stale = repaint(&m);
        assert!(stale.items().is_empty());
        assert!(matches!(&stale.entries[..], [PopupEntry::Header(s)] if s.contains("CHANGED")));
        assert!(insert_menu(&m, &in0(&m).id, 0).find("Remove").is_some());
        assert!(server.raw_write_commands().is_empty());
    }

    // A client-only edit can be overtaken by initial subscription pushes during dispatch.
    fn publish(server: &MockEngine, m: &mut EngineMixer, path: &str, value: ua_engine::Value) {
        server.push(path, value.clone());
        pump_until(m, path, |m| m.store().value(path) == Some(&value));
    }

    #[test]
    fn guarded_add_requires_confirmed_input_policy_status_and_capacity() {
        let (server, mut m) = start(hosted(EMPTY, ""));
        let hit = m.insert_binding(id(INPUT, Control::Insert(0)));
        let slot = m.insert_slot(&hit).unwrap();
        for (path, value) in [
            ("/NativeMaxInstances", ua_engine::Value::Null),
            ("/NativeMaxInserts", 1.5.into()),
            ("/NativeMaxInserts", 5.into()),
            ("/NativeChainSupported", 1.into()),
        ] {
            let old = m.store().value(path).unwrap().clone();
            publish(&server, &mut m, path, value);
            m.set_text(&hit, TITLE);
            assert_eq!(m.plugin_notice(), Some("Capacity unknown"), "{path}");
            assert!(!m.store().insert_change_pending(&slot));
            publish(&server, &mut m, path, old);
        }
        let policy = format!("{INPUT}/RecordPreEffects");
        publish(&server, &mut m, &policy, 1.into());
        m.set_text(&hit, TITLE);
        assert!(m.plugin_notice().unwrap().contains("policy"));
        publish(&server, &mut m, &policy, true.into());
        m.set_text(&hit, TITLE);
        assert!(m.plugin_notice().unwrap().contains("changed"));
        let refreshed = m.insert_binding(id(INPUT, Control::Insert(0)));
        publish(&server, &mut m, &slot.status(), "Loading".into());
        m.set_text(&refreshed, TITLE);
        assert!(m.plugin_notice().unwrap().contains("unverified"));
        assert!(!m.store().insert_change_pending(&slot));
        assert!(server.raw_write_commands().is_empty());
    }

    #[test]
    fn drag_motion_in_the_same_cell_keeps_the_first_grant() {
        let (server, mut m) = start(hosted(EMPTY, ""));
        let target = id(INPUT, Control::Insert(0));
        let slot = m.insert_slot(&target).unwrap();
        let hits = |m: &EngineMixer| [
            Hit { rect: Rect::new(0., 0., 80., 48.), id: browser_row(m, 1), kind: HitKind::Tap },
            Hit { rect: Rect::new(100., 0., 80., 48.), id: m.insert_binding(target.clone()), kind: HitKind::Tap },
        ];
        let mut v = ViewState::default();
        assert!(v.drag_press(&hits(&m), 10., 10., &m));
        assert!(v.drag_motion(&hits(&m), 110., 10., false, &m));
        assert!(v.drag.as_ref().unwrap().target.is_some());
        server.set_node(INPUT, &hosted(EMPTY, LOAD).node_json(INPUT));
        server.push(&format!("{INPUT}/NativeChainId"), LOADED);
        pump_until(&mut m, "another client's Add", |m| m.store().can_change_insert(&slot, LOADED, Some(LOAD)));
        for x in [111., 112.] {
            assert!(v.drag_motion(&hits(&m), x, 10., false, &m));
            assert!(v.drag.as_ref().unwrap().forbidden.is_some());
        }
        apply(v.drag_release(&m).unwrap(), &mut m);
        assert!(m.plugin_notice().unwrap().contains("changed"));
        assert!(!m.store().insert_change_pending(&slot));
        assert_eq!(m.store().value(&slot.effect_name()), Some(&TITLE.into()));
        assert!(server.raw_write_commands().is_empty());
    }

    #[test]
    fn browser_rejects_reused_catalogue_indices_and_hidden_titles() {
        let (server, mut m) = start(hosted(EMPTY, ""));
        let target = id(INPUT, Control::Insert(0));
        let slot = m.insert_slot(&target).unwrap();
        let mut v = ViewState::default();
        let original = browser_row(&m, 0);
        v.dispatch(Action::Tap(original.clone()), &mut m);
        publish(&server, &mut m, "/plugins/0/Name", "Third EQ".into());
        v.dispatch(Action::Tap(m.insert_binding(target.clone())), &mut m);
        assert!(v.browser.notice.unwrap().contains("changed"));
        assert!(!m.store().insert_change_pending(&slot));
        let mut v = ViewState::default();
        v.dispatch(Action::Tap(m.insert_binding(target)), &mut m);
        v.dispatch(Action::Tap(original), &mut m);
        assert!(v.browser.notice.unwrap().contains("changed"));
        publish(&server, &mut m, "/plugins/0/NativeStereoSlots", "".into());
        assert!(m.plugin_catalog()[0].hidden);
        v.dispatch(Action::Tap(browser_row(&m, 0)), &mut m);
        assert!(v.browser.notice.unwrap().contains("changed"));
        assert!(!m.store().insert_change_pending(&slot));
        assert!(server.raw_write_commands().is_empty());
    }

    #[test]
    fn remove_modifier_surfaces_a_host_refusal_without_retry() {
        let (server, mut m) = start(hosted(LOADED, LOAD));
        let hit = m.insert_binding(id(INPUT, Control::Insert(0)));
        let slot = m.insert_slot(&hit).unwrap();
        server.refuse(&slot.effect_name(), "");
        let mut v = ViewState::default();
        v.modifier = Some(rack::surfaces::Modifier::Remove);
        v.dispatch(Action::Tap(hit), &mut m);
        assert!(m.store().insert_change_pending(&slot));
        pump_until(&mut m, "refused Remove", |m| !m.store().insert_change_pending(&slot));
        assert_eq!(m.plugin_notice(), Some("Unable to set value."));
        assert_eq!(m.last_refusal().unwrap().0, "Unable to set value.");
        assert_eq!(server.raw_write_commands().len(), 1);
        assert!(server.raw_write_commands()[0].contains(&format!("?if_chain={LOADED}")));
        assert!(matches!(m.inserts(&in0(&m))[0], InsertState::Loaded { .. }));
    }

    #[test]
    fn unavailable_grants_never_fall_back_to_plain_set() {
        let (server, mut m) = start(hosted("", ""));
        let target = id(INPUT, Control::Insert(0));
        m.set_text(&m.insert_binding(target.clone()), TITLE);
        assert!(m.plugin_notice().unwrap().contains("unverified"));
        let slot = m.insert_slot(&target).unwrap();
        server.push(&format!("{INPUT}/NativeChainId"), EMPTY);
        pump_until(&mut m, "grant", |m| m.store().can_change_insert(&slot, EMPTY, None));
        m.set_text(&target, TITLE);
        assert!(m.plugin_notice().unwrap().contains("changed"));
        let hit = m.insert_binding(target);
        m.store_mut().set_writes_enabled(false);
        m.set_text(&hit, TITLE);
        assert!(m.plugin_notice().unwrap().contains("read-only"));
        m.store_mut().set_writes_enabled(true);
        publish(&server, &mut m, "/plugins/0/Authorized", false.into());
        m.set_text(&hit, TITLE);
        assert_eq!(m.plugin_notice(), Some("Not authorised"));
        assert!(server.raw_write_commands().is_empty());
        assert_eq!(m.inserts(&in0(&m))[0], InsertState::Empty);
        assert!(!m.store().insert_change_pending(&slot));
    }
}
