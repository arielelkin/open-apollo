//! Guarded panel edits on the authenticated engine stream. A receipt belongs
//! to a gesture. The displayed value belongs exclusively to the observer.
use super::{ConnectionState, Json, PendingReply, Result, Status, Store, Value};
use crate::{Error, Message};
use std::collections::HashSet;

const MARKER: &str = "/devices/0/PanelReadOnly";
const ONLINE: &str = "/devices/0/DeviceOnline";
const DIRECT: &str = "/devices/0/DirectMonitor";
const CONTROLS: &str = "/devices/0/PanelControls";
const OUTPUTS: &str = "/devices/0/outputs";
const INPUTS: &str = "/devices/0/inputs";
const RECEIPT_NS: i64 = 2_000_000_000;

pub(crate) fn boot_ns() -> i64 {
    use rustix::time::{ClockId, clock_gettime};
    let now = clock_gettime(ClockId::Boottime);
    now.tv_sec * 1_000_000_000 + i64::from(now.tv_nsec)
}

pub(crate) fn fresh_dispatch(until_ns: i64) -> bool {
    (0..500_000_000).contains(&(boot_ns() - (until_ns - RECEIPT_NS)))
}

/// Capture once at gesture delivery, before any work to resolve the target.
/// Consuming this value at submission preserves the original BOOTTIME deadline.
#[derive(Debug)]
pub struct PanelGesture(i64);

impl PanelGesture {
    pub fn begin() -> Self {
        Self(boot_ns() + RECEIPT_NS)
    }

    pub fn until_ns(&self) -> i64 {
        self.0
    }

    pub fn expired(&self) -> bool {
        boot_ns() >= self.0
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum PanelRole {
    Level,
    Mute,
    Hp,
    Dim,
    Mono,
    /// Physical input index, including the hidden side of a linked strip.
    Gain(usize),
    LowCut(usize),
    Phase(usize),
    Source(usize),
    Pad(usize),
    /// One edit on the even physical leader, confirmed on both inputs.
    Link(usize),
    InputMonitoring(usize),
    /// Mutes only the direct monitor path, leaving recording untouched.
    InputMute(usize),
}

#[derive(Clone, Copy, Debug)]
pub(crate) enum Permission {
    MuteOn,
    Output,
    Preamp,
}

impl PanelRole {
    fn key(self) -> String {
        match self {
            Self::Level => "level",
            Self::Mute => "mute",
            Self::Hp => "hp",
            Self::Dim => "dim",
            Self::Mono => "mono",
            Self::Gain(index) => return format!("gain{}", index + 1),
            Self::LowCut(index) => return format!("lowcut{}", index + 1),
            Self::Phase(index) => return format!("phase{}", index + 1),
            Self::Source(index) => return format!("source{}", index + 1),
            Self::Pad(index) => return format!("pad{}", index + 1),
            Self::Link(index) => return format!("link{}", index + 1),
            Self::InputMonitoring(index) => return format!("monitor{}", index + 1),
            Self::InputMute(index) => return format!("imute{}", index + 1),
        }
        .to_owned()
    }

    fn take(self, remaining: &mut &str) -> bool {
        if let Some(tail) = remaining.strip_prefix(&format!(" {}", self.key()))
            && (tail.is_empty() || tail.starts_with(' '))
        {
            *remaining = tail;
            return true;
        }
        false
    }

    fn level(self) -> bool {
        matches!(self, Self::Level | Self::Hp | Self::Gain(_))
    }

    fn individual(self) -> Option<usize> {
        use PanelRole::*;
        match self {
            Gain(i) | LowCut(i) | Phase(i) | Source(i) | Pad(i) | InputMonitoring(i) | InputMute(i) => Some(i),
            _ => None,
        }
    }

    pub fn is_preamp(self) -> bool {
        self.individual().is_some() || matches!(self, Self::Link(_))
    }

    fn permission(self, mute_only: bool) -> Permission {
        if mute_only {
            Permission::MuteOn
        } else if self.is_preamp() {
            Permission::Preamp
        } else {
            Permission::Output
        }
    }
}

/// Absolute values on the peer stream. Output levels take 0.5 dB steps, preamps 1 dB.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum PanelValue {
    Bool(bool),
    Db(f64),
    Mic,
    Line,
}

impl PanelValue {
    fn valid(self, role: PanelRole) -> bool {
        match self {
            Self::Mic | Self::Line => matches!(role, PanelRole::Source(_)),
            Self::Bool(_) => !role.level() && !matches!(role, PanelRole::Source(_)),
            Self::Db(db) if matches!(role, PanelRole::Gain(_)) => {
                use crate::tapers::preamp::{MAX_DB, MIN_DB};
                (MIN_DB..=MAX_DB).contains(&db) && db.fract() == 0.0
            }
            Self::Db(db) => {
                role.level()
                    && (-96.0..=0.0).contains(&db)
                    && (db * 2.0).fract() == 0.0
                    && !(db == 0.0 && db.is_sign_negative())
            }
        }
    }

