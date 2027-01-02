//! Ordinary panel catalogue and guarded edits on the shared mixer.
use rack::{Control, ControlId, model::PluginEntry};
use ua_engine::{ConnectionState, Value};

use super::{EngineMixer, SurfaceInsert};

pub struct SurfacePlugin {
    pub index: usize,
    pub entry: PluginEntry,
    /// None means the advertised constraints match. Admission belongs to the host.
    pub refusal: Option<String>,
    /// Opaque identity for this exact Add action, absent on a read-only host.
    pub add_key: Option<String>,
    /// Only the explicit replacement catalogue can offer this action.
    pub replace_key: Option<String>,
}

impl EngineMixer {
    /// Browsing here describes an Add to an empty slot. An occupied slot
    /// never becomes an implicit replacement, even on a host supporting it.
    pub fn surface_insert_catalog(&self, input: usize, index: usize) -> Vec<SurfacePlugin> {
        self.assignment_catalog(input, index, false)
    }

    /// Require a published, owned load and a different eligible title.
    pub fn surface_replace_catalog(&self, input: usize, index: usize) -> Vec<SurfacePlugin> {
        self.assignment_catalog(input, index, true)
    }

    fn assignment_catalog(&self, input: usize, index: usize, replace: bool) -> Vec<SurfacePlugin> {
        let Some(fx) = self.surface_inserts(input).into_iter().find(|f| f.slot.index == index)
            .filter(|f| f.hosting.is_some()) else { return vec![] };
        let Some((strip, _)) = fx.slot.base.rsplit_once("/effects/") else { return vec![] };
        let stereo = self.surface_flag(&format!("{strip}/Stereo"));
        let unavailable = self.slot_refusal(fx, strip, stereo, replace);
        let target = if unavailable.is_none() { self.change_target(input, fx) } else { None };
        let host_revision = ["/NativeReplacementSupported", "/NativeMaxInstances", "/NativeMaxInserts",
            "/NativeChainSupported", "/NativeMonoOnly", "/SampleRate"]
            .into_iter().map(|path| self.store.path_revision(path)).max().unwrap_or_default();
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
            } else if replace && fx.name == Some(entry.name.as_str()) {
                Some("Already loaded")
            } else {
                self.title_refusal(&base, &entry, &fx.slot.base, stereo)
            };
            let refusal = refusal.map(str::to_owned).or_else(|| unavailable.clone());
            let key = target.as_ref().filter(|_| refusal.is_none()).map(|key| {
                let op = if replace { "replace" } else { "add" };
                let revision = self.title_revision(&base);
                format!("{op} {key} {host_revision} {p} {revision} {:?}", entry.name)
            });
            let (add_key, replace_key) = if replace { (None, key) } else { (key, None) };
            SurfacePlugin { index: p, entry, refusal, add_key, replace_key }
        }).collect()
    }

    // A hit carries the physical card as well as its current linked leader.
    // Reconstruct it from live state on dispatch. Never parse a title or a
    // load out of the hit, or fall back to an unguarded SET.
    fn change_target(&self, input: usize, fx: SurfaceInsert<'_>) -> Option<String> {
        let grant = self.insert_grant(fx.slot).ok()?;
        // drive::name reads the slot first and the quoted action title last.
        // Keep the previous load's quoted identity inside the opaque portion.
        let key = grant.key.replace('%', "%25").replace('"', "%22");
        Some(format!("{input} {key}"))
    }

    /// The published load can be removed even when bypassed or delisted.
    pub fn surface_remove_key(&self, input: usize, index: usize) -> Option<String> {
        let fx = self.surface_inserts(input).into_iter().find(|f| f.slot.index == index)?;
        let name = fx.name.filter(|name| !name.is_empty())?;
        let strip = fx.slot.base.rsplit_once("/effects/")?.0;
        if self.target_refusal(fx, strip, self.surface_flag(&format!("{strip}/Stereo"))).is_some() {
            return None;
        }
        let target = self.change_target(input, fx)?;
        Some(format!("remove {target} {name:?}"))
    }

    /// Queue the exact action the user saw. The owner checks the same chain
    /// after dequeue. Store reports pending, refusal and uncertain readback.
    pub fn surface_change_insert(&mut self, input: usize, index: usize, key: &str) -> bool {
        self.pump();
        let Some(fx) = self.surface_inserts(input).into_iter().find(|f| f.slot.index == index)
            else { return false };
        let slot = fx.slot.clone();
        let Some(chain) = self.store.native_chain_id(&slot).map(str::to_owned) else { return false };
        let load = match fx.name {
            Some("") => None,
            Some(_) => {
                let Some(load) = self.str_at(&slot.load_id()) else { return false };
                Some(load.to_owned())
            }
            None => return false,
        };
        // Rebuild the exact offer after pumping. Only a matching Remove
        // key can submit an empty title, even if a catalogue row disappeared.
        let title = if self.surface_remove_key(input, index).as_deref() == Some(key) {
            String::new()
        } else {
            let Some(title) = self.assignment_catalog(input, index, load.is_some()).into_iter()
                .find(|p| p.add_key.as_deref().or(p.replace_key.as_deref()) == Some(key))
                else { return false };
            title.entry.name
        };
        self.store.change_insert(&slot, &chain, load.as_deref(), &title)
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

    fn slot_refusal(&self, fx: SurfaceInsert<'_>, strip: &str, stereo: Option<bool>, replace: bool) -> Option<String> {
        if let Some(reason) = self.target_refusal(fx, strip, stereo) { return Some(reason); }
        let occupied = fx.name.is_some_and(|n| !n.is_empty());
        let reason = if occupied && (!replace || self.store.value("/NativeReplacementSupported") != Some(&Value::Bool(true))) {
            "Slot in use"
        } else if !occupied && (replace || fx.name != Some("") || self.surface_number(&fx.slot.effect_instance()) != Some(0.)
            || fx.status != Some("") || self.str_at(&fx.slot.load_id()).is_some_and(|load| !load.is_empty())) {
            "Slot unverified"
        } else if fx.record_pre_effects.is_none() {
            "Policy unknown"
        } else {
            return self.guarded_capacity_refusal(fx.slot);
        };
        Some(reason.into())
    }
}
