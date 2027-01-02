use super::*;

const INPUT: &str = "/devices/0/inputs/1";

#[test]
fn held_refresh_reconciles_suppressed_edits_and_late_echoes_with_the_engine() {
    for (field, accepted) in [("Stereo", false), ("Stereo", true), ("Mute", false)] {
        let path = format!("{INPUT}/{field}");
        let mut tree = Tree::new();
        tree.set_value(&path, false.into());
        // No IOType, hence no automatic value subscription. Only a read
        // can reveal a silently suppressed edit after the initial GET.
        let server = crate::MockEngine::start(tree, crate::MockOptions::default()).unwrap();
        let mut store = Store::new();
        store.connect(server.endpoint(), crate::Options::default());
        let end = Instant::now() + Duration::from_secs(5);
        let wait = |s: &mut Store, ready: fn(&Store) -> bool| {
            while !ready(s) {
                assert!(Instant::now() < end, "{field}, accepted={accepted}");
                s.drain();
                std::thread::sleep(Duration::from_millis(5));
            }
        };
        wait(&mut store, |s| s.status == Status::Live);
        store.set_echo_hold(Duration::from_secs(30));
        store.commit(&path, true); // default write gate suppresses the edit
        assert!(store.refresh(INPUT));
        wait(&mut store, |s| s.node_revision() == 1);
        assert_eq!(store.value(&path), Some(&Value::Bool(true)));
        assert_eq!(server.value(&path), Some(Value::Bool(false)));
        if accepted {
            // A later matching echo is swallowed by the hold. Its metadata
            // must still replace that of the initial, disagreeing reply.
            let mut node = store.tree().node_json(INPUT);
            node["properties"][field]["enabled"] = false.into();
            server.set_node(INPUT, &node);
            store.apply([(path.clone(), true.into())]);
        }
        let release = store.model.holds[&path].until;
        store.release_holds(release);
        store.poll_refresh(release);
        wait(&mut store, |s| s.refresh_inflight.is_empty() && s.value_inflight.is_empty());
        assert_eq!(store.value(&path), server.value(&path).as_ref(), "{field}");
        if accepted {
            assert_eq!(store.meta(&path).unwrap().enabled, Some(false));
        }
        assert!(server.write_commands().is_empty());
    }
}

#[test]
fn refreshing_input_one_does_not_invalidate_input_ten() {
    let mut store = Store::new();
    let sibling = "/devices/0/inputs/10/Stereo";
    let sent = store.revision();
    store.apply([(sibling.to_owned(), true.into())]);
    let data = serde_json::json!({"properties": {"Stereo": {"value": false}}});
    store.apply_subtree(INPUT, sent, &data);
    assert_eq!(store.value(&format!("{INPUT}/Stereo")), Some(&Value::Bool(false)));
    assert_eq!(store.value(sibling), Some(&Value::Bool(true)));
    assert!(store.refresh_due.is_empty());
}

#[test]
fn idle_ui_rechecks_a_suppressed_edit_even_with_an_older_read_in_flight() {
    let path = format!("{INPUT}/Mute");
    let mut tree = Tree::new();
    tree.set_value(&path, false.into());
    let original = tree.node_json(INPUT);
    let server = crate::MockEngine::start(tree, crate::MockOptions::default()).unwrap();
    let mut store = Store::new();
    store.connect(server.endpoint(), crate::Options::default());
    let end = Instant::now() + Duration::from_secs(5);
    while store.status != Status::Live {
        assert!(Instant::now() < end);
        store.drain();
        std::thread::sleep(Duration::from_millis(5));
    }

    assert!(store.reread(&path));
    store.commit(&path, true);
    store.apply_subtree(INPUT, store.revision(), &original);
    store.release_holds(store.model.holds[&path].until);
    assert_eq!(store.value_inflight.len(), 2);
    assert!(store.reread(&path)); // duplicate request for the current edit
    assert_eq!(store.value_inflight.len(), 2);
    assert!(store.refresh_inflight.is_empty());
    while !store.value_inflight.is_empty() {
        let deadline = store.next_deadline().expect("idle UI must poll outstanding GETs");
        assert!(deadline < end);
        std::thread::sleep(deadline.saturating_duration_since(Instant::now()));
        store.drain();
    }
    assert_eq!(store.value(&path), Some(&Value::Bool(false)));
    assert!(server.write_commands().is_empty());
}

