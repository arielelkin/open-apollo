//! Insert operations as Console 1.3.1 sends them (`Rack_Inserts` slot menu 0x18143c320,
//! `MxClnt_PlugInClipboard` 0x181703480 / 0x18170d9b0, `MoveInsert` client 0x180a97b70,
//! `Rack_Overview_Preamp::HandleButtonPopup` 0x1815215c0; engine commands in
//! `protocol/v131/MAP.md`):
//!
//! | UI | Wire |
//! |---|---|
//! | browser double click, assign mode, drop of a browser row | `set <slot>/EffectName/value "<name>"`, no undo bracket and no query (1.2.x traces; the engine records `AssignInsert` itself) |
//! | slot menu Remove, REMOVE modifier | bracketed `set <slot>/EffectName/value ""` (traces) |
//! | slot menu Copy, COPY modifier on a loaded slot | `post /CopyInsert {"effectPath": <slot>}`; the client keeps the name for `Paste "<name>"` |
//! | slot menu Paste, COPY modifier on an empty slot | `post /PasteInsert {"effectPaths": [<slot>]}` (`CMxPasteInsertAction`, undoable) |
//! | preamp menu Unison Copy / Paste Settings | `post /PluginBarCopySettings` / `/PluginBarPasteSettings {"effectPath": <unison>}`; Paste enabled by the effect's `CanPastePluginBarSettings` |
//! | drag a loaded insert onto a slot | `post /MoveInsert {"copy": <bool>, "srcPath", "dstPath"}` (`CMxMoveInsertAction`, undoable) |
//!
//! On an engine advertising NativeChainId, physical input Add and Remove instead
//! use Store's guarded request and input readback. Explicit replacement remains separate.
//!
//! Console never sends `ShuffleInserts`, `MoveChannel`, `CopyChannel` or `PasteChannel` from its
//! mixer (Rack.dll has no Console caller for them).

use std::time::Instant;

use rack::input::{Control, ControlId};
use rack::model::{PluginBadge, PluginEntry};
use ua_engine::{InputStrip, InsertPaths, Json, Value};

use crate::{EngineMixer, UNISON_SLOT};

fn native_input_root(slot: &str) -> Option<&str> {
    let (input, _) = slot.rsplit_once("/effects/")?;
    Some(input.strip_suffix("/preamps/0").unwrap_or(input))
}

pub(crate) struct InsertGrant {
    pub key: String,
    chain: String,
    load: Option<String>,
}

impl EngineMixer {
    // The full engine can set the initial recording policy before there
    // are inserts. A live ordinary chain needs the owner's transaction.
    pub(crate) fn has_hosted_tap(&self, strip: &InputStrip) -> bool {
        strip.device == 0 && self.store.tree().has_property("/NativeRecordTapSupported")
            && !self.store.insert_chain_vacant(strip)
    }