    pub(crate) fn expected(self) -> String {
        match self {
            Self::Bool(v) => v.to_string(),
            Self::Db(db) => format!("{db:.1}"),
            Self::Mic => "Mic".into(),
            Self::Line => "Line".into(),
        }
    }

    pub(crate) fn wire(self) -> String {
        match self {
            Self::Mic | Self::Line => format!(r#""{}""#, self.expected()),
            _ => self.expected(),
        }
    }

    // Passive measurements can spell zero either way. The tree treats
    // both zeros as equal, so normalize here even after an unchanged push.
    fn observed(value: &Value, role: PanelRole) -> Option<Self> {
        if role.level() && matches!(value, Value::Number(db) if *db == 0.0) {
            return Some(Self::Db(0.0));
        }
        Self::exact(value, role)
    }

    fn exact(value: &Value, role: PanelRole) -> Option<Self> {
        let v = match value {
            Value::Bool(v) => Self::Bool(*v),
            Value::Number(db) => Self::Db(*db),
            Value::String(s) if s == "Mic" => Self::Mic,
            Value::String(s) if s == "Line" => Self::Line,
            _ => return None,
        };
        v.valid(role).then_some(v)
    }
}

// Count these on both sides of the network -> Store queue. A withdrawal
// already read by the connection must fence a click even before the next drain.
pub(crate) fn binding_path(path: &str) -> bool {
    matches!(path, MARKER | ONLINE | CONTROLS | DIRECT | "/devices/0/FrontPanelFocus")
        || (path.starts_with("/devices/0/") && path.ends_with("/SelectedOnFront"))
        || (path.starts_with(INPUTS)
            && (path.ends_with("/preamps/0/Gain")
                || matches!(
                    crate::path::split(path).1,
                    "IOType" | "Stereo" | "48V" | "Pad" | "Phase" | "LowCut" | "HiZ"
                        | "InputMonitoring" | "MonitorMute" | "DirectMonitor"
                )))
        || (path.starts_with(OUTPUTS)
            && matches!(crate::path::split(path).1, "IOType" | "Mute" | "CRMonitorLevel" | "DimOn" | "MixToMono"))
}

fn nonce(token: &str) -> Option<u128> {
    if token.len() != 32 || !token.bytes().all(|c| matches!(c, b'0'..=b'9' | b'a'..=b'f')) {
        return None;
    }
    u128::from_str_radix(token, 16).ok()
}

enum Profile<'a> {
    Mute,
    Outputs,
    Mixer(&'a str),
}

fn grant(value: &Value) -> Option<(&str, u128, Profile<'_>)> {
    let (token, profile) = value.as_str()?.split_once(' ')?;
    let profile = match profile {
        "mute" => Profile::Mute,
        "outputs level mute hp dim mono" => Profile::Outputs,
        value => Profile::Mixer(value.strip_prefix("mixer level mute hp dim mono")?),
    };
    Some((token, nonce(token)?, profile))
}

#[derive(Default)]
struct PhysicalInputs {
    preamps: Vec<usize>,
    // Some inputs report a direct route without exposing a physical preamp.
    routes: Vec<(usize, String)>,
}

#[derive(Default)]
pub(super) struct Session {
    serial: u64,
    pub(super) updates: u64,
    actions: usize,
    measured_inputs: Option<PhysicalInputs>,
    movement: u64,
    grants: u64,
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