#[test]
fn late_input_metadata_cannot_undo_link_after_its_echo_hold() {
    let mut store = Store::new();
    let stereo = format!("{INPUT}/Stereo");
    store.model.set_value(&stereo, false.into());
    let sent = store.revision();
    let stale = store.tree().node_json(INPUT);
    store.commit(&stereo, true);
    store.apply([(stereo.clone(), true.into())]);
    store.release_holds(Instant::now() + Duration::from_secs(1));
    assert!(store.model.holds.is_empty());
    let linked = store.revision();
    store.apply_subtree(INPUT, sent, &stale);
    assert_eq!(store.value(&stereo), Some(&Value::Bool(true)));
    assert_eq!(store.revision(), linked);
    assert_eq!(store.node_revision(), 0);
    assert!(store.refresh_due.contains_key(INPUT));
    let mut fresh = store.tree().node_json(INPUT);
    fresh["properties"]["Stereo"]["enabled"] = true.into();
    store.apply_subtree(INPUT, linked, &fresh);
    assert_eq!(store.meta(&stereo).unwrap().enabled, Some(true));
    assert_eq!(store.node_revision(), 1);
}

#[test]
fn merge_metadata_without_losing_new_pushes_or_local_values() {
    let mut store = Store::new();
    let gain = format!("{INPUT}/Gain");
    let hidden = format!("{INPUT}/Hidden");
    let held = format!("{INPUT}/HeldGain");
    let obsolete = format!("{INPUT}/effects/0/parameters/3/StepValue");
    let removed = format!("{INPUT}/effects/0/parameters/4/StepValue");
    let mute = format!("{INPUT}/Mute");
    let name = format!("{INPUT}/Name");
    store.commit(&mute, true);
    store.commit(&held, 22.0);
    store.commit(&obsolete, 10.0);
    let sent = store.revision();
    store.commit(&removed, 11.0);
    store.apply([(obsolete.clone(), 8.0.into()), (removed.clone(), 7.0.into())]);
    store.apply([(gain.clone(), 32.0.into()), (hidden.clone(), true.into())]);
    let reply = serde_json::json!({"properties": {
        "Gain": {"value": 21.0, "enabled": false}, "Mute": {"value": false}, "Name": {"value": "Line"}
    }});
    store.apply_subtree(INPUT, sent, &reply);
    assert_eq!(store.value(&mute), Some(&Value::Bool(true)));
    assert_eq!(store.value(&gain), Some(&Value::Number(32.0)));
    assert_eq!(store.meta(&gain).unwrap().enabled, Some(false));
    assert_eq!(store.value(&hidden), Some(&Value::Bool(true)));
    assert_eq!(store.value(&held), Some(&Value::Number(22.0)));
    assert!(!store.tree().has_property(&obsolete));
    assert!(!store.tree().has_property(&removed));
    store.release_holds(Instant::now() + SLOW_ECHO_CAP);
    assert!(!store.tree().has_property(&obsolete));
    assert!(!store.tree().has_property(&removed));
    assert_eq!(store.value(&name).and_then(Value::as_str), Some("Line"));
}

#[test]
fn a_replacement_slot_does_not_inherit_the_previous_parameter_drag() {
    let slot = format!("{INPUT}/effects/0");
    let id = format!("{slot}/EffectInstance");
    let param = format!("{slot}/parameters/3/StepValue");
    for (pushed, replaced) in [(true, true), (false, true), (false, false)] {
        let mut store = Store::new();
        store.apply([(id.clone(), 1.0.into()), (param.clone(), 4.0.into())]);
        let mut fresh = store.tree().node_json(&slot);
        store.commit(&param, 10.0);
        store.apply([(param.clone(), 8.0.into())]); // queued echo from the old drag
        if replaced {
            fresh["properties"]["EffectInstance"]["value"] = 2.into();
        }
        if pushed {
            store.apply([(id.clone(), 2.0.into())]);
        }
        store.apply_subtree(&slot, store.revision(), &fresh);
        if replaced {
            assert_eq!(store.value(&param), Some(&Value::Number(4.0)));
            store.release_holds(Instant::now() + SLOW_ECHO_CAP);
            assert_eq!(store.value(&param), Some(&Value::Number(4.0)));
        } else {
            assert_eq!(store.value(&param), Some(&Value::Number(10.0)));
        }
    }
}

