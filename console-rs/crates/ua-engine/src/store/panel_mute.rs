//! One-way MON mute on the authenticated engine stream. A receipt belongs to
//! a gesture, while the displayed value belongs exclusively to the observer.
use super::{ConnectionState, Json, PendingReply, Result, Status, Store, Value};
use crate::{Error, Message};
use std::collections::HashSet;

const MARKER: &str = "/devices/0/PanelReadOnly";
const ONLINE: &str = "/devices/0/DeviceOnline";
const CONTROLS: &str = "/devices/0/PanelControls";
const OUTPUTS: &str = "/devices/0/outputs";
const RECEIPT_NS: i64 = 2_000_000_000;

pub(crate) fn boot_ns() -> i64 {
    use rustix::time::{ClockId, clock_gettime};
    let now = clock_gettime(ClockId::Boottime);
    now.tv_sec * 1_000_000_000 + i64::from(now.tv_nsec)
}

pub(crate) fn fresh_dispatch(until_ns: i64) -> bool {
    (0..500_000_000).contains(&(boot_ns() - (until_ns - RECEIPT_NS)))
}

// Count these on both sides of the network -> Store queue. A withdrawal
// already read by the connection must fence a click even before the next drain.
pub(crate) fn binding_path(path: &str) -> bool {
    matches!(path, MARKER | ONLINE | CONTROLS)
        || (path.starts_with(OUTPUTS) && (path.ends_with("/IOType") || path.ends_with("/Mute")))
}

fn nonce(value: &Value) -> Option<(&str, u128)> {
    let token = value.as_str()?.strip_suffix(" mute")?;
    if token.len() != 32 || !token.bytes().all(|c| matches!(c, b'0'..=b'9' | b'a'..=b'f')) {
        return None;
    }
    Some((token, u128::from_str_radix(token, 16).ok()?))
}

#[derive(Default)]
pub(super) struct Session {
    serial: u64,
    pub(super) updates: u64,
    // Keep retired tokens across reconnects. Eviction would make an old
    // grant reusable, so retain the compact 16-byte identity, not its text.
    retired: HashSet<u128>,
}

impl Session {
    pub(super) fn new_connection(&mut self) {
        use std::sync::atomic::{AtomicU64, Ordering};
        // A live grant can be visible on multiple connections, each of
        // which can start at generation 1 with identical tree revisions.
        static NEXT: AtomicU64 = AtomicU64::new(1);
        self.serial = NEXT.fetch_add(1, Ordering::Relaxed);
        self.updates = 0;
    }

    pub(super) fn retire(&mut self, value: Option<&Value>) {
        if let Some((_, id)) = value.and_then(nonce) {
            self.retired.insert(id);
        }
    }
}

/// Capture before draining the UI queue. Reconnecting, refreshing the tree
/// or resuming from suspend must never extend the original gesture.
#[derive(Debug)]
pub struct PanelGesture(i64);

impl PanelGesture {
    pub fn begin() -> Self { Self(boot_ns() + RECEIPT_NS) }
}

/// A render-time binding to one observed false MON Mute and one offer.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PanelMuteOffer {
    serial: u64,
    property: String,
    nonce: String,
    generation: u64,
    tree_revision: u64,
    revision: u64,
}

impl PanelMuteOffer {
    pub fn connection_id(&self) -> u64 { self.serial }
    pub fn property(&self) -> &str { &self.property }
    pub fn nonce(&self) -> &str { &self.nonce }
    pub fn generation(&self) -> u64 { self.generation }
    pub fn tree_revision(&self) -> u64 { self.tree_revision }
    pub fn revision(&self) -> u64 { self.revision }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum PanelMuteReceipt {
    Confirmed,
    Declined,
    Unknown,
}

/// The owner polls this alongside normal Store updates. Never retry an
/// ambiguous request, including a timeout, disconnect or malformed receipt.
#[derive(Debug)]
pub struct PendingPanelMute {
    reply: PendingReply,
    offer: PanelMuteOffer,
    until_ns: i64,
}

impl PendingPanelMute {
    pub fn try_take(&self) -> Option<PanelMuteReceipt> {
        let reply = self.reply.try_take();
        if boot_ns() >= self.until_ns {
            return Some(PanelMuteReceipt::Unknown);
        }
        Some(match reply? {
            Ok(msg) => self.receipt(msg),
            Err(_) => PanelMuteReceipt::Unknown,
        })
    }

