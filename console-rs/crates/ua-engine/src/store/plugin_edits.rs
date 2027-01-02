//! Edits for a native host that publishes a per-load identity. An ordinal,
//! title, and even an instance handle can all be reused by its replacement.
//! Keep one SET in flight per knob and retain just its last requested position.
//! Only value pushes and reads update the model, never a requested SET echo.

use super::{ConnectionState, InsertPaths, Json, PendingReply, Status, Store, Value};
use crate::connection::valid_plugin_load_id;
use crate::message::Message;

type Completion = (String, super::Result<Message>);

pub(super) struct Edit {
    slot: InsertPaths,
    load: String,
    index: u16,
    /// None while a successful edit awaits its slot readback. A new
    /// edit in that interval can be sent immediately.
    pending: Option<PendingReply>,
    sent: f64,
    context: u64,
    next: Option<f64>,
}

impl Store {
    /// Identity of a powered, published native input insert on this connection.
    /// Read-only clients can inspect it too. Empty or malformed identities never
    /// grant access to the compatibility path for older engines.
    pub fn native_plugin_load(&self, slot: &InsertPaths) -> Option<&str> {
        self.live_native_input(slot)?;
        if self.value(&slot.power()) != Some(&Value::Bool(true)) {
            return None;
        }
        self.owned_plugin_load(slot)
    }

