//! One guarded, discrete SET per input. Only a recursive input GET dispatched
//! after the reply can confirm the result. A timeout never queues another SET.

use super::{InsertPaths, Json, PendingReply, Store, Value};
use crate::connection::valid_plugin_load_id;
use crate::error::Error;

pub(super) struct Change {
    slot: InsertPaths,
    chain: String,
    target: Target,
    phase: Phase,
}

enum Target {
    Insert { replace_load: Option<String>, title: String },
    RecordTap { pre: bool, layout: Layout },
}

// A tap recomposes the existing chain. No slot may move, appear, disappear
// or be replaced, even if a replacement would reuse its title and instance.
#[derive(PartialEq)]
struct Layout {
    channel: usize,
    stereo: Option<bool>,
    io_type: String,
    sample_rate: Option<Value>,
    slots: Vec<(String, Option<Load>)>,
}

#[derive(PartialEq)]
struct Load {
    id: String,
    title: String,
    instance: u64,
}

enum Phase {
    Sending(PendingReply),
    Reading { since: u64, error: Option<String> },
}

fn input(slot: &InsertPaths) -> Option<&str> {
    slot.base.rsplit_once("/effects/").map(|(node, _)| node)
}

fn echoes_guards(msg: &crate::Message, chain: &str, replace_load: Option<&str>) -> bool {
    let Some(params) = &msg.parameters else { return false };
    params.get("if_chain").and_then(Json::as_str) == Some(chain)
        && match replace_load {
            Some(load) => params.get("if_plugin").and_then(Json::as_str) == Some(load),
            None => !params.contains_key("if_plugin"),
        }
}

impl Change {
    fn acknowledged(&self, node: &str, msg: &crate::Message) -> bool {
        match &self.target {
            Target::Insert { replace_load, title } => {
                msg.path == format!("{}/value", self.slot.effect_name())
                    && echoes_guards(msg, &self.chain, replace_load.as_deref())
                    && msg.data.as_ref().and_then(Json::as_str) == Some(title.as_str())
            }
            Target::RecordTap { pre, .. } => {
                msg.path == format!("{node}/RecordPreEffects/value")
                    && echoes_guards(msg, &self.chain, None)
                    && msg.data.as_ref().and_then(Json::as_bool) == Some(*pre)
            }
        }
    }
}

impl Store {
    /// Runtime capability and revision advertised on an active input leader.
    pub fn native_chain_id(&self, slot: &InsertPaths) -> Option<&str> {
        let node = self.live_native_input(slot)?;
        // A chain ID push can arrive before a replacement's slot pushes.
        // Never pair the new grant with a title still on screen from before.
        if self.model.changing_plugins.contains(node) {
            return None;
        }
        let (0, channel, _) = InsertPaths::input_slot(&slot.base)? else { return None };
        let strip = self.topology_for_device(0)?.all_inputs.iter().find(|s| s.index == channel)?;
        if !strip.inserts.contains(slot) {
            return None;
        }
        let property = self.property(&format!("{node}/NativeChainId"))?;
        let chain = property.value.as_ref()?.as_str()?;
        (property.meta.readonly && property.meta.ty.as_deref() == Some("string") && valid_plugin_load_id(chain))
            .then_some(chain)
    }

    fn vacant_insert(&self, slot: &InsertPaths) -> bool {
        self.value(&slot.effect_name()).and_then(Value::as_str) == Some("")
            && self.value(&slot.effect_instance()) == Some(&Value::Number(0.0))
            && self.value(&slot.status()).and_then(Value::as_str) == Some("")
            && self.property(&slot.load_id()).is_none_or(|p| p.value.as_ref().and_then(Value::as_str) == Some(""))
    }

    /// An empty name alone can be the first half of a load or removal.
    /// Preselecting a policy without a live chain requires a stable vacancy.
    pub fn insert_chain_vacant(&self, strip: &crate::InputStrip) -> bool {
        !self.model.changing_plugins.contains(&strip.base)
            && !self.insert_changes.contains_key(&strip.base)
            && strip.inserts.iter().all(|slot| {
                !self.model.changing_plugins.contains(&slot.base) && self.vacant_insert(slot)
            })
    }

