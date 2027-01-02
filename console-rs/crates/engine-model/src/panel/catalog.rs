//! Slot-specific readback of the shared catalogue. No assignment authority.
use rack::{Control, ControlId, model::{PluginBadge, PluginEntry}};
use ua_engine::{ConnectionState, Value};

use super::{EngineMixer, SurfaceInsert};

pub struct SurfacePlugin {
    pub index: usize,
    pub entry: PluginEntry,
    /// None means the advertised constraints match. Admission belongs to the host.
    pub refusal: Option<String>,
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
        // Keep single-layout entries, even if hidden in the artwork browser.
        // EffectName cannot disambiguate duplicate engine catalogue names.
        let catalog: Vec<_> = self.indexed_catalog().collect();
        let mut counts = std::collections::HashMap::new();
        for (_, entry) in &catalog {
            *counts.entry(entry.name.clone()).or_insert(0usize) += 1;
        }
        catalog.into_iter().map(|(p, entry)| {
            let base = format!("/plugins/{p}");
            let refusal = if entry.name.trim().is_empty() || counts[entry.name.as_str()] != 1 {
                Some("Ambiguous name")
            } else {
                self.title_refusal(&base, &entry, &fx.slot.base, stereo)
            };
            SurfacePlugin { index: p, entry, refusal: refusal.map(str::to_owned).or_else(|| unavailable.clone()) }
        }).collect()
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

    fn slot_refusal(&self, fx: SurfaceInsert<'_>, strip: &str, stereo: Option<bool>) -> Option<String> {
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
        } else if fx.name.is_some_and(|n| !n.is_empty()) {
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
