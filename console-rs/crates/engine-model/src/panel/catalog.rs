//! Ordinary panel catalogue and guarded edits on the shared mixer.
use rack::{Control, ControlId, model::{PluginBadge, PluginEntry}};
use ua_engine::{ConnectionState, Value};

use super::{EngineMixer, SurfaceInsert};

pub struct SurfacePlugin {
    pub index: usize,
    pub entry: PluginEntry,
    /// None means the advertised constraints match. Admission belongs to the host.
    pub refusal: Option<String>,
    /// Opaque identity for this exact Add action, absent on a read-only host.
    pub add_key: Option<String>,
}

impl EngineMixer {
    /// Browsing here describes an Add to an empty slot. An occupied slot
    /// never becomes an implicit replacement, even on a host supporting it.
    pub fn surface_insert_catalog(&self, input: usize, index: usize) -> Vec<SurfacePlugin> {
        let Some(fx) = self.surface_inserts(input).into_iter().find(|f| f.slot.index == index)
            .filter(|f| f.hosting.is_some()) else { return vec![] };
        let Some((strip, _)) = fx.slot.base.rsplit_once("/effects/") else { return vec![] };
        let stereo = self.surface_flag(&format!("{strip}/Stereo"));
        let unavailable = self.slot_refusal(fx, strip, stereo);
        let target = if unavailable.is_none() { self.change_target(input, fx, None) } else { None };
        // Keep single-layout entries, even if hidden in the artwork browser.
        // EffectName cannot disambiguate duplicate engine catalogue names.
        let catalog: Vec<_> = self.indexed_catalog().collect();
        let mut counts = std::collections::HashMap::new();
        for (_, entry) in &catalog {
            *counts.entry(entry.name.clone()).or_insert(0usize) += 1;
        }
        catalog.into_iter().map(|(p, entry)| {
            let base = format!("/plugins/{p}");
            let refusal = if entry.name.trim().is_empty() || entry.name.contains(char::is_control) || counts[entry.name.as_str()] != 1 {
                Some("Ambiguous name")
            } else {
                self.title_refusal(&base, &entry, &fx.slot.base, stereo)
            };
            let refusal = refusal.map(str::to_owned).or_else(|| unavailable.clone());
            let add_key = target.as_ref().filter(|_| refusal.is_none()).map(|key| {
                let revision = ["Name", "NativeLoadSupported", "NativeLoadSlots", "NativeMonoSlots",
                    "NativeStereoSlots", "NativeSampleRate", "Authorized", "Demoing"]
                    .into_iter().map(|field| self.store.path_revision(&format!("{base}/{field}"))).max().unwrap_or(0);
                format!("add {key} {p} {revision} {:?}", entry.name)
            });
            SurfacePlugin { index: p, entry, refusal, add_key }
        }).collect()
    }

    // A hit carries the physical card as well as its current linked leader.
    // Reconstruct it from live state on dispatch. Never parse a title or a
    // load out of the hit, or fall back to the artwork browser's plain SET.
    fn change_target(&self, input: usize, fx: SurfaceInsert<'_>, load: Option<&str>) -> Option<String> {
        let strip = fx.slot.base.rsplit_once("/effects/")?.0;
        let stereo = self.surface_flag(&format!("{strip}/Stereo"))?;
        let mon = fx.record_pre_effects?;
        let chain = self.store.native_chain_id(fx.slot)?;
        let device = self.surface_device()?;
        if self.target_refusal(fx, strip, Some(stereo)).is_some()
            || !self.store.can_change_insert(fx.slot, chain, load)
        { return None; }
        let revision = ["Active", "Stereo", "RecordPreEffects", "NativeChainId"]
            .into_iter().map(|field| self.store.path_revision(&format!("{strip}/{field}")))
            .chain([self.store.path_revision("/NativePluginHosting"), self.store.path_revision(&format!("/devices/{device}/DeviceOnline"))])
            .max().unwrap_or(0);
        Some(format!("{input} {} {} {} {} {revision} {chain} {stereo} {mon}", fx.slot.base,
            self.store.connection()?.generation(), self.store.tree_revision(), self.store.node_revision()))
    }