    // Metadata only changes on a tree install or subtree refresh. Count
    // action tags here instead of walking the entire tree for every widget.
    pub(super) fn index_actions(&mut self, tree: &crate::Tree) {
        // The ordinary tree flattens names into paths. A raw "a/b" child
        // can shadow a nested field, so it cannot identify a panel action.
        // Likewise, a malformed sensor marker is not an absent sensor.
        if !tree.is_panel(0)
            || tree
                .nodes()
                .any(|(_, n)| n.children.iter().chain(&n.properties).any(|s| s.is_empty() || s.contains('/')))
            || tree.properties().any(|(_, p)| {
                p.extra.get("panel_readback").is_some_and(|v| !v.is_boolean())
                    || p.extra.get("panel_session").is_some_and(|v| {
                        v.as_bool() != Some(true)
                            || p.extra.contains_key("panel_readback")
                            || !p.extra.contains_key("panel_action")
                    })
            })
        {
            self.actions = 0;
            self.measured_inputs = None;
            return;
        }
        self.actions = tree.properties().filter(|(_, p)| p.extra.contains_key("panel_action")).count();
        self.measured_inputs = Self::physical_inputs(tree);
    }

    fn physical_inputs(tree: &crate::Tree) -> Option<PhysicalInputs> {
        let mut inputs = PhysicalInputs::default();
        let has_sessions = tree.properties().any(|(_, p)| p.extra.contains_key("panel_session"));
        // Check the raw names before looking up parsed indices. A second
        // entry named "00" would otherwise revalidate input "0".
        for name in tree.children(INPUTS) {
            let index = name.parse::<usize>().ok()?;
            if index == usize::MAX || index.to_string() != *name {
                return None;
            }
            let base = format!("{INPUTS}/{name}");
            if has_sessions {
                let direct = format!("{base}/DirectMonitor");
                if tree.panel_reports(&direct) {
                    inputs.routes.push((index, direct));
                }
            }
            let mut observed = tree.panel_reports(&format!("{base}/IOType"));
            for preamp in tree.children(&format!("{base}/preamps")) {
                if ["Gain", "GainTapered", "Phase", "LowCut", "48V", "Pad", "HiZ"]
                    .iter()
                    .any(|field| tree.panel_reports(&format!("{base}/preamps/{preamp}/{field}")))
                {
                    if preamp != "0" {
                        return None;
                    }
                    observed = true;
                }
            }
            if observed {
                inputs.preamps.push(index);
            }
        }
        inputs.preamps.sort_unstable();
        Some(inputs)
    }

    pub(super) fn retire(&mut self, value: Option<&Value>) {
        if let Some((_, id, _)) = value.and_then(grant) {
            self.retired.insert(id);
        }
    }

    // Count changes even when multiple pushes in one drain return to the
    // original value. An empty grant during a command is a normal withdrawal.
    pub(super) fn observe(&mut self, path: &str, old: Option<&Value>, value: &Value) {
        if old == Some(value) {
            return;
        }
        if path == CONTROLS {
            self.retire(old);
            if value.as_str() != Some("") {
                self.grants += 1;
            }
        } else if binding_path(path) && !path.ends_with("/DirectMonitor") {
            // Effective routing can pass through unknown on several inputs.
            // Count only the intent edit as movement.
            self.movement += 1;
        }
    }
}

/// A render-time binding to one marked property, baseline and single-use grant.
#[derive(Clone, Debug, PartialEq)]
pub struct PanelOffer {
    serial: u64,
    property: String,
    nonce: String,
    generation: u64,
    tree_revision: u64,
    topology_revision: u64,
    node_revision: u64,
    revision: u64,
    movement: u64,
    grants: u64,
    role: PanelRole,
    current: PanelValue,
    mute_only: bool,
    preamps: Option<Vec<PanelRole>>,
    active_routes: Vec<usize>,
}

// The private constructor only accepts finite, validated levels.
impl Eq for PanelOffer {}

impl PanelOffer {
    pub fn connection_id(&self) -> u64 {
        self.serial
    }
    pub fn property(&self) -> &str {
        &self.property
    }
    pub fn nonce(&self) -> &str {
        &self.nonce
    }
    pub fn generation(&self) -> u64 {
        self.generation
    }
    pub fn tree_revision(&self) -> u64 {
        self.tree_revision
    }
    pub fn revision(&self) -> u64 {
        self.revision
    }
    pub fn role(&self) -> PanelRole {
        self.role
    }
    pub fn current(&self) -> PanelValue {
        self.current
    }
    pub(crate) fn permission(&self) -> Permission {
        self.role.permission(self.mute_only)
    }
    pub fn mute_only(&self) -> bool {
        self.mute_only
    }

    pub fn movement(&self) -> u64 {
        self.movement
    }