    fn record_target<'a>(&'a self, strip: &'a InputStrip) -> Option<(&'a InsertPaths, &'a str, bool)> {
        if self.panel_locked() || !strip.enabled_by_user || !self.has_hosted_tap(strip) { return None; }
        let slot = strip.inserts.iter().find(|s| self.str_at(&s.effect_name()).is_some_and(|t| !t.is_empty()))?;
        let chain = self.store.native_chain_id(slot)?;
        let pre = !self.bool_at(&strip.record_pre_effects())?;
        self.store.can_change_record_tap(slot, chain, pre).then_some((slot, chain, pre))
    }

    /// One absolute MON/REC choice shared by both layouts. The leader, physical
    /// card and prior policy are bound before the user presses the switch.
    pub(crate) fn record_tap_key(&self, strip: &InputStrip, input: usize) -> Option<(bool, String)> {
        let (slot, chain, pre) = self.record_target(strip)?;
        let mode = if pre { "MON" } else { "REC" };
        let key = format!("tap {input} {} {} {} {chain} {mode:?}", slot.base,
            self.store.connection()?.generation(), self.store.tree_revision());
        Some((pre, key))
    }

    pub(crate) fn change_record_tap(&mut self, base: &str, input: usize, key: &str) -> bool {
        let stale = "Recording mode or inserts changed. Check the current chain.";
        let Some(strip) = self.input(base) else { return false };
        if self.record_tap_key(strip, input).is_none_or(|(_, current)| current != key) {
            self.refuse_insert(stale);
            return false;
        }
        let Some((slot, chain, pre)) = self.record_target(strip) else { return false };
        let (slot, chain) = (slot.clone(), chain.to_owned());
        if self.store.change_record_tap(&slot, &chain, pre) {
            self.native_load_notice = None;
            self.pending_inserts.push(slot);
            true
        } else {
            self.refuse_insert(self.store.insert_change_error(&slot).unwrap_or(stale).to_owned());
            false
        }
    }

    pub fn surface_record_key(&self, input: usize) -> Option<(bool, String)> {
        if !self.surface_live() { return None; }
        let card = self.physical_preamps(self.surface_device()?).find(|card| card.index == input)?;
        self.record_tap_key(card.strip, input)
    }

    pub fn surface_change_record_tap(&mut self, input: usize, key: &str) -> bool {
        self.pump();
        let Some(device) = self.surface_device().filter(|_| self.surface_live()) else { return false };
        let Some(card) = self.physical_preamps(device).find(|card| card.index == input) else { return false };
        self.change_record_tap(&card.strip.base.clone(), input, key)
    }

    /// The catalogue's `/plugins/P/Unison` for the entry named `name`.
    pub(crate) fn surface_plugin_is_unison(&self, name: &str) -> Option<bool> {
        self.store
            .tree()
            .indices("/plugins")
            .into_iter()
            .find(|p| self.str_at(&format!("/plugins/{p}/Name")) == Some(name))
            .and_then(|p| self.bool_at(&format!("/plugins/{p}/Unison")))
    }

    // NativeChainId is the optional guarded-edit extension. An empty, malformed or
    // missing grant on one input must not downgrade that host to a legacy SET.
    pub(crate) fn guarded_insert(&self, slot: &InsertPaths) -> bool {
        let Some((strip, _)) = slot.base.rsplit_once("/effects/") else { return false };
        self.input(strip).is_some_and(|s| s.device == 0) && self.has_insert_guards()
    }

    pub(crate) fn has_insert_guards(&self) -> bool {
        self.store.topology_for_device(0).is_some_and(|device| device.all_inputs.iter()
            .any(|input| self.store.tree().has_property(&format!("/devices/0/inputs/{}/NativeChainId", input.index))))
    }

    pub(crate) fn insert_grant(&self, slot: &InsertPaths) -> Result<InsertGrant, &'static str> {
        let store = &self.store;
        if store.insert_change_pending(slot) {
            return Err("An insert change is pending on this input.");
        }
        let unavailable = "Insert is read-only or unverified. Check the input and hosting status.";
        let (strip, _) = slot.base.rsplit_once("/effects/").ok_or(unavailable)?;
        let input = self.input(strip).ok_or(unavailable)?;
        let chain = store.native_chain_id(slot).ok_or(unavailable)?;
        let policy = input.record_pre_effects();
        let Some(Value::Bool(mon)) = store.value(&policy) else {
            return Err("Input recording policy is unverified.");
        };
        let name = self.str_at(&slot.effect_name()).ok_or(unavailable)?;
        let load = if name.is_empty() { None } else { Some(self.str_at(&slot.load_id()).ok_or(unavailable)?) };
        if !input.enabled_by_user || slot.index >= 4
            || store.value(&input.stereo()) != Some(&Value::Bool(input.right_index.is_some()))
            || (input.right_index.is_some() && input.index % 2 != 0)
            || !store.can_change_insert(slot, chain, load)
        {
            return Err(unavailable);
        }
        // This is an equality token only. Resolve the actual chain and owned load
        // again after draining pushes, including same-name, same-instance swaps.
        let revision = ["/NativePluginHosting", "/devices/0/DeviceOnline", &input.active(),
            &input.stereo(), &policy, &slot.status(), &slot.effect_name(), &slot.load_id(),
            &slot.effect_instance(), &format!("{strip}/NativeChainId")]
            .into_iter().map(|p| store.path_revision(p)).max().unwrap_or(0);
        let key = format!("{} {} {} {revision} {mon} {chain} {load:?} {name:?} {:?}",
            slot.base, store.connection().ok_or(unavailable)?.generation(), store.tree_revision(),
            store.value(&slot.effect_instance()));
        Ok(InsertGrant { key, chain: chain.into(), load: load.map(str::to_owned) })
    }

    pub(crate) fn refuse_insert(&mut self, message: impl Into<String>) {
        self.native_load_notice = Some((message.into(), Instant::now()));
    }

    pub(crate) fn poll_artwork_inserts(&mut self) {
        self.pending_inserts.retain(|slot| {
            if self.store.insert_change_pending(slot) { return true; }
            if let Some(error) = self.store.insert_change_error(slot) {
                self.native_load_notice = Some((error.into(), Instant::now()));
            }
            false
        });
    }

    /// Menu and modifier removals and browser assignments share the same target check.
    pub(crate) fn assign_insert(&mut self, id: &ControlId, name: &str) {
        let (k, key) = match &id.control {
            Control::BoundInsert(k, key) | Control::BoundInsertRemove(k, key) => (*k, Some(key.as_ref())),
            Control::Insert(k) | Control::InsertRemove(k) => (*k, None),
            _ => return,
        };
        if key.is_some() { self.pump(); }
        let stale = "Insert changed. Select the slot again.";
        let target = ControlId { strip: id.strip.clone(), control: Control::Insert(k) };
        let Some(slot) = self.insert_slot(&target) else {
            if key.is_some() { self.refuse_insert(stale); }
            return;
        };
        let grant = if key.is_some() || self.guarded_insert(&slot) {
            match self.insert_grant(&slot) {
                Ok(grant) if key == Some(grant.key.as_str()) => Some(grant),
                Ok(_) => return self.refuse_insert(stale),
                Err(message) => return self.refuse_insert(message),
            }
        } else { None };
        if let Some(reason) = self.native_assignment_refusal(&slot, name) {
            return self.refuse_insert(reason);
        }
        self.native_load_notice = None;
        self.store.clear_error();
        if let Some(grant) = grant {
            if name.is_empty() && !matches!(id.control, Control::BoundInsertRemove(..)) {
                return self.refuse_insert("Choose Remove to clear this insert.");
            }
            // Replace also names the exact previous load. A refused operation
            // cannot fall through to the legacy, optimistic assignment below.
            if self.store.change_insert(&slot, &grant.chain, grant.load.as_deref(), name) {
                self.pending_inserts.push(slot);
            } else {
                let reason = self.store.insert_change_error(&slot).unwrap_or(stale).to_owned();
                self.refuse_insert(reason);
            }
            return;
        }
        if name.is_empty() && matches!(id.control, Control::InsertRemove(_)) {
            if self.str_at(&slot.effect_name()).is_some_and(|s| !s.is_empty()) {
                self.store.commit(&slot.effect_name(), String::new());
            }
        } else {
            self.store.set_now(&slot.effect_name(), name.to_owned());
        }
    }

    /// An advertised native host is a restricted loader, not the entire licensed catalogue.
    /// Older engines omit this extension and retain their original assignment behavior.
    pub(crate) fn native_assignment_refusal(&self, slot: &InsertPaths, name: &str) -> Option<String> {
        // Hosting off with the daemon's reason (open-apollo: the DSPs have not cold-started, a
        // quarantine): every load would be refused, so say why at once.
        if !name.is_empty() && self.bool_at("/NativePluginHosting") == Some(false) {
            if let Some(reason) = self.str_at("/NativePluginHostingReason").filter(|r| !r.is_empty()) {
                return Some(reason.to_owned());
            }
        }
        if name.is_empty() || self.bool_at("/NativePluginHosting") != Some(true) {
            return None;
        }
        if self.guarded_insert(slot) {
            let mut plugins = self.indexed_catalog().filter(|(_, entry)| entry.name == name);
            let Some((p, entry)) = plugins.next() else { return Some("Unknown plug-in".into()) };
            if name.trim().is_empty() || name.contains(char::is_control) || plugins.next().is_some() {
                return Some("Ambiguous name".into());
            }
            if entry.hidden {
                return Some("Plug-in is no longer available in the browser.".into());
            }
            let stereo = native_input_root(&slot.base).and_then(|path| self.catalog_flag(&format!("{path}/Stereo")));
            return self.title_refusal(&format!("/plugins/{p}"), &entry, &slot.base, stereo)
                .map(str::to_owned).or_else(|| self.guarded_capacity_refusal(slot));
        }
        let plugin = self.store.tree().indices("/plugins").into_iter()
            .find(|p| self.str_at(&format!("/plugins/{p}/Name")) == Some(name));
        let Some(p) = plugin else { return Some("No native DSP loader for this plug-in.".into()) };
        let base = format!("/plugins/{p}");
        if self.bool_at(&format!("{base}/NativeLoadSupported")) != Some(true) {
            return Some("No native DSP loader for this plug-in.".into());
        }
        let mono = self.str_at(&format!("{base}/NativeMonoSlots"));
        let stereo = self.str_at(&format!("{base}/NativeStereoSlots"));
        let layout_advertised = mono.is_some() || stereo.is_some();
        let input = native_input_root(&slot.base);
        let linked = input.is_some_and(|path| self.bool_at(&format!("{path}/Stereo")) == Some(true));
        if layout_advertised && linked && input.and_then(|path| path.rsplit('/').next())
            .and_then(|n| n.parse::<u32>().ok()).is_some_and(|n| n % 2 == 1)
        {
            return Some("Assign the stereo insert to the first channel of the linked pair.".into());
        }
        let slots = if layout_advertised {
            if linked { stereo.unwrap_or("") } else { mono.unwrap_or("") }
        } else {
            self.str_at(&format!("{base}/NativeLoadSlots")).unwrap_or("")
        };
        let here = |list: &str| list.split(',').any(|s| s == slot.base);
        if !here(slots) {
            return Some(if layout_advertised {
                // The bundle's other layout: link or unlink the input, or pick another bundle.
                let (want, other, other_slots, verb) = if linked {
                    ("stereo", "mono", mono.unwrap_or(""), "unlink")
                } else {
                    ("mono", "stereo", stereo.unwrap_or(""), "link")
                };
                if slots.is_empty() && !other_slots.is_empty() {
                    format!("{name}: {other} only — {verb} the input or use a {want} bundle.")
                } else if here(other_slots) {
                    format!("{name}: no native {want} loader on this input — {verb} it to load the {other} bundle.")
                } else {
                    format!("{name}: no native {want} loader for this slot.")
                }
            } else {
                self.str_at(&format!("{base}/NativeLoadHint")).unwrap_or("This slot is not supported by the native loader.").into()
            });
        }
        self.native_capacity_refusal(slot, self.store.value(&format!("{base}/NativeSampleRate")))
    }

    pub(crate) fn title_revision(&self, base: &str) -> u64 {
        ["Name", "NativeLoadSupported", "NativeLoadSlots", "NativeMonoSlots",
            "NativeStereoSlots", "NativeSampleRate", "Authorized", "Demoing"]
            .into_iter().map(|field| self.store.path_revision(&format!("{base}/{field}"))).max().unwrap_or(0)
    }

    // The title map and host limits are global. surface_value deliberately
    // accepts only paths under the selected device, so keep its scope intact
    // and read these fields strictly after surface_inserts resolved the target.
    fn catalog_flag(&self, path: &str) -> Option<bool> {
        let Value::Bool(v) = self.store.value(path)? else { return None };
        Some(*v)
    }

    fn catalog_quantity(&self, path: &str) -> Option<f64> {
        let Value::Number(v) = self.store.value(path)? else { return None };
        (v.is_finite() && *v > 0. && v.fract() == 0.).then_some(*v)
    }

    pub(crate) fn title_refusal(&self, base: &str, entry: &PluginEntry, slot: &str, stereo: Option<bool>) -> Option<&'static str> {
        let flag = |k| self.catalog_flag(&format!("{base}/{k}"));
        match flag("NativeLoadSupported") {
            Some(false) => return Some("No native loader"),
            None => return Some("Loader unknown"),
            _ => {}
        }
        let (field, reason) = match stereo {
            Some(true) if self.catalog_flag("/NativeMonoOnly") == Some(true) => return Some("Mono host only"),
            Some(true) => ("NativeStereoSlots", "No stereo map here"),
            Some(false) => ("NativeMonoSlots", "No mono map here"),
            None => return Some("Layout unknown"),
        };
        let Some(paths) = self.str_at(&format!("{base}/{field}")) else { return Some("Map unknown") };
        if !paths.split(',').any(|p| p == slot) { return Some(reason); }
        if self.str_at(&format!("{base}/NativeLoadSlots"))
            .is_some_and(|paths| !paths.split(',').any(|p| p == slot)) {
            return Some("No loader map here");
        }
        match (self.catalog_quantity(&format!("{base}/NativeSampleRate")), self.catalog_quantity("/SampleRate")) {
            (Some(rate), Some(actual)) => {
                if rate != actual { return Some("Rate mismatch"); }
            }
            _ => return Some("Rate unknown"),
        }
        if flag("Authorized") != Some(true) && flag("Demoing") != Some(true) {
            return Some(match (flag("Authorized"), entry.badge) {
                (Some(false), Some(PluginBadge::Activate)) => "Activation needed",
                (Some(false), Some(PluginBadge::Disabled)) => "Disabled",
                (Some(false), Some(PluginBadge::Demo)) => "Demo inactive",
                (Some(false), _) if self.str_at(&format!("{base}/Status")) != Some("") => "Not authorised",
                _ => "Licence unknown",
            });
        }
        None
    }

    /// Both layouts require confirmed capacity before loading. Removal remains independent.
    pub(crate) fn guarded_capacity_refusal(&self, slot: &InsertPaths) -> Option<String> {
        if self.catalog_quantity("/NativeMaxInstances").is_none() || self.catalog_quantity("/NativeMaxInserts").is_none_or(|n| n > 4.)
            || self.catalog_flag("/NativeChainSupported").is_none() {
            return Some("Capacity unknown".into());
        }
        self.native_capacity_refusal(slot, None)
    }

    // Capacity depends on the chain, not the title. The panel checks each
    // advertised rate separately and scans the occupied paths once per menu.
    fn native_capacity_refusal(&self, slot: &InsertPaths, required: Option<&Value>) -> Option<String> {
        let input = native_input_root(&slot.base);
        let chain_limit = self.store.value("/NativeMaxInserts").and_then(|v| v.as_i64())
            .filter(|n| (1..=4).contains(n));
        let chain_flag = self.bool_at("/NativeChainSupported");
        let chains = chain_flag == Some(true) && chain_limit.is_some();
        if chain_flag.is_some() || self.store.value("/NativeMaxInserts").is_some() {
            let limit = if chains { chain_limit.unwrap() as usize } else { 1 };
            if slot.index >= limit {
                return Some(format!("The native loader supports {limit} {} per input chain.", if limit == 1 { "insert" } else { "inserts" }));
            }
        }
        if required.is_some() && required != self.store.value("/SampleRate") {
            return Some("Sample rate differs from the native loader; restart with the supported rate.".into());
        }
        let maximum = self.store.value("/NativeMaxInstances").and_then(|v| v.as_i64())
            .filter(|n| *n > 0).unwrap_or(1) as usize;
        let replacement = self.bool_at("/NativeReplacementSupported") == Some(true);
        // A slot appears in several catalogue entries; count each occupied path once.
        let mut occupied = std::collections::BTreeSet::new();
        for p in self.store.tree().indices("/plugins") {
            for field in ["NativeLoadSlots", "NativeMonoSlots", "NativeStereoSlots"] {
                let paths = self.str_at(&format!("/plugins/{p}/{field}")).unwrap_or("");
                for path in paths.split(',').filter(|p| !p.is_empty()) {
                    if self.str_at(&format!("{path}/EffectName")).is_some_and(|n| !n.is_empty()) {
                        occupied.insert(path.to_owned());
                    }
                }
            }
        }
        if !replacement && occupied.contains(&slot.base) {
            return Some("Remove the current native insert before loading another.".into());
        }
        let channels = self.native_slot_channels(&slot.base);
        for path in occupied.iter().filter(|path| **path != slot.base) {
            let same_chain = chains && native_input_root(path) == input;
            if !same_chain && self.native_slot_channels(path).iter().any(|channel| channels.contains(channel)) {
                return Some("Another native insert already uses this input or linked pair.".into());
            }
        }
        // A chain hosts several logical effects but consumes one physical instance.
        // Keep the historical slot count until both chain capabilities are advertised.
        let owner = |path: &str| -> String {
            if chains { native_input_root(path).unwrap_or(path).into() }
            else { path.into() }
        };
        let owners: std::collections::BTreeSet<_> = occupied.iter().map(|path| owner(path)).collect();
        let other_instances = owners.len() - usize::from(owners.contains(&owner(&slot.base)));
        if other_instances >= maximum {
            return Some(if chains {
                format!("The native loader supports {maximum} simultaneous input {}; remove one before loading another.", if maximum == 1 { "chain" } else { "chains" })
            } else if maximum == 1 {
                "Remove the current native insert before loading another.".into()
            } else {
                format!("The native loader supports {maximum} simultaneous inserts; remove one before loading another.")
            });
        }
        None
    }

    /// Physical channels owned by a currently advertised input-slot layout.
    fn native_slot_channels(&self, slot: &str) -> Vec<String> {
        let Some(input) = native_input_root(slot) else { return vec![slot.into()] };
        let Some((bank, index)) = input.rsplit_once('/') else { return vec![input.into()] };
        let Ok(index) = index.parse::<u32>() else { return vec![input.into()] };
        if self.bool_at(&format!("{input}/Stereo")) == Some(true) {
            let first = index & !1;
            vec![format!("{bank}/{first}"), format!("{bank}/{}", first + 1)]
        } else {
            vec![input.into()]
        }
    }

    /// Slot Copy: the engine keeps the plug-in and its settings; we keep its name.
    pub(crate) fn copy_insert(&mut self, slot: &InsertPaths, name: String) {
        let args: Json = [("effectPath", Json::String(slot.base.clone()))].into_iter().collect();
        self.store.post("/CopyInsert", Some(&args));
        self.clipboard = Some(name);
    }

    /// Whether the copied plug-in can be pasted into `slot_index` (`MxClnt_PlugInClipboard`
    /// 0x181702160): something was copied, and a Unison slot only takes Unison plug-ins.
    pub(crate) fn can_paste(&self, slot_index: u8) -> bool {
        match &self.clipboard {
            None => false,
            Some(name) => slot_index != UNISON_SLOT || self.surface_plugin_is_unison(name) != Some(false),
        }
    }

    /// Slot Paste: `post /PasteInsert {"effectPaths": [slot]}`.
    pub(crate) fn paste_insert(&mut self, slot: &InsertPaths, slot_index: u8) {
        if !self.can_paste(slot_index) {
            return;
        }
        let args: Json = [("effectPaths", Json::Array(vec![Json::String(slot.base.clone())]))].into_iter().collect();
        self.store.post("/PasteInsert", Some(&args));
    }

    /// Unison Copy / Paste Settings (the plug-in bar's settings clipboard, engine-side).
    pub(crate) fn plugin_bar_settings(&mut self, slot: &InsertPaths, paste: bool) {
        let args: Json = [("effectPath", Json::String(slot.base.clone()))].into_iter().collect();
        self.store.post(if paste { "/PluginBarPasteSettings" } else { "/PluginBarCopySettings" }, Some(&args));
    }

    /// Drag of a loaded insert onto another slot.
    pub(crate) fn move_insert(&mut self, src: &InsertPaths, dst: &InsertPaths, copy: bool) {
        if src.base == dst.base {
            return;
        }
        // A refusal shown now is this move's (the slot's drop notice reads it).
        self.native_load_notice = None;
        self.store.clear_error();
        let args: Json = [("copy", Json::Bool(copy)), ("dstPath", Json::String(dst.base.clone())), ("srcPath", Json::String(src.base.clone()))].into_iter().collect();
        self.store.post("/MoveInsert", Some(&args));
    }

    /// `Control::InsertMove` / `Control::PresetDrop` taps from `rack::dnd`.
    pub(crate) fn apply_drop(&mut self, id: &ControlId) -> bool {
        match &id.control {
            Control::InsertMove { slot, from, from_slot, copy } => {
                let src = self.insert_slot(&ControlId { strip: from.clone(), control: Control::Insert(*from_slot) });
                let dst = self.insert_slot(&ControlId { strip: id.strip.clone(), control: Control::Insert(*slot) });
                if let (Some(s), Some(d)) = (src, dst) {
                    self.move_insert(&s, &d, *copy);
                }
                true
            }
            // A channel preset dropped on a strip loads there, as a tap in a targeted PRESETS
            // tab does: `set <strip>/Preset/value "[folder/]name"`.
            Control::PresetDrop(path) => {
                let load = ControlId { strip: id.strip.clone(), control: Control::Preset(rack::presets::PresetScope::Channel) };
                self.preset_set_text(&load, path);
                true
            }
            _ => false,
        }
    }
}