    /// Includes the interval between a SET reply and its authoritative readback.
    pub fn insert_change_pending(&self, slot: &InsertPaths) -> bool {
        input(slot).is_some_and(|node| self.insert_changes.contains_key(node))
    }

    /// Last refusal or unknown result on this input, cleared on the next request or disconnect.
    pub fn insert_change_error(&self, slot: &InsertPaths) -> Option<&str> {
        self.insert_errors.get(input(slot)?).map(String::as_str)
    }

    fn can_change_chain(&self, slot: &InsertPaths, chain: &str) -> bool {
        self.writer.writes_enabled && self.connection().is_some_and(|h| h.allows_writes())
            && !self.insert_change_pending(slot)
            && self.native_chain_id(slot) == Some(chain)
    }

    fn record_tap_layout(&self, slot: &InsertPaths, pre: bool) -> Option<Layout> {
        let (0, channel @ 0..=99, _) = InsertPaths::input_slot(&slot.base)? else { return None };
        let strip = self.topology_for_device(0)?.input(channel)?;
        let path = strip.record_pre_effects();
        let tap = self.property(&path)?;
        if self.value("/NativeRecordTapSupported") != Some(&Value::Bool(true))
            || self.value("/NativeChainSupported").is_some_and(|v| v != &Value::Bool(true))
            || tap.meta.readonly || tap.meta.enabled == Some(false)
            || !matches!(tap.meta.ty.as_deref(), None | Some("bool"))
            || tap.value != Some(Value::Bool(pre)) || self.model.holds.contains_key(&path)
        {
            return None;
        }
        let stereo = match self.value(&strip.stereo()) {
            Some(Value::Bool(s)) if *s == strip.is_stereo() => Some(*s),
            None if !strip.is_stereo() => None,
            _ => return None,
        };
        let mut slots = Vec::new();
        let unison = strip.preamp.as_ref().map(|p| &p.unison).filter(|s| self.tree().has_node(&s.base));
        for current in strip.inserts.iter().chain(unison) {
            if self.model.changing_plugins.contains(&current.base) {
                return None;
            }
            let load = if current != slot && self.vacant_insert(current) {
                None
            } else {
                // A stock x4 strip publishes eight places. Vacant rows above
                // the native chain limit must be checked, not counted as loads.
                if current.index > 3 { return None; }
                let id = self.owned_plugin_load(current)?;
                Some(Load {
                    id: id.into(),
                    title: self.value(&current.effect_name())?.as_str()?.into(),
                    instance: self.value(&current.effect_instance())?.as_i64()? as u64,
                })
            };
            slots.push((current.base.clone(), load));
        }
        Some(Layout {
            channel, stereo, io_type: strip.io_type.clone()?, sample_rate: self.value("/SampleRate").cloned(), slots,
        })
    }

    /// The caller must name a live ordinary insert on the input leader.
    /// True records before the ordinary inserts (MON), false after (REC). Unison is upstream of both.
    pub fn can_change_record_tap(&self, slot: &InsertPaths, chain: &str, pre: bool) -> bool {
        self.can_change_chain(slot, chain) && self.record_tap_layout(slot, !pre).is_some()
    }

    /// Send once. As for an insert assignment, success here only starts the
    /// request. Use insert_change_pending and insert_change_error for the result.
    pub fn change_record_tap(&mut self, slot: &InsertPaths, chain: &str, pre: bool) -> bool {
        if !self.can_change_chain(slot, chain) {
            return false;
        }
        let Some(layout) = self.record_tap_layout(slot, !pre) else { return false };
        let Some(handle) = self.connection() else { return false };
        let result = handle.request_record_tap(self.generation, layout.channel, chain, pre);
        self.track_change(slot, chain, Target::RecordTap { pre, layout }, result)
    }

    /// None requires an explicitly vacant slot. Some requires the same owned load.
    pub fn can_change_insert(&self, slot: &InsertPaths, chain: &str, expected_load: Option<&str>) -> bool {
        self.can_change_chain(slot, chain)
            && self.property(&slot.effect_name()).is_some_and(|p| {
                !p.meta.readonly && p.meta.enabled != Some(false) && p.meta.ty.as_deref() == Some("string")
            })
            && match expected_load {
                None => self.vacant_insert(slot),
                Some(load) => self.owned_plugin_load(slot) == Some(load),
            }
    }