    /// Previous appearance only. A new request always needs its own live offer.
    pub fn included(&self, role: PanelRole) -> bool {
        match role {
            _ if role.is_preamp() => self.preamps.as_ref().is_some_and(|actions| actions.contains(&role)),
            _ => !self.mute_only || role == PanelRole::Mute,
        }
    }

    pub fn has_preamps(&self) -> bool {
        self.preamps.is_some()
    }

    fn same_owner(&self, before: &Self) -> bool {
        self.serial == before.serial
            && self.generation == before.generation
            && self.tree_revision == before.tree_revision
            && self.node_revision == before.node_revision
            && self.mute_only == before.mute_only
    }

    pub fn same_session(&self, before: &Self) -> bool {
        self.same_owner(before)
            && self.topology_revision == before.topology_revision
            && self.preamps == before.preamps
    }

    // The owner can change a relay's availability as a consequence of the
    // confirmed edit. A gain turn must continue across that boundary. Only
    // a source change rebuilds topology. LINK exchanges individual grants
    // for a pair grant, leaving unrelated physical pairs untouched.
    fn expected_successor(&self, before: &Self) -> bool {
        use PanelRole::*;
        // Effective readbacks can pass through unknown without moving a
        // control. Only the addressed send can end in a different state.
        let unrelated = |&&index: &&usize| !matches!(before.role, InputMonitoring(i) | InputMute(i) if i == index);
        if !self.active_routes.iter().filter(unrelated).eq(before.active_routes.iter().filter(unrelated)) {
            return false;
        }
        if self.same_session(before) {
            return true;
        }
        let (Some(old), Some(new)) = (&before.preamps, &self.preamps) else { return false };
        let changed_source = matches!(before.role, Source(_));
        if !self.same_owner(before)
            || self.topology_revision != before.topology_revision + u64::from(changed_source)
        {
            return false;
        }
        let unchanged = |&&action: &&PanelRole| {
            if matches!(before.role, InputMonitoring(_) | InputMute(_)) {
                return self.active_routes.is_empty() == before.active_routes.is_empty()
                    || !matches!(action, Source(_) | Pad(_) | Link(_));
            }
            if let Link(leader) = action {
                return !before.role.individual().is_some_and(|i| i & !1 == leader);
            }
            match before.role {
                Link(leader) => !action.individual().is_some_and(|i| i & !1 == leader),
                Source(i) => action != Pad(i),
                Level | Mute | Dim | Mono | Gain(_) => !matches!(action, Source(_) | Pad(_)),
                _ => true,
            }
        };
        old.iter().filter(unchanged).eq(new.iter().filter(unchanged))
    }