    fn receipt(&self, msg: Message) -> PanelMuteReceipt {
        use PanelMuteReceipt::*;
        // The connection correlated func_id. Require its exact integer wire
        // type too, since ordinary GET replies also accept strings and floats.
        let Some(p) = msg.parameters else { return Unknown };
        if msg.path != format!("{}/value", self.offer.property)
            || p.len() != 4
            || p.get("func_id").and_then(Json::as_u64).unwrap_or(0) == 0
            || p.get("if_panel").and_then(Json::as_str) != Some(self.offer.nonce())
            || p.get("expected").and_then(Json::as_str) != Some("false")
            || p.get("until_ns").and_then(Json::as_str) != Some(self.until_ns.to_string().as_str())
        {
            return Unknown;
        }
        match (msg.error.as_deref(), msg.data) {
            (None, Some(Json::Bool(true))) => Confirmed,
            (Some("openapollo.panel_declined"), None) => Declined,
            _ => Unknown,
        }
    }
}

impl Store {
    /// Returns only an offer for the unique marked physical Monitor output.
    pub fn panel_mute_offer(&self) -> Option<PanelMuteOffer> {
        let handle = self.connection()?;
        if self.status != Status::Live
            || !handle.panel_ready(self.panel_session.updates)
            || handle.status() != ConnectionState::Ready
            || handle.generation() != self.generation
            || self.tree().children("/devices") != ["0"]
        {
            return None;
        }
        let typed = |path: &str, ty: &str| {
            self.property(path).filter(|p| p.meta.readonly && p.meta.ty.as_deref() == Some(ty))
        };
        let controls = typed(CONTROLS, "string")?;
        let (token, id) = nonce(controls.value.as_ref()?)?;
        if self.panel_session.retired.contains(&id)
            || typed(MARKER, "bool")?.value != Some(Value::Bool(true))
            || typed(ONLINE, "bool")?.value != Some(Value::Bool(true))
            || controls.extra.get("panel_backend")?.as_str()? != "engine-v1"
            || !controls.extra.get("panel_control")?.as_bool()?
            || !controls.extra.get("panel_mute_only")?.as_bool()?
        {
            return None;
        }
        let mon = self.topology_for_device(0)?.monitor.as_ref()?;
        if mon.base != format!("{OUTPUTS}/{}", mon.index) {
            return None;
        }
        let mut revision = [CONTROLS, MARKER, ONLINE].map(|p| self.path_revision(p)).into_iter().max()?;
        for key in self.tree().children(OUTPUTS) {
            let base = format!("{OUTPUTS}/{key}");
            let role = format!("{base}/IOType");
            if (self.value(&role).and_then(Value::as_str) == Some("Monitor")) != (base == mon.base) {
                return None;
            }
            revision = revision.max(self.path_revision(&role));
        }
        typed(&format!("{}/IOType", mon.base), "string")?;
        let property = mon.mute();
        let mute = typed(&property, "bool")?;
        if mute.value != Some(Value::Bool(false))
            || !self.tree().panel_reports(&property)
            || mute.extra.get("panel_action")?.as_str()? != "mute-on"
        {
            return None;
        }
        Some(PanelMuteOffer {
            serial: self.panel_session.serial,
            revision: revision.max(self.path_revision(&property)),
            property,
            nonce: token.to_owned(),
            generation: self.generation,
            tree_revision: self.tree_revision,
        })
    }

    /// Issue once, using the gesture's original BOOTTIME deadline. No optimistic edit.
    pub fn request_panel_mute(&mut self, offer: &PanelMuteOffer, gesture: PanelGesture) -> Result<PendingPanelMute> {
        let until_ns = gesture.0;
        if self.panel_mute_offer().as_ref() != Some(offer) {
            return Err(Error::WriteRefused);
        }
        let reply = self.connection().ok_or(Error::NotConnected)?
            .request_panel_mute(offer, until_ns, self.panel_session.updates)?;
        self.panel_session.retire(self.model.tree.value(CONTROLS));
        Ok(PendingPanelMute { reply, offer: offer.clone(), until_ns })
    }
}