    /// Queue Add (None, title), Remove (Some(load), ""), or Replace (Some(load), new title).
    pub fn change_insert(&mut self, slot: &InsertPaths, chain: &str, expected_load: Option<&str>, title: &str) -> bool {
        if (expected_load.is_none() && title.is_empty()) || !self.can_change_insert(slot, chain, expected_load) {
            return false;
        }
        // Only Replace needs both guards. Legacy owners reject the pair.
        let replace_load = expected_load.filter(|_| !title.is_empty());
        if replace_load.is_some()
            && (self.value("/NativeReplacementSupported") != Some(&Value::Bool(true))
                || self.value(&slot.effect_name()).and_then(Value::as_str) == Some(title))
        {
            return false;
        }
        let Some(handle) = self.connection() else { return false };
        let result = handle.request_insert_change(self.generation, &slot.effect_name(), chain, replace_load, title);
        let target = Target::Insert { replace_load: replace_load.map(str::to_owned), title: title.into() };
        self.track_change(slot, chain, target, result)
    }

    fn track_change(
        &mut self, slot: &InsertPaths, chain: &str, target: Target, result: super::Result<PendingReply>,
    ) -> bool {
        let Some(node) = input(slot) else { return false };
        match result {
            Ok(reply) => {
                self.insert_errors.remove(node);
                self.insert_changes.insert(node.into(), Change {
                    slot: slot.clone(), chain: chain.into(), target, phase: Phase::Sending(reply),
                });
                self.model.revision += 1;
                true
            }
            Err(error) => {
                self.insert_errors.insert(node.into(), error.to_string());
                self.model.revision += 1;
                false
            }
        }
    }

    pub(super) fn poll_insert_changes(&mut self) {
        for (node, change) in &mut self.insert_changes {
            let Phase::Sending(pending) = &change.phase else { continue };
            let Some(reply) = pending.try_take() else { continue };
            let error = match reply {
                Ok(msg) if change.acknowledged(node, &msg) => None,
                Ok(_) => Some("Insert result unknown (invalid acknowledgement)".into()),
                Err(Error::Engine { message, .. }) => Some(message),
                Err(e) => Some(format!("Insert result unknown ({e})")),
            };
            // Exclude any GET already in flight, even if nothing else changed.
            self.model.revision += 1;
            change.phase = Phase::Reading { since: self.model.revision, error };
            self.refresh_due.insert(node.clone(), std::time::Instant::now());
        }
    }

    pub(super) fn checking_insert(&self, node: &str, sent: u64) -> bool {
        matches!(self.insert_changes.get(node).map(|c| &c.phase), Some(Phase::Reading { since, .. }) if sent >= *since)
    }