#[test]
fn coherent_slot_readback_confirms_a_reused_numeric_instance() {
    let slot = format!("{INPUT}/effects/0");
    let (id, name, status) = (format!("{slot}/EffectInstance"), format!("{slot}/EffectName"), format!("{slot}/Status"));
    let mut store = Store::new();
    store.apply([(name.clone(), "A".into()), (status.clone(), "".into()), (id.clone(), 42.0.into())]);
    store.apply([(status.clone(), "Loading".into())]);
    let mut reply = store.tree().node_json(&slot);
    reply["properties"]["EffectName"]["value"] = "B".into();
    reply["properties"]["Status"]["value"] = "".into();
    assert!(store.apply_subtree(&slot, store.revision(), &reply));
    assert!(store.path_revision(&id) >= store.path_revision(&name));
    assert!(store.path_revision(&id) >= store.path_revision(&status));
    let revision = store.revision();
    assert!(store.apply_subtree(&slot, revision, &reply));
    assert_eq!(store.revision(), revision);
}

#[test]
fn readback_cannot_pair_an_optimistic_title_with_the_previous_handle() {
    let slot = format!("{INPUT}/effects/0");
    let (id, name) = (format!("{slot}/EffectInstance"), format!("{slot}/EffectName"));
    let mut store = Store::new();
    store.apply([(name.clone(), "A".into()), (format!("{slot}/Status"), "".into()), (id.clone(), 42.0.into())]);
    let reply = store.tree().node_json(&slot);
    store.commit(&name, "B");
    assert!(store.apply_subtree(&slot, store.revision(), &reply));
    assert_eq!(store.value(&name).and_then(Value::as_str), Some("B"));
    assert!(store.path_revision(&id) < store.path_revision(&name));
    assert!(store.refresh_due.contains_key(&slot));
}

#[test]
fn a_reconnected_device_needs_its_own_slot_readback() {
    let mut store = Store::new();
    let slot = format!("{INPUT}/effects/0");
    let online = "/devices/0/DeviceOnline".to_string();
    store.apply([(online.clone(), true.into()), (format!("{slot}/EffectInstance"), 42.0.into())]);
    let reply = store.tree().node_json(&slot);
    let sent = store.revision();
    store.apply([(online.clone(), false.into()), (online, true.into())]);
    assert!(!store.apply_subtree(&slot, sent, &reply));
    assert!(store.refresh_due.contains_key(&slot));
}

#[test]
fn completing_a_slot_load_invalidates_the_loading_reply() {
    let mut store = Store::new();
    let slot = format!("{INPUT}/effects/0");
    let name = format!("{slot}/EffectName");
    let status = format!("{slot}/Status");
    store.apply([(name.clone(), "Current".into()), (status.clone(), "Loading".into())]);
    let sent = store.revision();
    let mut stale = store.tree().node_json(INPUT);
    stale["children"]["effects"]["children"]["0"]["properties"]["EffectName"]["value"] = "Old".into();
    store.apply([(status.clone(), "".into())]);
    store.apply_subtree(INPUT, sent, &stale);
    assert_eq!(store.value(&name).and_then(Value::as_str), Some("Current"));
    assert_eq!(store.value(&status).and_then(Value::as_str), Some(""));
    assert!(store.refresh_due.contains_key(INPUT));
}

#[test]
fn overlapping_gets_wait_without_blocking_disjoint_inputs() {
    let mut tree = Tree::new();
    tree.set_value(&format!("{INPUT}/Stereo"), false.into());
    let server = crate::MockEngine::start(tree, crate::MockOptions::default()).unwrap();
    let mut store = Store::new();
    store.connect(server.endpoint(), crate::Options::default());
    let end = Instant::now() + Duration::from_secs(5);
    while store.status != Status::Live {
        assert!(Instant::now() < end);
        store.drain();
        std::thread::sleep(Duration::from_millis(5));
    }
    assert!(store.refresh(INPUT));
    store.poll_refresh(Instant::now());
    assert!(store.refresh_busy("/devices/0/inputs"));
    assert!(store.refresh_busy(INPUT));
    assert!(store.refresh_busy(&format!("{INPUT}/effects/0")));
    assert!(!store.refresh_busy("/devices/0/inputs/10"));
    assert!(store.refresh(INPUT));
    assert!(store.refresh(INPUT));
    assert_eq!(store.refresh_due.len(), 1);
    assert!(store.next_deadline().unwrap() > store.refresh_due[INPUT]);
    while !store.refresh_inflight.is_empty() || !store.refresh_due.is_empty() {
        assert!(Instant::now() < end);
        store.drain();
        std::thread::sleep(Duration::from_millis(5));
    }
    assert_eq!(store.node_revision(), 2);
    assert!(server.write_commands().is_empty());
    assert!(store.refresh(INPUT));
    store.poll_refresh(Instant::now());
    store.install(Tree::new(), SnapshotInfo::default());
    assert!(store.refresh_inflight.is_empty() && store.refresh_due.is_empty());
}
