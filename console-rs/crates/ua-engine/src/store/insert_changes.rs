//! One guarded, discrete SET per input. Only a recursive input GET dispatched
//! after the reply can confirm the result. A timeout never queues another SET.

use super::{InsertPaths, Json, PendingReply, Store, Value};
use crate::connection::valid_plugin_load_id;
use crate::error::Error;

pub(super) struct Change {
    slot: InsertPaths,
    chain: String,
    replace_load: Option<String>,
    title: String,
    phase: Phase,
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
        if strip.insert(slot.index) != Some(slot) {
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

    /// Includes the interval between a SET reply and its authoritative readback.
    pub fn insert_change_pending(&self, slot: &InsertPaths) -> bool {
        input(slot).is_some_and(|node| self.insert_changes.contains_key(node))
    }

    /// Last refusal or unknown result on this input, cleared on the next request or disconnect.
    pub fn insert_change_error(&self, slot: &InsertPaths) -> Option<&str> {
        self.insert_errors.get(input(slot)?).map(String::as_str)
    }

    /// None requires an explicitly vacant slot. Some requires the same owned load.
    pub fn can_change_insert(&self, slot: &InsertPaths, chain: &str, expected_load: Option<&str>) -> bool {
        self.writer.writes_enabled && self.connection().is_some_and(|h| h.allows_writes())
            && !self.insert_change_pending(slot)
            && self.native_chain_id(slot) == Some(chain)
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
        let (Some(handle), Some(node)) = (self.connection(), input(slot)) else { return false };
        match handle.request_insert_change(self.generation, &slot.effect_name(), chain, replace_load, title) {
            Ok(reply) => {
                self.insert_errors.remove(node);
                self.insert_changes.insert(node.into(), Change {
                    slot: slot.clone(), chain: chain.into(), replace_load: replace_load.map(str::to_owned),
                    title: title.into(), phase: Phase::Sending(reply),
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
                Ok(msg) if msg.path == format!("{}/value", change.slot.effect_name())
                    && echoes_guards(&msg, &change.chain, change.replace_load.as_deref())
                    && msg.data.as_ref().and_then(Json::as_str) == Some(change.title.as_str()) => None,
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
        let Some(Change { slot, chain, replace_load, title, phase: Phase::Reading { error, .. } }) =
            self.insert_changes.remove(node) else { return };
        let confirmed = refreshed && self.native_chain_id(&slot).is_some_and(|id| id != chain)
            && if title.is_empty() {
                self.vacant_insert(&slot)
            } else {
                self.owned_plugin_load(&slot).is_some_and(|id| Some(id) != replace_load.as_deref())
                    && self.value(&slot.effect_name()).and_then(Value::as_str) == Some(title.as_str())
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