    /// Check the observed successor against an applied receipt. The caller
    /// must still await a later advancing peer pulse within the same deadline.
    pub fn continues(&self, before: &Self, target: PanelValue, successor: &str) -> bool {
        self.expected_successor(before)
            && !self.mute_only
            && self.role == before.role
            && self.property == before.property
            && self.current == target
            && self.current != before.current
            && self.nonce == successor
            && self.nonce != before.nonce
            && self.movement == before.movement + if matches!(self.role, PanelRole::Link(_)) { 2 } else { 1 }
            && self.grants == before.grants + 1
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum PanelReceipt {
    /// Affirmative mute only, without a successor.
    Confirmed,
    /// Verified output edit with the owner's proposed successor nonce.
    Applied(String),
    /// Verified, then superseded by physical movement.
    Changed,
    /// Rejected before dispatch, or declined by the owner without publication.
    Declined,
    Unknown,
}

/// The owner polls this alongside normal Store updates. Never retry an
/// ambiguous request, including a timeout, disconnect or malformed receipt.
#[derive(Debug)]
pub struct PendingPanel {
    reply: PendingReply,
    offer: PanelOffer,
    target: PanelValue,
    gesture: PanelGesture,
}

impl PendingPanel {
    pub fn offer(&self) -> &PanelOffer {
        &self.offer
    }

    pub fn target(&self) -> PanelValue {
        self.target
    }

    pub fn expired(&self) -> bool {
        self.gesture.expired()
    }

    /// The edit may finish after a physical override. Stop previewing or
    /// queueing a gesture immediately, but still collect its actual receipt.
    pub fn interrupted(&self, store: &Store) -> bool {
        let session = &store.panel_session;
        let before = &self.offer;
        if session.serial != before.serial
            || store.tree_revision != before.tree_revision
            || store.node_revision != before.node_revision
            || store.topology_revision != before.topology_revision
            || session.grants > before.grants + 1
            // Our own write withdraws the original grant. Withdrawal of
            // its successor ends this turn, even before a new level arrives.
            || (session.grants > before.grants && store.value(CONTROLS).and_then(grant).is_none())
        {
            return true;
        }
        let measured = store.value(&before.property).and_then(|v| PanelValue::observed(v, before.role));
        if let PanelRole::Link(leader) = before.role {
            // Either member can be pushed first. Every counted movement
            // must be accounted for by a different member at its target.
            let peer = store.value(&format!("{INPUTS}/{}/Stereo", leader + 1))
                .and_then(|v| PanelValue::observed(v, before.role));
            let mut arrived = 0;
            for reading in [measured, peer] {
                if reading == Some(self.target) {
                    arrived += 1;
                } else if reading != Some(before.current) {
                    return true;
                }
            }
            return session.movement.checked_sub(before.movement) != Some(arrived);
        }
        match session.movement.checked_sub(before.movement) {
            Some(0) => measured != Some(before.current),
            Some(1) => measured != Some(self.target),
            _ => true,
        }
    }

    pub fn try_take(&self) -> Option<PanelReceipt> {
        let reply = self.reply.try_take();
        if self.expired() {
            return Some(PanelReceipt::Unknown);
        }
        Some(match reply? {
            Ok(msg) => self.receipt(msg),
            Err(Error::WriteRefused) => PanelReceipt::Declined,
            Err(_) => PanelReceipt::Unknown,
        })
    }

    fn receipt(&self, msg: Message) -> PanelReceipt {
        use PanelReceipt::*;
        // The connection correlated func_id. Require its exact integer wire
        // type too, since ordinary GET replies also accept strings and floats.
        let Some(p) = msg.parameters else { return Unknown };
        if msg.path != format!("{}/value", self.offer.property)
            || p.get("func_id").and_then(Json::as_u64).unwrap_or(0) == 0
            || p.get("if_panel").and_then(Json::as_str) != Some(self.offer.nonce())
            || p.get("expected").and_then(Json::as_str) != Some(self.offer.current.expected().as_str())
            || p.get("until_ns").and_then(Json::as_str) != Some(self.gesture.0.to_string().as_str())
        {
            return Unknown;
        }
        match (msg.error.as_deref(), msg.data) {
            (None, Some(data)) if PanelValue::exact(&Value::from_json(&data), self.offer.role) == Some(self.target) => {
                if self.offer.mute_only && p.len() == 4 {
                    return Confirmed;
                }
                if !self.offer.mute_only
                    && p.len() == 5
                    && let Some(next) = p.get("next_panel").and_then(Json::as_str)
                    && next != self.offer.nonce()
                    && nonce(next).is_some()
                {
                    return Applied(next.to_owned());
                }
                Unknown
            }
            (Some("openapollo.panel_declined"), None) if p.len() == 4 => Declined,
            (Some("openapollo.panel_changed"), None) if !self.offer.mute_only && p.len() == 4 => Changed,
            _ => Unknown,
        }
    }
}

impl Store {
    /// Last advancing pulse on this verified connection. The display's meter
    /// store may be shared with another connection and cannot serve this role.
    pub fn panel_pulse(&self) -> Option<i64> {
        let handle = self.connection()?;
        if self.status != Status::Live
            || handle.status() != ConnectionState::Ready
            || handle.generation() != self.generation
        {
            return None;
        }
        handle.panel_pulse(self.panel_session.updates)
    }

    /// Resolve a complete marked profile against the observed physical roles.
    /// No role, baseline or target is inferred from a model name or index.
    pub fn panel_offer(&self, role: PanelRole) -> Option<PanelOffer> {
        use PanelRole::*;
        self.panel_pulse()?;
        let tree = self.tree();
        if tree.children("/devices") != ["0"] {
            return None;
        }
        let typed =
            |path: &str, ty: &str| self.property(path).filter(|p| p.meta.readonly && p.meta.ty.as_deref() == Some(ty));
        let controls = typed(CONTROLS, "string")?;
        let (token, id, profile) = grant(controls.value.as_ref()?)?;
        let mute_only = matches!(profile, Profile::Mute);
        if self.panel_session.retired.contains(&id)
            || !self.connection()?.allows_panel(role.permission(mute_only))
            || typed(MARKER, "bool")?.value != Some(Value::Bool(true))
            || typed(ONLINE, "bool")?.value != Some(Value::Bool(true))
            || controls.extra.get("panel_backend")?.as_str()? != "engine-v1"
            || !controls.extra.get("panel_control")?.as_bool()?
            || controls.extra.get("panel_mute_only") != mute_only.then_some(&Json::Bool(true))
            || (mute_only && role != Mute)
        {
            return None;
        }
        let topology = self.topology_for_device(0)?;
        let mon = topology.monitor.as_ref()?;
        if mon.base != format!("{OUTPUTS}/{}", mon.index) {
            return None;
        }
        let mut fields = vec![(Mute, mon.mute())];
        let mut hp_base = None;
        if !mute_only {
            let [hp] = topology.headphones.as_slice() else { return None };
            if hp.base != format!("{OUTPUTS}/{}", hp.index) {
                return None;
            }
            hp_base = Some(&hp.base);
            fields.extend([
                (Level, mon.level_db()),
                (Hp, format!("{}/CRMonitorLevel", hp.base)),
                (Dim, mon.dim()),
                (Mono, mon.mono()),
            ]);
        }
        let mut revision = [CONTROLS, MARKER, ONLINE, DIRECT].map(|p| self.path_revision(p)).into_iter().max()?;
        for key in tree.children(OUTPUTS) {
            let base = format!("{OUTPUTS}/{key}");
            let path = format!("{base}/IOType");
            let io = self.value(&path).and_then(Value::as_str);
            if (io == Some("Monitor")) != (base == mon.base)
                || (!mute_only && (io == Some("Headphone")) != (Some(&base) == hp_base))
            {
                return None;
            }
            if base == mon.base || Some(&base) == hp_base {
                typed(&path, "string")?;
            }
            revision = revision.max(self.path_revision(&path));
        }
        // Metadata identifies physical preamp actions. The current offer grants
        // only a subset, in physical input order. Source changes invalidate
        // a turn even when both preamps report the same gain.
        let mut preamps = None;
        let mut active_routes = Vec::new();
        if let Profile::Mixer(mut remaining) = profile {
            let has_action = |path: &str| self.property(path).is_some_and(|p| p.extra.contains_key("panel_action"));
            let count = fields.len();
            let mut eligible = Vec::new();
            let measured = self.panel_session.measured_inputs.as_ref()?;
            for (index, direct) in &measured.routes {
                revision = revision.max(self.path_revision(direct));
                match typed(direct, "string")?.value.as_ref()?.as_str()? {
                    "on" => active_routes.push(*index),
                    "off" => (),
                    _ => return None,
                }
            }
            for &index in &measured.preamps {
                let input = topology.input(index)?;
                let source = input.io_type_path();
                let preamp = input.preamp.as_ref()?;
                let io = typed(&source, "string")?.value.as_ref()?.as_str()?;
                if !tree.panel_reports(&source) || !matches!(io, "Line" | "Mic") {
                    return None;
                }
                revision = revision.max(self.path_revision(&source));
                let start = eligible.len();
                // Gain identifies the physical lane. Other switches are
                // optional per lane, independent of input numbering.
                for (action, path) in [
                    (Gain(index), preamp.gain_db()),
                    (LowCut(index), preamp.low_cut()),
                    (Phase(index), preamp.phase()),
                    (Source(index), source),
                    (Pad(index), preamp.pad()),
                ] {
                    if action != Gain(index) && !has_action(&path) {
                        continue;
                    }
                    fields.push((action, path));
                    if action.take(&mut remaining) {
                        if action == Pad(index) && io != "Mic" {
                            return None;
                        }
                        eligible.push(action);
                    }
                }
                let individual = eligible.len() != start;
                // A single owner action addresses both physical preamps. A
                // partial push never authorizes a link or an individual edit.
                let leader = index & !1;
                if index == leader {
                    let left = input.stereo();
                    if has_action(&left) {
                        if !measured.preamps.contains(&(index + 1)) {
                            return None;
                        }
                        let right = topology.input(index + 1)?.stereo();
                        let state = |path: &str| match typed(path, "bool")?.value.as_ref()? {
                            Value::Bool(v) if tree.panel_reports(path) => Some(*v),
                            _ => None,
                        };
                        if state(&left)? != state(&right)? {
                            return None;
                        }
                        revision = revision.max(self.path_revision(&right));
                        let action = Link(index);
                        fields.push((action, left));
                        if action.take(&mut remaining) {
                            eligible.push(action);
                        }
                    }
                }
                let intent = format!("{}/InputMonitoring", input.base);
                let mute = format!("{}/MonitorMute", input.base);
                if has_action(&intent) || has_action(&mute) {
                    // Withheld actions still need coherent observations. Only
                    // the physical input reports its effective monitor path.
                    let (Value::Bool(send), Value::Bool(muted)) = (self.value(&intent)?, self.value(&mute)?) else {
                        return None;
                    };
                    if !measured.routes.iter().any(|(i, _)| *i == index)
                        || active_routes.contains(&index) != (*send && !*muted)
                    {
                        return None;
                    }
                    fields.extend([(InputMonitoring(index), intent), (InputMute(index), mute)]);
                    if InputMonitoring(index).take(&mut remaining) {
                        let stereo = input.stereo();
                        if !InputMute(index).take(&mut remaining)
                            || !eligible[start..].starts_with(&[Gain(index), LowCut(index), Phase(index)])
                            || !tree.panel_reports(&stereo)
                            || typed(&stereo, "bool")?.value != Some(Value::Bool(false))
                        {
                            return None;
                        }
                        revision = revision.max(self.path_revision(&stereo));
                        eligible.extend([InputMonitoring(index), InputMute(index)]);
                    }
                }
                if individual && self.value(&input.stereo()) == Some(&Value::Bool(true)) {
                    return None;
                }
                let active = individual || eligible.contains(&Link(leader));
                if active && io == "Mic" && self.value(&preamp.gain_db()) == Some(&Value::Number(0.0)) {
                    return None;
                }
                if tree.panel_reports(&preamp.hi_z()) {
                    match typed(&preamp.hi_z(), "bool")?.value.as_ref()? {
                        Value::Bool(false) => (),
                        Value::Null | Value::Bool(true) if !active => (),
                        _ => return None,
                    }
                }
            }
            if !active_routes.is_empty() && eligible.iter().any(|role| matches!(role, Source(_) | Pad(_) | Link(_))) {
                return None;
            }
            if fields.len() == count || !remaining.is_empty() || (role.is_preamp() && !eligible.contains(&role)) {
                return None;
            }
            preamps = Some(eligible);
        }
        // Every allowed action must appear exactly once, at its own role.
        if self.panel_session.actions != fields.len() {
            return None;
        }
        let mut selected = None;
        for (field, path) in fields {
            let ty = match field {
                Source(_) => "string",
                _ if field.level() => "float",
                _ => "bool",
            };
            let prop = typed(&path, ty)?;
            let action = if mute_only { "mute-on".to_owned() } else { field.key() };
            let marked = match field {
                InputMonitoring(_) | InputMute(_) => prop.extra.get("panel_session")?.as_bool()?,
                _ => tree.panel_reports(&path),
            };
            if !marked || prop.extra.get("panel_action")?.as_str()? != action {
                return None;
            }
            let current = PanelValue::observed(prop.value.as_ref()?, field)?;
            if mute_only && current != PanelValue::Bool(false) {
                return None;
            }
            revision = revision.max(self.path_revision(&path));
            if role == field {
                selected = Some((path, current));
            }
        }
        let (property, current) = selected?;
        Some(PanelOffer {
            serial: self.panel_session.serial,
            movement: self.panel_session.movement,
            grants: self.panel_session.grants,
            revision,
            property,
            nonce: token.to_owned(),
            generation: self.generation,
            tree_revision: self.tree_revision,
            topology_revision: self.topology_revision,
            node_revision: self.node_revision,
            role,
            current,
            mute_only,
            preamps,
            active_routes,
        })
    }

    /// Issue once at the measured baseline. No optimistic edit or automatic retry.
    pub fn request_panel(
        &mut self,
        offer: &PanelOffer,
        target: PanelValue,
        gesture: PanelGesture,
    ) -> Result<PendingPanel> {
        if !target.valid(offer.role)
            || target == offer.current
            || (offer.mute_only && target != PanelValue::Bool(true))
            || self.panel_offer(offer.role).as_ref() != Some(offer)
        {
            return Err(Error::WriteRefused);
        }
        let reply = self.connection().ok_or(Error::NotConnected)?.request_panel(
            offer,
            target,
            gesture.0,
            self.panel_session.updates,
        )?;
        self.panel_session.retire(self.model.tree.value(CONTROLS));
        Ok(PendingPanel { reply, offer: offer.clone(), target, gesture })
    }
}