    pub(super) fn live_native_input<'a>(&self, slot: &'a InsertPaths) -> Option<&'a str> {
        let handle = self.connection()?;
        if self.status != Status::Live
            || handle.status() != ConnectionState::Ready
            || self.generation != handle.generation()
            || self.model.changing_plugins.contains(&slot.base)
            || self.value("/NativePluginHosting") != Some(&Value::Bool(true))
        {
            return None;
        }
        let (device, channel, index) = InsertPaths::input_slot(&slot.base)?;
        if index != slot.index
            || self.tree().panel_restricted(device)
            || self.value(&format!("/devices/{device}/DeviceOnline")) != Some(&Value::Bool(true))
            || self.value(&format!("/devices/{device}/inputs/{channel}/Active")) != Some(&Value::Bool(true))
            || self.value(&format!("/devices/{device}/inputs/{channel}/IOType"))?.as_str()?.is_empty()
        {
            return None;
        }
        Some(slot.base.rsplit_once("/effects/")?.0)
    }

    pub(super) fn owned_plugin_load(&self, slot: &InsertPaths) -> Option<&str> {
        if self.value(&slot.effect_name())?.as_str()?.is_empty()
            || !self.value(&slot.status())?.as_str()?.is_empty()
            || !matches!(self.value(&slot.effect_instance()), Some(Value::Number(id))
                        if id.fract() == 0. && (1.0..9_007_199_254_740_992.).contains(id))
        {
            return None;
        }
        let property = self.property(&slot.load_id())?;
        let load = property.value.as_ref()?.as_str()?;
        (property.meta.readonly && property.meta.ty.as_deref() == Some("string") && valid_plugin_load_id(load))
            .then_some(load)
    }

    /// Check both write gates and the identity observed when the editor opened.
    pub fn can_edit_plugin(&self, slot: &InsertPaths, load: &str) -> bool {
        self.writer.writes_enabled && self.connection().is_some_and(|h| h.allows_writes())
            && self.native_plugin_load(slot) == Some(load)
    }

    /// The daemon may expose read-only outputs alongside user controls.
    pub fn plugin_parameter_writable(&self, slot: &InsertPaths, index: u16) -> bool {
        let paths = slot.parameter(index as usize);
        let Some(p) = self.property(&paths.normalized()) else { return false };
        !p.meta.readonly && p.meta.enabled != Some(false) && p.meta.ty.as_deref() == Some("float")
            && matches!(p.value, Some(Value::Number(v)) if (0.0..=1.0).contains(&v))
            && self.value(&paths.name()).and_then(Value::as_str).is_some_and(|s| !s.is_empty())
    }

    /// Target for accumulating a gesture. This is separate from the published
    /// parameter value, which is authoritative for display and metering.
    pub fn pending_plugin_value(&self, slot: &InsertPaths, load: &str, index: u16) -> Option<f64> {
        let edit = self.plugin_edits.get(&slot.parameter(index as usize).normalized())?;
        (edit.load == load).then_some(edit.next.unwrap_or(edit.sent))
    }

    // A linked right strip can edit the leader's effect. On unlink the same
    // load still exists but that gesture no longer targets it.
    fn plugin_context(&self, slot: &InsertPaths) -> u64 {
        let input = slot.base.rsplit_once("/effects/").unwrap().0;
        let device = input.rsplit_once("/inputs/").unwrap().0;
        [self.path_revision("/NativePluginHosting"),
         self.path_revision(&format!("{device}/DeviceOnline")),
         self.path_revision(&format!("{input}/Active")),
         self.path_revision(&format!("{input}/Stereo")),
         self.path_revision(&slot.power()), self.path_revision(&slot.status())]
            .into_iter().max().unwrap_or_default()
    }

    pub(super) fn cancel_queued_plugin_edits(&mut self) {
        for edit in self.plugin_edits.values_mut() {
            edit.next = None;
        }
    }

    /// Request a normalized edit for one specific native load. Success means
    /// queued, not confirmed. No automatic replay after a refusal or reconnect.
    pub fn edit_plugin(&mut self, slot: &InsertPaths, load: &str, index: u16, value: f64) -> bool {
        if !(0.0..=1.0).contains(&value) || !self.can_edit_plugin(slot, load)
            || !self.plugin_parameter_writable(slot, index)
        {
            return false;
        }
        let property = slot.parameter(index as usize).normalized();
        let context = self.plugin_context(slot);
        if let Some(edit) = self.plugin_edits.get_mut(&property)
            && edit.load == load
            && edit.pending.is_some()
        {
            edit.context = context;
            edit.next = (value != edit.sent).then_some(value);
            return true;
        }
        let Some(h) = self.connection() else { return false };
        match h.request_plugin_parameter(self.generation, &property, load, value) {
            Ok(pending) => {
                self.plugin_edits.insert(property, Edit {
                    slot: slot.clone(), load: load.to_owned(), index, pending: Some(pending),
                    sent: value, context, next: None,
                });
                true
            }
            Err(error) => {
                self.refused(&property, error.to_string());
                false
            }
        }
    }

    // Collect first, then drain at least the updates that preceded each reply.
    // Closing a connection during that drain cancels the entire edit.
    pub(super) fn completed_plugin_edits(&self) -> Vec<Completion> {
        self.plugin_edits.iter().filter_map(|(property, edit)| {
            let reply = edit.pending.as_ref()?.try_take()?;
            Some((property.clone(), reply))
        }).collect()
    }

    pub(super) fn finish_plugin_edits(&mut self, completed: Vec<Completion>) {
        for (property, result) in completed {
            let Some(mut edit) = self.plugin_edits.remove(&property) else { continue };
            if self.native_plugin_load(&edit.slot) != Some(edit.load.as_str()) { continue; }
            match result {
                Ok(msg) if crate::path::property_path(&msg.path) == property
                    && msg.parameters.as_ref().and_then(|p| p.get("if_plugin")).and_then(Json::as_str) == Some(&edit.load)
                    && msg.data.as_ref().is_some_and(Json::is_number) =>
                {
                    if let Some(v) = edit.next.take() && self.plugin_context(&edit.slot) == edit.context
                        && self.edit_plugin(&edit.slot, &edit.load, edit.index, v)
                    {
                        continue;
                    }
                    // A no-op can have no push. Keep the target for relative
                    // moves and reversals until the readback has finished.
                    self.refresh(&edit.slot.base);
                    edit.pending = None;
                    self.plugin_edits.insert(property, edit);
                    continue;
                }
                Ok(_) => self.refused(&property, "Unconfirmed plug-in edit".to_owned()),
                Err(error) => self.refused(&property, format!("Unconfirmed plug-in edit: {error}")),
            }
            self.refresh(&edit.slot.base);
        }
    }

    pub(super) fn retire_plugin_readbacks(&mut self) {
        self.plugin_edits.retain(|_, edit| edit.pending.is_some()
            || self.refresh_due.contains_key(&edit.slot.base)
            || self.refresh_inflight.iter().any(|(node, ..)| node == &edit.slot.base));
    }
}