    pub(super) fn finish_insert_change(&mut self, node: &str, refreshed: bool) {
        let Some(Change { slot, chain, target, phase: Phase::Reading { error, .. } }) =
            self.insert_changes.remove(node) else { return };
        let confirmed = refreshed && self.native_chain_id(&slot).is_some_and(|id| id != chain)
            && match target {
                Target::RecordTap { pre, layout } => self.record_tap_layout(&slot, pre) == Some(layout),
                Target::Insert { title, .. } if title.is_empty() => self.vacant_insert(&slot),
                Target::Insert { replace_load, title } => {
                    self.owned_plugin_load(&slot).is_some_and(|id| Some(id) != replace_load.as_deref())
                        && self.value(&slot.effect_name()).and_then(Value::as_str) == Some(title.as_str())
                }
            };
        // Retirement can fail after commit. Keep the error AND the fresh tree.
        if let Some(message) = error.or_else(|| (!confirmed).then(|| "Insert result unknown (check the current chain)".into())) {
            self.insert_errors.insert(node.into(), message);
        }
        self.model.revision += 1;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{MockEngine, MockOptions, Options, Status, Tree};
    use serde_json::json;
    use std::time::{Duration, Instant};

    const INPUT: &str = "/devices/0/inputs/0";
    const EMPTY: &str = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
    const LOADED: &str = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
    const LOAD: &str = "cccccccccccccccccccccccccccccccc";

    fn tree(loaded: bool) -> Tree {
        let mut tree = Tree::new();
        tree.set_value("/NativePluginHosting", true.into());
        tree.set_value("/devices/0/DeviceOnline", true.into());
        tree.insert_node(&json!({
            "properties": {
                "Active": {"type":"bool", "value":true},
                "IOType": {"type":"string", "value":"Line"},
                "NativeChainId": {"type":"string", "readonly":true, "value":if loaded {LOADED} else {EMPTY}}
            },
            "children":{"effects":{"children":{"0":{"properties":{
                "EffectName":{"type":"string","value":if loaded {"Test EQ"} else {""}},
                "Status":{"type":"string","value":""},
                "EffectInstance":{"type":"pointer","value":if loaded {99} else {0}},
                "PluginLoadId":{"type":"string","readonly":true,"value":if loaded {LOAD} else {""}}
            }}}}}
        }), INPUT);
        tree
    }

    fn wait(mut ready: impl FnMut() -> bool) {
        let end = Instant::now() + Duration::from_secs(5);
        while !ready() {
            assert!(Instant::now() < end);
            std::thread::sleep(Duration::from_millis(5));
        }
    }

    fn live(withhold_echoes: bool) -> (MockEngine, Store, InsertPaths) {
        live_with_tree(tree(false), withhold_echoes)
    }

    fn live_with_tree(initial: Tree, withhold_echoes: bool) -> (MockEngine, Store, InsertPaths) {
        let server = MockEngine::start(initial, MockOptions { withhold_echoes, ..Default::default() }).unwrap();
        let mut store = Store::new();
        store.connect(server.endpoint(), Options {
            allow_writes: true, request_timeout: Duration::from_secs(1), ..Default::default()
        });
        wait(|| { store.drain(); store.status() == &Status::Live });
        let slot = store.topology().input(0).unwrap().insert(0).unwrap().clone();
        (server, store, slot)
    }

    const TAP: &str = "/devices/0/inputs/0/RecordPreEffects";
    const LAST: &str = "/devices/0/inputs/0/effects/3";
    const NEXT: &str = "dddddddddddddddddddddddddddddddd";

    fn tap_tree() -> Tree {
        let mut initial = tree(true);
        initial.set_value("/NativeRecordTapSupported", true.into());
        initial.set_value("/NativeChainSupported", true.into());
        initial.set_property(TAP, crate::Property::from_json(&json!({"type":"bool","value":true})));
        initial.set_value(&format!("{INPUT}/Stereo"), false.into());
        let first = &format!("{INPUT}/effects/0");
        initial.insert_node(&tree(false).node_json(first), &format!("{INPUT}/effects/1"));
        initial.insert_node(&initial.node_json(first), LAST);
        initial.set_value(&format!("{LAST}/PluginLoadId"), "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee".into());
        initial.set_value(&format!("{LAST}/EffectInstance"), 101.into());
        initial
    }

    #[test]
    fn tap_moves_a_sparse_chain_in_both_directions_and_shares_the_input_lock() {
        let mut initial = tap_tree();
        initial.set_value(&format!("{INPUT}/Stereo"), true.into());
        initial.set_value("/devices/0/inputs/1/Stereo", true.into());
        initial.set_value("/devices/0/inputs/1/Active", false.into());
        let (server, mut store, first) = live_with_tree(initial, false);
        let last = InsertPaths::from_slot(LAST);
        store.set_writes_enabled(true);
        for (i, chain, next, pre) in [(1, LOADED, NEXT, false), (2, NEXT, EMPTY, true)] {
            assert!(store.can_change_record_tap(&last, chain, pre));
            assert!(store.change_record_tap(&last, chain, pre));
            assert_eq!(store.value(TAP), Some(&Value::Bool(!pre)));
            assert!(store.insert_change_pending(&first));
            assert!(!store.change_insert(&first, chain, Some(LOAD), ""));
            assert!(!store.change_record_tap(&first, chain, pre));
            wait(|| server.raw_write_commands().len() == i);
            let request = &server.raw_write_commands()[i - 1];
            assert!(request.starts_with(&format!("set {TAP}/value?if_chain={chain}&func_id=")));
            assert!(request.ends_with(&format!(" {pre}")));
            let mut fresh = server.current_tree();
            fresh.set_value(&format!("{INPUT}/NativeChainId"), next.into());
            server.set_node(INPUT, &fresh.node_json(INPUT));
            wait(|| { store.drain(); !store.insert_change_pending(&first) });
            assert_eq!(store.insert_change_error(&first), None);
            assert_eq!(store.value(TAP), Some(&Value::Bool(pre)));
            assert_eq!(store.native_chain_id(&last), Some(next));
        }
        assert_eq!(server.raw_write_commands().len(), 2);
    }

    #[test]
    fn stock_extra_rows_may_be_vacant_but_never_hide_unknown_or_active_effects() {
        let mut tree = tap_tree();
        let base = format!("{INPUT}/effects/7");
        tree.set_value(&format!("{base}/EffectInstance"), 0.into());
        tree.set_value(&format!("{base}/EffectName"), "".into());
        tree.set_value(&format!("{base}/Status"), "".into());
        let (_server, mut store, slot) = live_with_tree(tree, false);
        store.set_writes_enabled(true);
        assert!(store.can_change_record_tap(&slot, LOADED, false));
        store.model.tree.set_value(&format!("{base}/Status"), "Loading".into());
        assert!(!store.can_change_record_tap(&slot, LOADED, false));
        store.model.tree.set_value(&format!("{base}/Status"), "".into());
        store.model.tree.set_value(&format!("{base}/EffectName"), "Test EQ".into());
        assert!(!store.can_change_record_tap(&slot, LOADED, false));
    }

    #[test]
    fn tap_requires_a_live_owned_slot_and_a_known_writable_destination() {
        let (server, mut store, slot) = live_with_tree(tap_tree(), false);
        assert!(!store.change_record_tap(&slot, LOADED, false));
        store.set_writes_enabled(true);
        assert!(store.can_change_record_tap(&slot, LOADED, false));
        assert!(!store.change_record_tap(&slot, EMPTY, false));
        assert!(!store.change_record_tap(&slot, LOADED, true));
        for path in ["effects/1", "effects/2", "preamps/0/effects/0"] {
            assert!(!store.change_record_tap(&InsertPaths::from_slot(format!("{INPUT}/{path}")), LOADED, false));
        }
        for metadata in [
            json!({"value":true, "readonly":true}), json!({"value":true, "enabled":false}),
            json!({"value":true, "type":"int"}), json!({"value":1}), json!({}),
        ] {
            store.model.tree.set_property(TAP, crate::Property::from_json(&metadata));
            assert!(!store.change_record_tap(&slot, LOADED, false));
        }
        store.model.tree.set_value(TAP, true.into());
        for (key, bad) in [
            ("/NativeRecordTapSupported".into(), false.into()), ("/NativeRecordTapSupported".into(), 1.into()),
            (format!("{INPUT}/Active"), false.into()), (format!("{LAST}/Status"), "Loading".into()),
            (format!("{LAST}/PluginLoadId"), "".into()), (format!("{LAST}/EffectInstance"), 0.into()),
        ] {
            let old = store.value(&key).unwrap().clone();
            store.model.tree.set_value(&key, bad);
            assert!(!store.change_record_tap(&slot, LOADED, false));
            store.model.tree.set_value(&key, old);
        }
        assert!(store.can_change_record_tap(&slot, LOADED, false));
        store.disconnect();
        assert!(!store.change_record_tap(&slot, LOADED, false));
        assert!(server.raw_write_commands().is_empty());
    }

    #[test]
    fn tap_requires_the_exact_bool_guard_and_path_in_the_receipt() {
        let (_server, mut store, slot) = live_with_tree(tap_tree(), false);
        store.set_writes_enabled(true);
        assert!(store.change_record_tap(&slot, LOADED, false));
        let change = &store.insert_changes[INPUT];
        let good = json!({"path":format!("{TAP}/value"),"parameters":{"if_chain":LOADED,"func_id":3},"data":false});
        assert!(change.acknowledged(INPUT, &crate::Message::from_json(good.clone()).unwrap()));
        for (key, value) in [
            ("path", json!(TAP)), ("parameters", json!({"if_chain":NEXT})),
            ("parameters", json!({"if_chain":LOADED,"if_plugin":LOAD})),
            ("data", json!(true)), ("data", json!(0)), ("data", json!("false")),
        ] {
            let mut msg = good.clone();
            msg[key] = value;
            assert!(!change.acknowledged(INPUT, &crate::Message::from_json(msg).unwrap()));
        }
    }

    #[test]
    fn a_tap_push_cannot_complete_a_partial_readback() {
        let (server, mut store, slot) = live_with_tree(tap_tree(), false);
        store.set_writes_enabled(true);
        assert!(store.change_record_tap(&slot, LOADED, false));
        wait(|| { store.poll_insert_changes(); store.checking_insert(INPUT, store.revision()) });
        let sent = store.revision();
        let mut partial = server.current_tree().node_json(INPUT);
        partial["properties"]["NativeChainId"]["value"] = json!(NEXT);
        partial["properties"].as_object_mut().unwrap().remove("RecordPreEffects");
        server.set_node(INPUT, &partial);
        store.apply([(TAP.into(), false.into())]);
        assert!(!store.apply_subtree(INPUT, sent, &partial));
        wait(|| { store.drain(); !store.insert_change_pending(&slot) });
        assert!(store.insert_change_error(&slot).is_some());
        assert_eq!(server.raw_write_commands().len(), 1);
    }

    #[test]
    fn tap_requires_a_new_revision_requested_mode_and_unchanged_layout_on_readback() {
        for (key, value) in [
            ("NativeChainId", LOADED.into()), ("RecordPreEffects", true.into()), ("RecordPreEffects", 0.into()),
            ("effects/0/PluginLoadId", EMPTY.into()), ("effects/3/EffectInstance", 102.into()),
            ("effects/3/EffectName", "Other".into()), ("IOType", "Mic".into()), ("Stereo", true.into()),
            ("effects/1", Value::Null), ("effects/2", Value::Null),
        ] {
            let (server, mut store, slot) = live_with_tree(tap_tree(), false);
            store.set_writes_enabled(true);
            assert!(store.change_record_tap(&slot, LOADED, false));
            wait(|| !server.raw_write_commands().is_empty());
            let mut next = server.current_tree();
            next.set_value(&format!("{INPUT}/NativeChainId"), NEXT.into());
            let path = format!("{INPUT}/{key}");
            if value == Value::Null {
                next.insert_node(&next.node_json(LAST), &path);
            } else {
                next.set_value(&path, value);
            }
            server.set_node(INPUT, &next.node_json(INPUT));
            wait(|| { store.drain(); !store.insert_change_pending(&slot) });
            assert!(store.insert_change_error(&slot).is_some(), "{key}");
            assert_eq!(server.raw_write_commands().len(), 1);
        }
    }

    #[test]
    fn guarded_add_and_remove_wait_for_a_fresh_input() {
        let (server, mut store, slot) = live(false);
        store.set_writes_enabled(false);
        assert!(!store.change_insert(&slot, EMPTY, None, "Test EQ"));
        store.set_writes_enabled(true);
        assert!(!store.change_insert(&slot, LOADED, None, "Test EQ"));
        assert!(!store.change_insert(&slot, EMPTY, None, ""));
        assert!(store.change_insert(&slot, EMPTY, None, "Test EQ"));
        assert!(!store.change_insert(&slot, EMPTY, None, "Test EQ"));
        assert_eq!(store.value(&slot.effect_name()), Some(&Value::from("")));
        wait(|| !server.raw_write_commands().is_empty());
        server.set_node(INPUT, &tree(true).node_json(INPUT));
        wait(|| { store.drain(); !store.insert_change_pending(&slot) });
        assert_eq!(store.insert_change_error(&slot), None);
        assert_eq!(store.native_chain_id(&slot), Some(LOADED));
        assert!(!store.change_insert(&slot, LOADED, None, "Test EQ"));
        assert!(!store.change_insert(&slot, LOADED, Some(EMPTY), ""));
        assert!(!store.change_insert(&slot, LOADED, Some(LOAD), "Test EQ"));
        assert!(store.change_insert(&slot, LOADED, Some(LOAD), ""));
        wait(|| server.raw_write_commands().len() == 2);
        server.set_node(INPUT, &tree(false).node_json(INPUT));
        wait(|| { store.drain(); !store.insert_change_pending(&slot) });
        assert_eq!(store.insert_change_error(&slot), None);
        assert_eq!(store.native_chain_id(&slot), Some(EMPTY));
        let writes = server.raw_write_commands();
        assert_eq!(writes.len(), 2);
        for (request, chain, name) in [(&writes[0], EMPTY, "Test EQ"), (&writes[1], LOADED, "")] {
            assert!(request.starts_with(&format!("set {INPUT}/effects/0/EffectName/value?if_chain={chain}&func_id=")));
            assert!(request.ends_with(&format!(" {}", json!(name))));
        }
    }

    #[test]
    fn replace_requires_explicit_support_and_current_chain_and_load() {
        let (server, mut store, slot) = live_with_tree(tree(true), false);
        store.set_writes_enabled(true);
        assert!(!store.change_insert(&slot, LOADED, Some(LOAD), "Test Comp"));
        store.apply([("/NativeReplacementSupported".into(), false.into())]);
        assert!(!store.change_insert(&slot, LOADED, Some(LOAD), "Test Comp"));
        store.apply([("/NativeReplacementSupported".into(), true.into())]);
        assert!(!store.change_insert(&slot, LOADED, Some(LOAD), "Test EQ"));
        assert!(!store.change_insert(&slot, LOADED, Some(EMPTY), "Test Comp"));
        assert!(!store.change_insert(&slot, EMPTY, Some(LOAD), "Test Comp"));
        assert!(!store.change_insert(&slot, LOADED, None, "Test Comp"));
        assert!(server.raw_write_commands().is_empty());
    }

    #[test]
    fn replace_requires_both_guards_in_the_acknowledgement() {
        for parameters in [
            json!({"if_chain":LOADED}),
            json!({"if_plugin":LOAD}),
            json!({"if_chain":EMPTY, "if_plugin":LOAD}),
            json!({"if_chain":LOADED, "if_plugin":EMPTY}),
        ] {
            let msg = crate::Message::from_json(json!({"path":INPUT, "parameters":parameters})).unwrap();
            assert!(!echoes_guards(&msg, LOADED, Some(LOAD)));
        }
    }

    #[test]
    fn replace_sends_one_dual_guarded_set_and_checks_new_chain_load_and_title() {
        const NEXT_CHAIN: &str = "dddddddddddddddddddddddddddddddd";
        const NEXT_LOAD: &str = "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee";
        for (chain, load, title, confirmed) in [
            (NEXT_CHAIN, NEXT_LOAD, "Test Comp", true),
            (LOADED, NEXT_LOAD, "Test Comp", false),
            (NEXT_CHAIN, LOAD, "Test Comp", false),
            (NEXT_CHAIN, NEXT_LOAD, "Other", false),
        ] {
            let mut initial = tree(true);
            initial.set_value("/NativeReplacementSupported", true.into());
            let (server, mut store, slot) = live_with_tree(initial, false);
            store.set_writes_enabled(true);
            assert!(store.change_insert(&slot, LOADED, Some(LOAD), "Test Comp"));
            assert!(!store.change_insert(&slot, LOADED, Some(LOAD), ""));
            wait(|| !server.raw_write_commands().is_empty());
            let mut next = tree(true);
            next.set_value(&format!("{INPUT}/NativeChainId"), chain.into());
            next.set_value(&slot.load_id(), load.into());
            next.set_value(&slot.effect_name(), title.into());
            server.set_node(INPUT, &next.node_json(INPUT));
            wait(|| { store.drain(); !store.insert_change_pending(&slot) });
            assert_eq!(store.insert_change_error(&slot).is_none(), confirmed);
            assert_eq!(store.owned_plugin_load(&slot), Some(load));
            let writes = server.raw_write_commands();
            assert_eq!(writes.len(), 1);
            assert!(writes[0].starts_with(&format!(
                "set {INPUT}/effects/0/EffectName/value?if_chain={LOADED}&if_plugin={LOAD}&func_id="
            )));
            assert!(writes[0].ends_with(r#" "Test Comp""#));
        }
    }

    #[test]
    fn a_new_chain_push_cannot_be_paired_with_the_previous_load() {
        let (server, mut store, slot) = live(false);
        store.set_writes_enabled(true);
        store.apply_subtree(INPUT, store.revision(), &tree(true).node_json(INPUT));
        assert!(store.can_change_insert(&slot, LOADED, Some(LOAD)));
        let new_chain = "dddddddddddddddddddddddddddddddd";
        let next = "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee";
        let key = format!("{INPUT}/NativeChainId");
        let mut newer = tree(true);
        newer.set_value(&key, new_chain.into());
        newer.set_value(&slot.load_id(), next.into());
        server.set_node(INPUT, &newer.node_json(INPUT));
        store.apply([(key, new_chain.into())]);
        assert!(!store.can_change_insert(&slot, new_chain, Some(LOAD)));
        assert!(!store.change_insert(&slot, new_chain, Some(LOAD), ""));
        wait(|| { store.drain(); store.can_change_insert(&slot, new_chain, Some(next)) });
        assert!(!store.can_change_insert(&slot, new_chain, Some(LOAD)));
        assert!(server.raw_write_commands().is_empty());
    }

    #[test]
    fn deferred_readback_keeps_the_input_pending_and_never_resends() {
        let (server, mut store, slot) = live(false);
        store.set_writes_enabled(true);
        assert!(store.change_insert(&slot, EMPTY, None, "Test EQ"));
        wait(|| { store.poll_insert_changes(); store.checking_insert(INPUT, store.revision()) });
        // The reply to this GET predates a structural push. Only the
        // replacement GET can confirm the result.
        store.poll_refresh(Instant::now());
        assert!(store.refresh_inflight.iter().any(|(node, _, _)| node == INPUT));
        let after = store.revision();
        server.set_node(INPUT, &tree(true).node_json(INPUT));
        store.apply([(slot.status(), "Loading".into())]);
        wait(|| {
            store.poll_refresh(Instant::now());
            !store.refresh_inflight.iter().any(|(node, sent, _)| node == INPUT && *sent <= after)
        });
        assert!(store.insert_change_pending(&slot));
        wait(|| { store.drain(); !store.insert_change_pending(&slot) });
        assert_eq!(store.insert_change_error(&slot), None);
        assert_eq!(store.native_chain_id(&slot), Some(LOADED));
        assert_eq!(server.raw_write_commands().len(), 1);
    }

    #[test]
    fn refusal_keeps_the_authoritative_state_and_detail() {
        let (server, mut store, slot) = live(false);
        store.set_writes_enabled(true);
        server.refuse(&slot.effect_name(), "Test EQ");
        assert!(store.change_insert(&slot, EMPTY, None, "Test EQ"));
        wait(|| !server.raw_write_commands().is_empty());
        // A post-commit retirement error can coexist with a new load.
        server.set_node(INPUT, &tree(true).node_json(INPUT));
        wait(|| { store.drain(); !store.insert_change_pending(&slot) });
        assert_eq!(store.insert_change_error(&slot), Some("Unable to set value."));
        assert_eq!(store.native_chain_id(&slot), Some(LOADED));
        assert_eq!(server.raw_write_commands().len(), 1);
    }

    #[test]
    fn echoed_name_without_chain_or_instance_is_unconfirmed() {
        let (server, mut store, slot) = live(false);
        store.set_writes_enabled(true);
        assert!(store.change_insert(&slot, EMPTY, None, "Test EQ"));
        wait(|| { store.drain(); !store.insert_change_pending(&slot) });
        assert!(store.insert_change_error(&slot).unwrap().contains("unknown"));
        assert!(!store.can_change_insert(&slot, EMPTY, Some(LOAD)));
        assert_eq!(server.raw_write_commands().len(), 1);
    }

    #[test]
    fn missing_ack_is_unknown_even_if_readback_shows_a_new_load() {
        let (server, mut store, slot) = live(true);
        store.set_writes_enabled(true);
        assert!(store.change_insert(&slot, EMPTY, None, "Test EQ"));
        wait(|| !server.raw_write_commands().is_empty());
        server.set_node(INPUT, &tree(true).node_json(INPUT));
        wait(|| { store.drain(); !store.insert_change_pending(&slot) });
        assert!(store.insert_change_error(&slot).unwrap().contains("timed out"));
        assert_eq!(store.native_chain_id(&slot), Some(LOADED));
        assert_eq!(server.raw_write_commands().len(), 1);
        store.disconnect();
        assert_eq!(store.insert_change_error(&slot), None);
        assert!(!store.can_change_insert(&slot, LOADED, Some(LOAD)));
    }
}