    /// The published load can be removed even when bypassed or delisted.
    pub fn surface_remove_key(&self, input: usize, index: usize) -> Option<String> {
        let fx = self.surface_inserts(input).into_iter().find(|f| f.slot.index == index)?;
        let load = self.str_at(&fx.slot.load_id())?;
        let target = self.change_target(input, fx, Some(load))?;
        let instance = self.surface_number(&fx.slot.effect_instance())?;
        Some(format!("remove {target} {load} {instance} {:?}", fx.name?))
    }

    /// Queue the exact action the user saw. The owner checks the same chain
    /// after dequeue. Store reports pending, refusal and uncertain readback.
    pub fn surface_change_insert(&mut self, input: usize, index: usize, key: &str) -> bool {
        self.pump();
        let Some(fx) = self.surface_inserts(input).into_iter().find(|f| f.slot.index == index)
            else { return false };
        let slot = fx.slot.clone();
        let Some(chain) = self.store.native_chain_id(&slot).map(str::to_owned) else { return false };
        let (load, title) = if fx.name == Some("") {
            let Some(title) = self.surface_insert_catalog(input, index).into_iter()
                .find(|p| p.add_key.as_deref() == Some(key)) else { return false };
            // The refreshed catalogue checks the exact layout, leader, rate
            // and capacity before issuing a key. Use those same checks on
            // press instead of resolving the name again via artwork rules.
            (None, title.entry.name)
        } else {
            if self.surface_remove_key(input, index).as_deref() != Some(key) { return false; }
            (self.str_at(&slot.load_id()).map(str::to_owned), String::new())
        };
        self.store.change_insert(&slot, &chain, load.as_deref(), &title)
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

    fn title_refusal(&self, base: &str, entry: &PluginEntry, slot: &str, stereo: Option<bool>) -> Option<&'static str> {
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

    fn target_refusal(&self, fx: SurfaceInsert<'_>, strip: &str, stereo: Option<bool>) -> Option<String> {
        let index = fx.slot.index;
        let exact = u8::try_from(index).ok().and_then(|k| {
            self.insert_slot(&ControlId { strip: strip.into(), control: Control::Insert(k) })
        });
        let reason = if !self.surface_live() ||
            !self.store.connection().is_some_and(|c| c.status() == ConnectionState::Ready) {
            "Offline"
        } else if fx.hosting != Some(true) {
            "Hosting off"
        } else if exact.as_ref() != Some(fx.slot) || index >= 4 {
            "Slot unavailable"
        } else if self.store.meta(&fx.slot.effect_name()).is_none_or(|m| m.readonly || m.enabled == Some(false)) {
            "Read-only slot"
        } else if fx.active != Some(true) || !self.input(strip).is_some_and(|s| s.enabled_by_user)
            || self.surface_device().is_none_or(|d| self.surface_flag(&format!("/devices/{d}/DeviceOnline")) != Some(true)) {
            "Input unavailable"
        } else if stereo == Some(true) && (fx.leader % 2 != 0 || !self.input(strip).is_some_and(|s| s.right_index.is_some())) {
            "Link unverified"
        } else if fx.loading {
            "Loading…"
        } else {
            return None;
        };
        Some(reason.into())
    }

    fn slot_refusal(&self, fx: SurfaceInsert<'_>, strip: &str, stereo: Option<bool>) -> Option<String> {
        if let Some(reason) = self.target_refusal(fx, strip, stereo) { return Some(reason); }
        let reason = if fx.name.is_some_and(|n| !n.is_empty()) {
            "Slot in use"
        } else if fx.name != Some("") || self.surface_number(&fx.slot.effect_instance()) != Some(0.)
            || fx.status != Some("") || self.str_at(&fx.slot.load_id()).is_some_and(|load| !load.is_empty()) {
            "Slot unverified"
        } else if fx.record_pre_effects.is_none() {
            "Policy unknown"
        } else if self.catalog_quantity("/NativeMaxInstances").is_none() || self.catalog_quantity("/NativeMaxInserts").is_none_or(|n| n > 4.)
            || self.catalog_flag("/NativeChainSupported").is_none() {
            "Capacity unknown"
        } else {
            return self.native_capacity_refusal(fx.slot, None);
        };
        Some(reason.into())
    }
}
