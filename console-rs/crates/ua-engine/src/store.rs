//! The engine state the UI binds to, owned by the UI thread.
//!
//! - The UI calls [`Store::drain`] once per frame (and when the network waker fires). It applies
//!   the network task's updates, releases echo holds, flushes the writer, refreshes metadata and
//!   recomputes the topology, and says whether anything changed.
//! - Values are read with [`Store::value`]/[`Store::property`] (paths with or without `/value`).
//!   [`Store::revision`] counts changes; [`Store::changed_since`] lists the paths that changed.
//! - Meters bypass the store entirely: they live in [`Store::meters`], fed by the network thread.
//! - [`Store::topology`] is the derived strip layout; [`Store::topology_revision`] moves only when
//!   it actually changes (a strip is linked, renamed, activated, the cue count changes…).
//! - Writes go through [`Store::set`]/[`Store::commit`]/gestures, gated off by default.

use std::collections::{HashMap, HashSet, VecDeque};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering::Relaxed};
use std::time::{Duration, Instant};

use crate::command::Command;
use crate::connection::{CommandSink, ConnectionState, Endpoint, Engine, EngineHandle, Options, PendingReply, Update};
use crate::error::Result;
use crate::meters::{MeterReading, MeterStore};
use crate::path;
use crate::session::{self, SessionCommand, SessionState};
use crate::subscription::SubscriptionPlan;
use crate::topology::{InsertPaths, Topology};
use crate::tree::{Meta, Property, Snapshot, SnapshotInfo, Tree};
use crate::value::{Json, Value};
use crate::writer::{LocalModel, Writer};

mod insert_changes;
#[cfg(all(feature = "local-socket", target_os = "linux"))]
pub(crate) mod panel;
mod plugin_edits;

#[derive(Clone, Debug, PartialEq)]
pub enum Status {
    /// Nothing loaded.
    Empty,
    /// Showing a snapshot (a file or a disconnected engine's last state); no engine connected.
    Offline(String),
    Connecting(String),
    /// Connected; fetching the tree.
    Loading,
    /// Tree loaded and subscriptions sent; pushes are applied as they arrive.
    Live,
    Reconnecting(String),
    Failed(String),
}

/// Paths changed since a revision (see [`Store::changed_since`]).
#[derive(Clone, Debug, PartialEq)]
pub enum Changes<'a> {
    /// The whole tree was replaced (or the change log no longer reaches that far back).
    All,
    /// Property paths, most recent first, without repeats.
    Paths(Vec<&'a str>),
}

impl Changes<'_> {
    pub fn contains(&self, path: &str) -> bool {
        match self {
            Changes::All => true,
            Changes::Paths(p) => p.contains(&path::property_path(path)),
        }
    }

    pub fn is_empty(&self) -> bool {
        matches!(self, Changes::Paths(p) if p.is_empty())
    }
}

/// Properties whose change alters the strip layout.
const STRUCTURAL: [&str; 13] = [
    "Stereo",
    "Active",
    "IOType",
    "Name",
    "StereoName",
    "ChannelHidden",
    "EnabledByUser",
    "CueBusCount",
    "DeviceName",
    "ID",
    "DeviceOnline",
    "PanelReadOnly",
    "MultiUnitOrder",
];
/// Properties whose change can change other properties' metadata (`48V/enabled`…). A new
/// `EffectName` or `EffectInstance` means the slot's `parameters` subtree was replaced.
/// A change of these re-reads the node's metadata (`48V/enabled` and the like): the Hi-Z jack
/// too, which takes the preamp out of Mic.
const METADATA_TRIGGERS: [&str; 7] = ["Stereo", "IOType", "EffectName", "EffectInstance", "PluginLoadId", "NativeChainId", "HiZ"];

fn plugin_identity(name: &str) -> bool {
    matches!(name, "EffectName" | "EffectInstance" | "PluginLoadId")
}
/// `<device>/inputs/N/preamps/K` + `HiZ` → `<device>/inputs/N` and its pair partner `inputs/N^1`.
fn hi_z_inputs(node: &str, name: &str) -> Option<[String; 2]> {
    if name != "HiZ" {
        return None;
    }
    let (input, _) = node.rsplit_once("/preamps/")?;
    let (device, n) = input.rsplit_once("/inputs/")?;
    let n: u32 = n.parse().ok()?;
    Some([input.to_owned(), format!("{device}/inputs/{}", n ^ 1)])
}
const LOG_CAP: usize = 16_384;
const REFRESH_DELAY: Duration = Duration::from_millis(100);
/// `/UndoRedo`: an int whose `values` are `[{type:"undo"…},{type:"current"…},{type:"redo"…}]`.
pub const UNDO_REDO: &str = "/UndoRedo";
/// The daemon pulses these (true) when a device's clock-source / sample-rate lists change; the
/// lists are then re-read.
const LIST_CHANGED: [(&str, &str); 2] =
    [("/ClockSourceListChanged", "/ClockSource"), ("/SampleRateListChanged", "/SampleRate")];
const MIDI_INPUT_DEVICE: &str = "/MidiInputDevice";
const MIDI_POLL: Duration = Duration::from_secs(1);
/// How long after a gesture the undo list is re-read (Console: 30–90 ms).
const UNDO_VALUES_DELAY: Duration = Duration::from_millis(40);
/// A plug-in parameter on the open-apollo daemon's native host takes a few hundred ms per
/// change (it runs the plug-in's own setter and reads the DSP back), so its echoes trail a
/// drag by more than the echo hold. Its hold lasts until the engine echoes our last write, at
/// most this long after it.
const SLOW_ECHO_CAP: Duration = Duration::from_secs(4);
/// The engine quantizes a plug-in's normalized value (0.70423 echoes as 0.7042).
const SLOW_ECHO_TOLERANCE: f64 = 1e-3;

/// A plug-in insert parameter (`…/effects/<n>/parameters/<k>/…`).
fn slow_echo(path: &str) -> bool {
    path.contains("/effects/") && path.contains("/parameters/")
}

/// Whether `value` is the engine's echo of our write `local` (on a slow path, within the
/// engine's quantization).
fn is_echo(path: &str, value: &Value, local: &Value) -> bool {
    value == local
        || (slow_echo(path)
            && matches!((value.as_f64(), local.as_f64()), (Some(a), Some(b)) if (a - b).abs() <= SLOW_ECHO_TOLERANCE))
}

struct Hold {
    until: Instant,
    /// When we wrote `local` (a slow path's hold ends at most [`SLOW_ECHO_CAP`] after).
    written: Instant,
    /// The engine has echoed `local`.
    echoed: bool,
    /// A recursive GET disagreed with the edit while its echo was held.
    reread_on_release: bool,
    /// The newest engine push seen while held that is not the engine's echo of `local`: applied
    /// at release. None once the engine has echoed `local` (everything held before was older
    /// than our write).
    latest: Option<Value>,
    /// What we wrote.
    local: Value,
}

// The optional native host may attach after the subscription plan was built.
const HOST_LIMITS: [&str; 3] = ["/NativeMaxInstances", "/NativeMaxInserts", "/NativeChainSupported"];

/// Tree plus change tracking and echo holds (what the writer writes into).
struct Model {
    tree: Tree,
    revision: u64,
    log: VecDeque<(u64, String)>,
    log_floor: u64,
    path_revs: HashMap<String, u64>,
    holds: HashMap<String, Hold>,
    echo_hold: Duration,
    topology_dirty: bool,
    refresh_wanted: Vec<String>,
    /// Identity pushes invalidate the old slot or chain until a coherent GET.
    changing_plugins: HashSet<String>,
    /// A session identity property changed: re-read the session lists.
    values_wanted: bool,
    /// `/UndoRedo` changed (another client, the hardware): re-read its list.
    undo_values_wanted: bool,
    /// Properties whose `*ListChanged` flag pulsed: re-read their lists.
    lists_wanted: Vec<&'static str>,
    live: bool,
}

impl Model {
    fn record(&mut self, path: &str) {
        self.revision += 1;
        self.log.push_back((self.revision, path.to_owned()));
        if self.log.len() > LOG_CAP
            && let Some((r, _)) = self.log.pop_front()
        {
            self.log_floor = r;
        }
        match self.path_revs.get_mut(path) {
            Some(r) => *r = self.revision,
            None => {
                self.path_revs.insert(path.to_owned(), self.revision);
            }
        }
    }

    fn set_value(&mut self, path: &str, value: Value) -> bool {
        let pp = path::property_path(path);
        if !self.tree.set_value(pp, value) {
            return false;
        }
        self.record(pp);
        let (node, name) = path::split(pp);
        if plugin_identity(name) {
            // A replacement may reuse every numeric parameter path.
            let prefix = path::join(node, "parameters/");
            self.holds.retain(|p, _| !p.starts_with(&prefix));
        }
        if self.live && (plugin_identity(name) || name == "NativeChainId") {
            self.changing_plugins.insert(node.to_owned());
        }
        if STRUCTURAL.contains(&name) {
            self.topology_dirty = true;
        }
        // The panel observer publishes static input descriptors. Availability
        // arrives in PanelControls. A recursive metadata GET for a physical
        // push can otherwise invalidate the very command being confirmed.
        if self.live && METADATA_TRIGGERS.contains(&name)
            && !(matches!(name, "Stereo" | "IOType" | "HiZ") && pp.starts_with("/devices/0/inputs/")
                && self.tree.is_panel(0) && self.tree.panel_reports(pp))
        {
            match hi_z_inputs(node, name) {
                // `IOType/enabled` and `Stereo/enabled` live on the input, and a Hi-Z jack also
                // stops the pair partner from starting a link (the input's re-read covers the
                // preamp node)
                Some(inputs) => self.refresh_wanted.extend(inputs),
                None => self.refresh_wanted.push(node.to_owned()),
            }
        }
        // Late native attachment adds capabilities to existing titles.
        // They weren't in the initial tree, so no subscription could fire.
        if self.live && pp == "/NativePluginHosting" && self.tree.value(pp) == Some(&Value::Bool(true)) {
            self.refresh_wanted.push("/plugins".into());
        }
        if self.live && session::IDENTITY_PATHS.contains(&pp) {
            self.values_wanted = true;
        }
        if self.live && pp == UNDO_REDO {
            self.undo_values_wanted = true;
        }
        if self.live
            && let Some((_, list)) = LIST_CHANGED.iter().find(|(flag, _)| *flag == pp)
            && self.tree.value(pp).is_some_and(|v| matches!(v, Value::Bool(true)))
        {
            self.lists_wanted.push(list);
        }
        true
    }
}

impl LocalModel for Model {
    fn apply_local(&mut self, path: &str, value: Value) {
        let pp = path::property_path(path).to_owned();
        self.set_value(&pp, value.clone());
        let (latest, reread_on_release) = self.holds.remove(&pp)
            .map(|h| (h.latest, h.reread_on_release))
            .unwrap_or_default();
        let now = Instant::now();
        self.holds.insert(pp, Hold {
            until: now + self.echo_hold,
            written: now,
            echoed: false,
            reread_on_release,
            latest,
            local: value,
        });
    }

    fn is_integral(&self, path: &str) -> bool {
        self.tree.meta(path).is_some_and(Meta::is_integral)
    }

    fn tree(&self) -> &Tree {
        &self.tree
    }
}

struct Simulation {
    stop: Arc<AtomicBool>,
    thread: Option<std::thread::JoinHandle<()>>,
}

impl Drop for Simulation {
    fn drop(&mut self) {
        self.stop.store(true, Relaxed);
        if let Some(t) = self.thread.take() {
            let _ = t.join();
        }
    }
}

/// A write the engine refused.
#[derive(Clone, Debug, PartialEq)]
pub struct Refusal {
    /// The property (`/SampleRate`).
    pub path: String,
    /// The engine's error text ("Unable to set value.").
    pub message: String,
    pub at: Instant,
}

type Waker = Arc<dyn Fn() + Send + Sync>;

/// The engine state the UI binds to. See the module docs.
pub struct Store {
    model: Model,
    writer: Writer,
    default_writes: bool,
    status: Status,
    snapshot_loaded: bool,
    topology: Topology,
    topologies: Vec<Topology>,
    topology_revision: u64,
    tree_revision: u64,
    node_revision: u64,
    info: SnapshotInfo,
    meters: Arc<MeterStore>,
    /// On-demand `<property>/value` subscriptions (plug-in windows), reference counted.
    retained: HashMap<String, u32>,
    handle: Option<EngineHandle>,
    generation: u64,
    #[cfg(all(feature = "local-socket", target_os = "linux"))]
    panel_session: panel::Session,
    plugin_edits: HashMap<String, plugin_edits::Edit>,
    insert_changes: HashMap<String, insert_changes::Change>,
    insert_errors: HashMap<String, String>,
    sink: Option<Box<dyn CommandSink + Send>>,
    subscribed: HashSet<String>,
    refresh_due: HashMap<String, Instant>,
    /// Node, model revision at dispatch and pending recursive reply.
    refresh_inflight: Vec<(String, u64, PendingReply)>,
    host_limits: Option<(u64, PendingReply)>,
    /// `get <property>/values` in flight (session lists).
    values_inflight: Vec<(String, PendingReply)>,
    /// `get <property>/value` in flight: re-reads after the engine refused a write, with the
    /// property's revision when the request went out.
    value_inflight: Vec<(String, u64, PendingReply)>,
    /// Writes the engine refused (`{"path", "error"}` replies), newest last, at most 16.
    refusals: VecDeque<Refusal>,
    /// When to re-read `/UndoRedo/values` after a gesture.
    undo_values_due: Option<Instant>,
    /// Next `/MidiInputDevice/values` poll.
    midi_poll_due: Option<Instant>,
    last_error: Option<String>,
    waker: Option<Waker>,
    simulation: Option<Simulation>,
}

impl Default for Store {
    fn default() -> Self {
        Store::new()
    }
}

impl std::fmt::Debug for Store {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Store")
            .field("status", &self.status)
            .field("revision", &self.model.revision)
            .field("device", &self.info.device)
            .finish()
    }
}

fn sink_of<'a>(
    sink: &'a Option<Box<dyn CommandSink + Send>>,
    handle: &'a Option<EngineHandle>,
) -> Option<&'a dyn CommandSink> {
    if let Some(s) = sink {
        return Some(s.as_ref());
    }
    handle.as_ref().map(|h| h as &dyn CommandSink)
}

impl Store {
    pub fn new() -> Store {
        Store::with_meters(Arc::new(MeterStore::new()))
    }

    /// A store feeding (and reading) an existing meter store.
    pub fn with_meters(meters: Arc<MeterStore>) -> Store {
        Store {
            model: Model {
                tree: Tree::new(),
                revision: 0,
                log: VecDeque::new(),
                log_floor: 0,
                path_revs: HashMap::new(),
                holds: HashMap::new(),
                echo_hold: Duration::from_millis(350),
                topology_dirty: false,
                refresh_wanted: Vec::new(),
                changing_plugins: HashSet::new(),
                values_wanted: false,
                undo_values_wanted: false,
                lists_wanted: Vec::new(),
                live: false,
            },
            writer: Writer::default(),
            default_writes: false,
            status: Status::Empty,
            snapshot_loaded: false,
            topology: Topology::default(),
            topologies: Vec::new(),
            topology_revision: 0,
            tree_revision: 0,
            node_revision: 0,
            info: SnapshotInfo::default(),
            meters,
            retained: HashMap::new(),
            handle: None,
            generation: 0,
            #[cfg(all(feature = "local-socket", target_os = "linux"))]
            panel_session: panel::Session::default(),
            plugin_edits: HashMap::new(),
            insert_changes: HashMap::new(),
            insert_errors: HashMap::new(),
            sink: None,
            subscribed: HashSet::new(),
            refresh_due: HashMap::new(),
            refresh_inflight: Vec::new(),
            host_limits: None,
            values_inflight: Vec::new(),
            value_inflight: Vec::new(),
            refusals: VecDeque::new(),
            undo_values_due: None,
            midi_poll_due: None,
            last_error: None,
            waker: None,
            simulation: None,
        }
    }

    /// A store showing a snapshot offline.
    pub fn from_snapshot(snapshot: Snapshot) -> Store {
        let mut s = Store::new();
        s.load(snapshot);
        s
    }

    // MARK: Reading

    pub fn status(&self) -> &Status {
        &self.status
    }

    pub fn tree(&self) -> &Tree {
        &self.model.tree
    }

    /// Current value (`/a/Mute` or `/a/Mute/value`).
    /// Meter values here belong to the tree snapshot. Use
    /// [`MeterStore::reading_if_available`] for live meter levels.
    pub fn value(&self, path: &str) -> Option<&Value> {
        self.model.tree.value(path)
    }

    pub fn property(&self, path: &str) -> Option<&Property> {
        self.model.tree.property(path)
    }

    pub fn meta(&self, path: &str) -> Option<&Meta> {
        self.model.tree.meta(path)
    }

    pub fn topology(&self) -> &Topology {
        &self.topology
    }

    /// Per-device topology in cascade order, preserving complete device paths.
    pub fn topologies(&self) -> &[Topology] {
        &self.topologies
    }

    pub fn topology_for_device(&self, device: usize) -> Option<&Topology> {
        self.topologies.iter().find(|t| t.device == device)
    }

    /// Bumped only when the topology actually changes.
    pub fn topology_revision(&self) -> u64 {
        self.topology_revision
    }

    /// Bumped each time a whole tree is installed.
    pub fn tree_revision(&self) -> u64 {
        self.tree_revision
    }

    /// Bumped each time a subtree is re-read ([`Store::refresh`], a plug-in swapped in a slot…).
    pub fn node_revision(&self) -> u64 {
        self.node_revision
    }

    /// Bumped on every value change (local or pushed) and every tree install.
    pub fn revision(&self) -> u64 {
        self.model.revision
    }

    /// Whether a plug-in load into `slot` is still in flight: the daemon publishes `Status`
    /// "Loading" while it loads ("Preparing plug-in…" when it must first learn the plug-in), or (a daemon without it) `Power` is still the empty slot's false
    /// and older than the plug-in name: UA's engine and the daemon turn `Power` true when the
    /// plug-in runs (seconds for a native load). A name that is empty is no load.
    pub fn insert_loading(&self, slot: &InsertPaths) -> bool {
        let named = self.value(&slot.effect_name()).and_then(Value::as_str).is_some_and(|n| !n.is_empty());
        let powered = self.value(&slot.power()).and_then(Value::as_bool) != Some(false);
        named
            && (self.value(&slot.status()).and_then(Value::as_str).is_some_and(|s| s == "Loading" || s.starts_with("Preparing"))
                || (!powered && self.path_revision(&slot.effect_name()) > self.path_revision(&slot.power())
                    // Power can remain false through an entire native load.
                    // A confirmed, owned slot is then bypassed, not loading.
                    && (self.path_revision(&slot.effect_name()) > self.path_revision(&slot.effect_instance())
                        || self.model.changing_plugins.contains(&slot.base)
                        || self.owned_plugin_load(slot).is_none())))
    }

    /// The revision at which `path` last changed (0 if it has not changed since the tree was
    /// installed).
    pub fn path_revision(&self, path: &str) -> u64 {
        self.model.path_revs.get(path::property_path(path)).copied().unwrap_or(0)
    }

    /// A push after the echo disagrees with a held local value. A gesture
    /// can yield to that edit before the echo hold updates the visible tree.
    pub fn held_conflict(&self, path: &str) -> bool {
        self.model.holds.get(path::property_path(path)).is_some_and(|h| h.echoed && h.latest.is_some())
    }

    /// Paths changed after revision `rev`.
    pub fn changed_since(&self, rev: u64) -> Changes<'_> {
        if rev < self.model.log_floor {
            return Changes::All;
        }
        let mut seen = HashSet::new();
        let mut out = Vec::new();
        for (r, p) in self.model.log.iter().rev() {
            if *r <= rev {
                break;
            }
            if seen.insert(p.as_str()) {
                out.push(p.as_str());
            }
        }
        Changes::Paths(out)
    }

    pub fn info(&self) -> &SnapshotInfo {
        &self.info
    }

    pub fn device_name(&self) -> Option<&str> {
        self.info.device.as_deref()
    }

    pub fn engine_version(&self) -> Option<&str> {
        self.info.engine_version.as_deref()
    }

    pub fn meters(&self) -> &Arc<MeterStore> {
        &self.meters
    }

    /// Shortcut for `meters().reading(key)`.
    pub fn meter(&self, key: &str) -> MeterReading {
        self.meters.reading(key)
    }

    pub fn connection(&self) -> Option<&EngineHandle> {
        self.handle.as_ref()
    }

    /// Paths subscribed on the current connection.
    pub fn subscribed_paths(&self) -> &HashSet<String> {
        &self.subscribed
    }

    /// Clear the previous failure when starting an explicit retry.
    pub fn clear_error(&mut self) {
        if self.last_error.take().is_some() {
            self.model.revision += 1;
        }
    }

    pub fn last_error(&self) -> Option<&str> {
        self.last_error.as_deref()
    }

    /// How long engine pushes for a path are held back after a local write, so a drag is not
    /// pulled back by echoes of its own earlier values (350 ms). The latest held value is applied
    /// after.
    pub fn set_echo_hold(&mut self, hold: Duration) {
        self.model.echo_hold = hold;
    }

    /// When [`Store::drain`] next has timed work (a writer flush, an echo-hold release, a
    /// metadata refresh). A UI that sleeps between events should wake by then.
    pub fn next_deadline(&self) -> Option<Instant> {
        let holds = self.model.holds.values().map(|h| h.until);
        let refresh = self.refresh_due.iter().filter(|(node, _)| !self.refresh_busy(node)).map(|(_, t)| *t);
        let inflight = (!self.insert_changes.is_empty() || self.host_limits.is_some() || !self.refresh_inflight.is_empty() || !self.value_inflight.is_empty())
            .then(|| Instant::now() + Duration::from_millis(50));
        holds
            .chain(refresh)
            .chain(self.undo_values_due)
            .chain(self.midi_poll_due)
            .chain(self.writer.deadline())
            .chain(inflight)
            .min()
    }

    // MARK: Snapshots

    /// Shows a snapshot offline (disconnects first).
    pub fn load(&mut self, snapshot: Snapshot) {
        self.disconnect();
        let source = snapshot.info.source.clone().unwrap_or_else(|| "snapshot".into());
        self.meters.seed(&snapshot.tree);
        self.install(snapshot.tree, snapshot.info);
        self.status = Status::Offline(source);
        self.snapshot_loaded = true;
    }

    /// An explicitly opened document, even if its arbitrary source label
    /// happens to be the same as a live connection's disconnect message.
    pub fn is_snapshot(&self) -> bool {
        self.snapshot_loaded && matches!(self.status, Status::Offline(_))
    }

    pub fn load_snapshot(&mut self, path: impl AsRef<std::path::Path>) -> Result<()> {
        self.load(Snapshot::load(path)?);
        Ok(())
    }

    /// The current state as a snapshot (values include every push received so far).
    pub fn snapshot(&self, trimmed: bool) -> Snapshot {
        let mut info = self.info.clone();
        info.captured = Some(crate::iso8601_now());
        let tree = if trimmed { self.model.tree.trimmed(false) } else { self.model.tree.clone() };
        Snapshot::new(tree, info)
    }

    pub fn save_snapshot(&self, path: impl AsRef<std::path::Path>, trimmed: bool, pretty: bool) -> Result<()> {
        self.snapshot(trimmed).save(path, pretty)
    }

    // MARK: Live connection

    /// Connects (read-only unless `options.allow_writes`), loads the tree, then subscribes per
    /// strip. Reconnects with backoff and reloads on every reconnect.
    pub fn connect(&mut self, endpoint: Endpoint, mut options: Options) {
        self.disconnect();
        self.snapshot_loaded = false;
        options.load_tree = true;
        #[cfg(all(feature = "local-socket", target_os = "linux"))]
        {
            self.panel_session.new_connection();
            if options.local_transport() {
                self.set_writes_enabled(false);
                self.flush();
            }
        }
        self.status = Status::Connecting(endpoint.to_string());
        let handle = Engine::connect_with_meters(endpoint, options, self.meters.clone());
        if let Some(w) = &self.waker {
            let w = w.clone();
            handle.set_waker(move || w());
        }
        self.handle = Some(handle);
    }

    pub fn disconnect(&mut self) {
        self.handle = None;
        self.mark_disconnected();
        if self.status == Status::Live
            || matches!(self.status, Status::Connecting(_) | Status::Loading | Status::Reconnecting(_))
        {
            self.status = Status::Offline("disconnected".into());
        }
    }

    fn mark_disconnected(&mut self) {
        self.subscribed.clear();
        self.model.live = false;
        self.discard_pending_reads();
    }

    // Neither delayed echoes nor read replies belong to the next tree, even
    // if the replacement has exactly the same property names.
    fn discard_pending_reads(&mut self) {
        self.plugin_edits.clear();
        self.insert_changes.clear();
        self.insert_errors.clear();
        self.model.changing_plugins.clear();
        self.model.holds.clear();
        self.model.refresh_wanted.clear();
        self.model.values_wanted = false;
        self.model.undo_values_wanted = false;
        self.model.lists_wanted.clear();
        self.refresh_due.clear();
        self.refresh_inflight.clear();
        self.host_limits = None;
        self.value_inflight.clear();
        self.values_inflight.clear();
        self.undo_values_due = None;
        self.midi_poll_due = None;
    }

    /// Called from the network thread whenever updates are queued (e.g. to wake a winit event
    /// loop). Applies to the current and future connections.
    pub fn set_waker(&mut self, waker: impl Fn() + Send + Sync + 'static) {
        let w: Waker = Arc::new(waker);
        if let Some(h) = &self.handle {
            let w = w.clone();
            h.set_waker(move || w());
        }
        self.waker = Some(w);
    }

    /// Replaces the command sink the writer uses (normally the connection). For tests.
    pub fn set_sink(&mut self, sink: impl CommandSink + Send + 'static) {
        self.sink = Some(Box::new(sink));
    }

    /// Applies everything that is due. Returns true when anything visible changed (values,
    /// topology or status). Call once per frame.
    pub fn drain(&mut self) -> bool {
        let rev = self.model.revision;
        let topo = self.topology_revision;
        let status = self.status.clone();
        let edits = self.completed_plugin_edits();
        self.poll_insert_changes();
        let updates: Vec<Update> = match &self.handle {
            Some(h) => h.updates().try_iter().collect(),
            None => Vec::new(),
        };
        for u in updates {
            self.handle_update(u);
        }
        let now = Instant::now();
        self.release_holds(now);
        self.writer.poll(now, &self.model, sink_of(&self.sink, &self.handle));
        self.finish_plugin_edits(edits);
        self.poll_refresh(now);
        self.retire_plugin_readbacks();
        self.poll_values();
        self.poll_rereads();
        if self.model.topology_dirty {
            self.recompute_topology();
        }
        self.model.revision != rev || self.topology_revision != topo || self.status != status
    }

    fn handle_update(&mut self, update: Update) {
        match update {
            Update::State(s) => match s {
                ConnectionState::Connecting => {
                    let ep = self.handle.as_ref().map(|h| h.endpoint().to_string()).unwrap_or_default();
                    self.status = Status::Connecting(ep);
                }
                ConnectionState::Loading => self.status = Status::Loading,
                ConnectionState::Ready => {}
                ConnectionState::BackingOff { delay, reason, .. } => {
                    self.mark_disconnected();
                    self.status = Status::Reconnecting(format!("{reason} — retry in {:.1} s", delay.as_secs_f64()));
                }
                ConnectionState::Failed(r) => {
                    self.mark_disconnected();
                    self.last_error = Some(r.clone());
                    self.status = Status::Failed(r);
                }
                ConnectionState::Closed | ConnectionState::Idle => {
                    self.mark_disconnected();
                    self.status = Status::Offline("disconnected".into());
                }
            },
            Update::Tree { tree, info, generation } => {
                self.install(*tree, info);
                self.generation = generation;
                self.status = Status::Live;
                self.model.live = true;
                self.sync_subscriptions();
            }
            Update::Values(values) => {
                let now = Instant::now();
                for (p, v) in values {
                    #[cfg(all(feature = "local-socket", target_os = "linux"))]
                    if panel::binding_path(&p) {
                        self.panel_session.updates += 1;
                    }
                    self.apply_push(&p, v, now);
                }
            }
            Update::Error { path, message } => {
                let property = path::property_path(path.split('?').next().unwrap_or(&path)).to_owned();
                let (node, field) = path::split(&property);
                // Failed loads must not leave the optimistic name/parameter tree on screen:
                // after the generic refusal handling, re-read the whole slot, read-only.
                let failed_load = (field == "EffectName"
                    && node.starts_with("/devices/")
                    && node.rsplit_once("/effects/").is_some_and(|(_, slot)| slot.parse::<u32>().is_ok()))
                .then(|| node.to_owned());
                self.refused(&path, message);
                if let Some(node) = failed_load {
                    self.refresh(&node);
                }
            }
            Update::Other(_) => {}
        }
    }

    /// An engine error reply. For a property this client writes (a `set` the engine refused:
    /// a sample rate the driver does not take, a clock source the unit does not offer), the
    /// optimistic local value must not stay: the echo hold is dropped (a value the engine pushed
    /// meanwhile lands at once) and the property is re-read (`get <prop>/value`), so the UI
    /// shows what the engine has. Console itself only snaps back on a value push; the open-apollo
    /// daemon sends one before its error, a UA engine may not.
    fn refused(&mut self, path: &str, message: String) {
        self.last_error = Some(format!("{message} ({path})"));
        self.model.revision += 1;
        let prop = path::property_path(path.split('?').next().unwrap_or(path)).to_owned();
        if !self.model.tree.has_property(&prop) {
            log::debug!("engine error {path}: {message}");
            return;
        }
        log::info!("engine refused {prop}: {message}");
        self.refusals.push_back(Refusal { path: prop.clone(), message, at: Instant::now() });
        while self.refusals.len() > 16 {
            self.refusals.pop_front();
        }
        let mut props = vec![prop.clone()];
        // The local dB read-out of a tapered control (FaderLevel for FaderLevelTapered).
        if let Some((companion, _)) = crate::writer::companion(&prop, 0.0) {
            props.push(companion);
        }
        for p in props {
            if let Some(Hold { latest: Some(v), .. }) = self.model.holds.remove(&p) {
                self.model.set_value(&p, v);
            }
            self.reread(&p);
        }
        if self.model.topology_dirty {
            self.recompute_topology();
        }
    }

    /// Re-reads a property's value (read-only `get <prop>/value`); the reply replaces the local
    /// value in a later [`Store::drain`] unless the property changed since (a newer local write
    /// or engine push wins). False when not live.
    pub fn reread(&mut self, property: &str) -> bool {
        let prop = path::property_path(property).to_owned();
        if self.status != Status::Live || !self.model.tree.has_property(&prop) {
            return false;
        }
        let Some(handle) = &self.handle else { return false };
        let rev = self.path_revision(&prop);
        // A request sent before the last edit cannot confirm it. Its reply
        // will be discarded by poll_rereads, so coalesce only this revision.
        if !self.value_inflight.iter().any(|(p, r, _)| *p == prop && *r == rev) {
            let reply = handle.request(&path::value_path(&prop), false);
            self.value_inflight.push((prop, rev, reply));
        }
        true
    }

    fn poll_rereads(&mut self) {
        let private = self.local_transport();
        let mut done = Vec::new();
        self.value_inflight.retain(|(prop, rev, reply)| match reply.try_take() {
            None => true,
            Some(Ok(msg)) => {
                // A matching request number alone cannot bind a physical
                // control to a measured value from a different output.
                if private && msg.path != path::value_path(prop) {
                    return false;
                }
                done.push((prop.clone(), *rev, msg.value().unwrap_or(Value::Null)));
                false
            }
            Some(Err(e)) => {
                log::debug!("re-read of {prop} failed: {e}");
                false
            }
        });
        for (prop, rev, v) in done {
            // Replies are read apart from the push stream: a value written or pushed after the
            // request is newer than the reply.
            if v != Value::Null && self.path_revision(&prop) == rev {
                self.model.holds.remove(&prop);
                // A private readback is an observation too. Retire a replaced
                // grant and account for physical movement before publishing it.
                #[cfg(all(feature = "local-socket", target_os = "linux"))]
                if self.local_transport() {
                    self.panel_session.observe(&prop, self.model.tree.value(&prop), &v);
                }
                self.model.set_value(&prop, v);
            }
        }
        if self.model.topology_dirty {
            self.recompute_topology();
        }
    }

    /// The writes the engine refused, newest last (at most 16).
    pub fn refusals(&self) -> impl Iterator<Item = &Refusal> {
        self.refusals.iter()
    }

    /// Applies pushed values as if they came from the engine (echo holds apply), then recomputes
    /// the topology if needed. For tests and simulations; live pushes arrive through `drain`.
    pub fn apply(&mut self, values: impl IntoIterator<Item = (String, Value)>) {
        let now = Instant::now();
        for (p, v) in values {
            self.apply_push(&p, v, now);
        }
        if self.model.topology_dirty {
            self.recompute_topology();
        }
    }

    fn apply_push(&mut self, path: &str, value: Value, now: Instant) {
        #[cfg(all(feature = "local-socket", target_os = "linux"))]
        self.panel_session.observe(path::property_path(path), self.model.tree.value(path), &value);
        let pp = path::property_path(path);
        if let Some(h) = self.model.holds.get_mut(pp)
            && h.until > now
        {
            // The engine's echo of our own write: the engine has caught up, so a push held
            // before it was older than the write and must not come back at release.
            if is_echo(pp, &value, &h.local) {
                h.latest = None;
                h.echoed = true;
                if slow_echo(pp) {
                    // Show the engine's (quantized) value and stop holding: nothing older follows.
                    self.model.holds.remove(pp);
                    self.model.set_value(pp, value);
                }
            } else {
                h.latest = Some(value);
            }
            return;
        }
        self.model.set_value(pp, value);
    }

    fn release_holds(&mut self, now: Instant) {
        let expired: Vec<String> =
            self.model.holds.iter().filter(|(_, h)| h.until <= now).map(|(k, _)| k.clone()).collect();
        for p in expired {
            // A slow path whose engine has not caught up yet: its pushes are still older values
            // of the drag. Keep the user's position until the echo (or the cap).
            if let Some(h) = self.model.holds.get_mut(&p)
                && slow_echo(&p)
                && !h.echoed
                && now < h.written + SLOW_ECHO_CAP
            {
                h.until = h.written + SLOW_ECHO_CAP;
                continue;
            }
            let Some(hold) = self.model.holds.remove(&p) else { continue };
            if let Some(v) = hold.latest {
                // Show the last held push while checking for a slow or missing echo.
                self.model.set_value(&p, v);
            } else if !hold.reread_on_release {
                continue;
            }
            self.reread(&p);
        }
    }

    fn install(&mut self, tree: Tree, info: SnapshotInfo) {
        self.snapshot_loaded = false;
        let mut info = info;
        if let Some(v) = tree.value("/Version").and_then(Value::as_str) {
            info.engine_version = Some(v.to_owned());
        }
        if let Some(d) = tree.value("/devices/0/DeviceName").and_then(Value::as_str) {
            info.device = Some(d.to_owned());
        }
        self.info = info;
        let m = &mut self.model;
        #[cfg(all(feature = "local-socket", target_os = "linux"))]
        {
            self.panel_session.retire(m.tree.value("/devices/0/PanelControls"));
            self.panel_session.index_actions(&tree);
        }
        m.tree = tree;
        m.revision += 1;
        m.log.clear();
        m.log_floor = m.revision;
        m.path_revs.clear();
        self.discard_pending_reads();
        self.tree_revision += 1;
        self.recompute_topology();
    }

    fn recompute_topology(&mut self) {
        self.model.topology_dirty = false;
        let tree = &self.model.tree;
        let mut devices = tree.indices("/devices");
        devices.sort_by_key(|d| {
            (tree.value(&format!("/devices/{d}/MultiUnitOrder")).and_then(Value::as_i64).unwrap_or(*d as i64), *d)
        });
        let all: Vec<Topology> = devices.iter().map(|d| Topology::new(tree, *d)).collect();
        // Keep one primary control-room/bus model; do not guess how a cascade
        // shares aux/monitor ownership. Inputs are grouped by cascade order.
        let mut t = all.first().cloned().unwrap_or_else(|| Topology::new(tree, 0));
        t.all_inputs = all.iter().flat_map(|d| d.all_inputs.iter().cloned()).collect();
        t.inputs = all.iter().flat_map(|d| d.inputs.iter().cloned()).collect();
        if t != self.topology || all != self.topologies {
            self.topology = t;
            self.topologies = all;
            self.topology_revision += 1;
        }
        self.info.device = self.topology.device_name.clone();
        self.sync_subscriptions();
    }

    /// Sends `subscribe mode=multi` and the per-strip batches not yet sent; unsubscribes paths no
    /// longer wanted (one by one: the engine ignores batch unsubscribe). Read-only commands only.
    fn sync_subscriptions(&mut self) {
        if self.status != Status::Live {
            return;
        }
        let Some(handle) = &self.handle else { return };
        let plan = SubscriptionPlan::for_devices(&self.topologies, &self.model.tree);
        if self.subscribed.is_empty() {
            let _ = handle.send(Command::SubscribeMulti);
        }
        let mut desired: HashSet<&str> = HashSet::new();
        for batch in &plan.batches {
            desired.extend(batch.paths.iter().map(String::as_str));
            let new: Vec<String> = batch.paths.iter().filter(|p| !self.subscribed.contains(*p)).cloned().collect();
            if new.is_empty() {
                continue;
            }
            if handle.send(Command::SubscribeBatch(new.clone())).is_ok() {
                self.subscribed.extend(new);
            }
        }
        let mut extra: Vec<String> =
            self.retained.keys().filter(|p| self.model.tree.has_property(p)).cloned().collect();
        extra.sort();
        desired.extend(extra.iter().map(String::as_str));
        let new_extra: Vec<String> = extra.iter().filter(|p| !self.subscribed.contains(*p)).cloned().collect();
        if !new_extra.is_empty() && handle.send(Command::SubscribeBatch(new_extra.clone())).is_ok() {
            self.subscribed.extend(new_extra);
        }
        let stale: Vec<String> = self.subscribed.iter().filter(|p| !desired.contains(p.as_str())).cloned().collect();
        for p in stale {
            let _ = handle.send(Command::Unsubscribe(p.clone()));
            self.subscribed.remove(&p);
        }
    }

    // MARK: On-demand subscriptions and refreshes

    /// Keeps extra properties subscribed (read-only), e.g. a plug-in's parameters while its
    /// window is open. Counted: balance each call with [`Store::release_subscriptions`]. Survives
    /// reconnects; paths the tree does not contain are subscribed once they appear.
    pub fn retain_subscriptions<S: AsRef<str>>(&mut self, paths: &[S]) {
        for p in paths {
            *self.retained.entry(path::value_path(p.as_ref())).or_insert(0) += 1;
        }
        self.sync_subscriptions();
    }

    pub fn release_subscriptions<S: AsRef<str>>(&mut self, paths: &[S]) {
        for p in paths {
            let key = path::value_path(p.as_ref());
            if let Some(n) = self.retained.get_mut(&key) {
                *n -= 1;
                if *n == 0 {
                    self.retained.remove(&key);
                }
            }
        }
        self.sync_subscriptions();
    }

    /// Paths currently held by [`Store::retain_subscriptions`] (`<property>/value`).
    pub fn retained_subscriptions(&self) -> impl Iterator<Item = &str> {
        self.retained.keys().map(String::as_str)
    }

    /// Re-reads a subtree with a read-only `get <node>?recursive=1` on the next
    /// [`Store::drain`]; [`Store::node_revision`] moves when it lands. Returns false offline.
    pub fn refresh(&mut self, node: &str) -> bool {
        if self.status != Status::Live || self.handle.is_none() {
            return false;
        }
        self.refresh_due.insert(node.to_owned(), Instant::now());
        true
    }

    // An input GET also replaces its insert slots. Do not let a delayed
    // parent replace a newer child (or vice versa). Other inputs can run
    // concurrently, including e.g. inputs/1 and inputs/10.
    fn refresh_busy(&self, node: &str) -> bool {
        fn contains(parent: &str, path: &str) -> bool {
            parent == "/" || path.strip_prefix(parent).is_some_and(|tail| tail.is_empty() || tail.starts_with('/'))
        }
        self.refresh_inflight.iter().any(|(other, _, _)| contains(other, node) || contains(node, other))
    }

    // A nonrecursive GET of the root brings in late properties. Merge only
    // missing host metadata. Replacing the root would erase all device nodes.
    fn poll_host_limits(&mut self) {
        let Some((revision, reply)) = self.host_limits.as_mut() else { return };
        let Some(result) = reply.try_take() else { return };
        let revision = *revision;
        self.host_limits = None;
        let Ok(msg) = result else { return };
        if msg.path != "/" || self.path_revision("/NativePluginHosting") != revision
            || self.value("/NativePluginHosting") != Some(&Value::Bool(true)) {
            return;
        }
        let Some(root) = msg.data else { return };
        let tree = Tree::from_node(&root);
        let optional = ["/NativeReplacementSupported", "/NativeRecordTapSupported", "/NativeUnisonSupported",
                        "/NativeDelayCompSupported", "/NativeMonoOnly"];
        for path in HOST_LIMITS.into_iter().chain(optional) {
            if !self.model.tree.has_property(path) && let Some(prop) = tree.property(path) {
                self.model.tree.set_property(path, prop.clone());
                self.model.record(path);
            }
        }
        self.sync_subscriptions();
    }

    /// Schedules and completes read-only metadata refreshes (`get <node>?recursive=1` after an
    /// `IOType` or `Stereo` change refreshes `48V/enabled` and the like).
    fn poll_refresh(&mut self, now: Instant) {
        for node in self.model.refresh_wanted.drain(..) {
            // Coalesce a change during an earlier GET into one follow-up.
            self.refresh_due.entry(node).or_insert(now + REFRESH_DELAY);
        }
        if self.status != Status::Live {
            self.refresh_due.clear();
            self.refresh_inflight.clear();
            self.host_limits = None;
            return;
        }
        self.poll_host_limits();
        let mut done = Vec::new();
        self.refresh_inflight.retain(|(node, sent, reply)| {
            let Some(result) = reply.try_take() else { return true };
            done.push((node.clone(), *sent, result));
            false
        });
        for (node, sent, result) in done {
            let checking = self.checking_insert(&node, sent);
            let exact = checking || self.local_transport();
            let applied = match result {
                Ok(msg) if !exact || msg.path == node => {
                    if let Some(data) = msg.data && (!exact || data.is_object()) {
                        if !self.apply_subtree(&node, sent, &data) {
                            // A newer push already scheduled a fresh GET.
                            // Keep the command pending through that read.
                            continue;
                        }
                        true
                    } else { false }
                }
                Ok(_) => false,
                Err(e) => {
                    log::debug!("metadata refresh of {node} failed: {e}");
                    false
                }
            };
            if checking {
                self.finish_insert_change(&node, applied);
            }
        }
        let Some(handle) = &self.handle else {
            self.refresh_due.clear();
            return;
        };
        let due: Vec<String> = self.refresh_due.iter().filter(|(_, t)| **t <= now).map(|(k, _)| k.clone()).collect();
        for node in due {
            if self.refresh_busy(&node) {
                continue;
            }
            self.refresh_due.remove(&node);
            if node == "/plugins" && self.value("/NativePluginHosting") == Some(&Value::Bool(true))
                && HOST_LIMITS.iter().any(|p| !self.model.tree.has_property(p)) {
                self.host_limits = Some((self.path_revision("/NativePluginHosting"), handle.request("/", false)));
            }
            let reply = handle.request(&node, true);
            self.refresh_inflight.push((node, self.model.revision, reply));
        }
    }

    /// False when a newer push made this reply stale and we queued a fresh GET.
    fn apply_subtree(&mut self, node: &str, sent: u64, data: &crate::value::Json) -> bool {
        let prefix = path::join(node, "");
        let before: HashMap<String, Property> = self
            .model
            .tree
            .properties()
            .filter(|(p, _)| p.starts_with(&prefix))
            .map(|(p, v)| (p.to_owned(), v.clone()))
            .collect();
        // A Link click after an IOType GET would otherwise be undone by
        // its old Stereo value. A changed input mode or effect invalidates
        // the metadata as well as the value, so fetch a coherent subtree.
        // A tree from before a device rebound cannot certify current loads,
        // even when it contains the same numeric handles.
        let binding_changed = node.split_once("/inputs/").is_some_and(|(device, rest)| {
            let input = rest.split('/').next().unwrap();
            ["/NativePluginHosting", &format!("{device}/DeviceOnline"),
             &format!("{device}/inputs/{input}/Active"), &format!("{device}/inputs/{input}/Stereo")]
                .iter().any(|p| self.path_revision(p) > sent)
        });
        if binding_changed || before.keys().any(|p| {
            let (parent, name) = path::split(p);
            self.path_revision(p) > sent
                && (METADATA_TRIGGERS.contains(&name)
                    // A newer push must not supply the tap missing from a guarded readback.
                    || (name == "RecordPreEffects" && self.checking_insert(node, sent))
                    || (name == "Status" && before.contains_key(&path::join(parent, "EffectName"))))
        }) {
            self.refresh_due.entry(node.to_owned()).or_insert_with(Instant::now);
            return false;
        }
        self.model.tree.insert_node(data, node);
        // A recursive reply can be the first report of a plug-in swap.
        // Compare identities before restoring any held values.
        let replaced: HashSet<_> = before
            .iter()
            .filter_map(|(p, old)| {
                let (slot, name) = path::split(p);
                (plugin_identity(name) && old.value.as_ref() != self.model.tree.value(p))
                    .then_some(slot)
            })
            .collect();
        let changing = &mut self.model.changing_plugins;
        changing.retain(|slot| slot != node && !slot.starts_with(&prefix));
        // Keep newer pushes and writes, including values pushed for paths
        // absent from the reply. Still take the refreshed ranges and flags.
        for (p, prop) in &before {
            if self.path_revision(p) <= sent && !self.model.holds.contains_key(p) {
                continue;
            }
            if let Some((slot, _)) = p.split_once("/parameters/")
                && (replaced.contains(slot) || !self.model.tree.has_property(p))
            {
                // Discard any queued echo too, or release_holds would
                // later recreate the deleted control.
                self.model.holds.remove(p);
                continue;
            }
            if !self.model.tree.has_property(p) {
                // Hidden gain on an input that is still present.
                if self.model.tree.node(path::split(p).0).is_some() {
                    self.model.tree.set_property(p, prop.clone());
                }
            } else if let Some(value) = &prop.value {
                // An edit can be silently ignored or still be in progress. Confirm it
                // after the hold even if no push ever arrives. For a structural edit
                // the ranges and flags may also be stale, so re-read the whole node.
                if let Some(hold) = self.model.holds.get_mut(p)
                    && self.model.tree.value(p) != Some(value)
                {
                    if METADATA_TRIGGERS.contains(&path::split(p).1) {
                        self.refresh_due.entry(node.to_owned()).or_insert(hold.until);
                    } else {
                        hold.reread_on_release = true;
                    }
                }
                self.model.tree.set_value(p, value.clone());
            }
        }
        // A slot the daemon reports as still loading (`Status` "Loading" / "Preparing…") keeps the
        // plug-in name this client set: the daemon's name there is the previous state until the
        // load commits.
        for (p, prop) in &before {
            let Some(slot) = p.strip_suffix("/EffectName") else { continue };
            let loading = self
                .model
                .tree
                .value(&format!("{slot}/Status"))
                .and_then(Value::as_str)
                .is_some_and(|s| s == "Loading" || s.starts_with("Preparing"));
            let ours = prop.value.as_ref().and_then(Value::as_str).is_some_and(|n| !n.is_empty());
            if loading && ours {
                self.model.tree.set_property(p, prop.clone());
            }
        }
        let mut changed = Vec::new();
        let mut instances = Vec::new();
        for (p, value) in self.model.tree.properties().filter(|(p, _)| p.starts_with(&prefix)) {
            if let Some(slot) = p.strip_suffix("/EffectInstance") {
                instances.push((slot.to_owned(), before.get(p) != Some(value)));
            } else if before.get(p) != Some(value) {
                changed.push(p.to_owned());
            }
        }
        changed.extend(before.keys().filter(|p| !self.model.tree.has_property(p)).cloned());
        for p in changed {
            // Compare only after restoring newer pushes. A subtree refresh
            // can also withdraw a grant by removing the property entirely.
            #[cfg(all(feature = "local-socket", target_os = "linux"))]
            if self.local_transport() && panel::binding_path(&p) {
                let old = before.get(&p).and_then(|prop| prop.value.as_ref());
                self.panel_session.observe(&p, old, self.model.tree.value(&p).unwrap_or(&Value::Null));
            }
            self.model.record(&p);
        }
        // A GET is coherent. Publish handles last, just like live pushes.
        // A changed identity may reuse a handle without changing its value.
        for (slot, changed) in instances {
            let p = path::join(&slot, "EffectInstance");
            let revision = self.path_revision(&p);
            let held = ["EffectInstance", "EffectName", "Status", "PluginLoadId"].iter()
                .any(|name| self.model.holds.contains_key(&path::join(&slot, name)));
            if changed || (!held
                && ["EffectName", "Status"].iter().any(|name| self.path_revision(&path::join(&slot, name)) > revision))
            {
                self.model.record(&p);
            }
        }
        #[cfg(all(feature = "local-socket", target_os = "linux"))]
        self.panel_session.index_actions(&self.model.tree);
        self.node_revision += 1;
        self.recompute_topology();
        true
    }

    // MARK: Writing

    pub fn writer(&self) -> &Writer {
        &self.writer
    }

    /// Writer configuration (`writes_enabled`, `interval`, `auto_flush`, `updates_companions`).
    pub fn writer_mut(&mut self) -> &mut Writer {
        &mut self.writer
    }

    fn local_transport(&self) -> bool {
        self.connection().is_some_and(|h| h.options().local_transport())
    }

    pub fn set_writes_enabled(&mut self, enabled: bool) {
        let enabled = enabled && !self.local_transport();
        if !enabled {
            self.cancel_queued_plugin_edits();
        }
        self.writer.writes_enabled = enabled;
    }

    /// Opens or closes both write gates: the writer's and the connection's (which
    /// [`Options::allow_writes`] set at connect). The user's WRITES switch.
    pub fn set_engine_writes(&mut self, enabled: bool) {
        self.set_writes_enabled(enabled);
        if let Some(h) = &self.handle {
            h.set_allow_writes(enabled);
        }
    }

    /// Sets a property (`/a/FaderLevelTapered` or `/a/FaderLevelTapered/value`): the local value
    /// moves now, the wire write is coalesced (latest per path, ~60 Hz).
    pub fn set(&mut self, path: &str, value: impl Into<Value>) {
        if self.local_transport() { return; }
        if self.default_writes {
            self.writer.reset(&mut self.model, path, value.into());
        } else {
            self.writer.set(&mut self.model, path, value.into());
        }
        if self.model.topology_dirty {
            self.recompute_topology();
        }
    }

    /// While on, [`set`](Self::set) resets instead: the value shows locally and the wire carries
    /// `"default"` (an engine model maps a UI reset through its usual control → path code).
    pub fn set_default_writes(&mut self, on: bool) {
        self.default_writes = on;
    }

    /// Resets a property to the engine's default (Console's double-click): `local` shows now,
    /// the engine gets `set <path>/value "default"` in its own undo step.
    pub fn reset(&mut self, path: &str, local: impl Into<Value>) {
        if self.local_transport() { return; }
        self.begin_gesture();
        self.writer.reset(&mut self.model, path, local.into());
        self.end_gesture();
    }

    /// Tells the engine this client is in the background (`set /Sleep true`: pushes every
    /// 100 ms, no metering for this socket) or back (`false`). A per-socket hint, so it goes out
    /// on read-only connections too.
    pub fn set_sleep(&mut self, asleep: bool) {
        if let Some(h) = &self.handle {
            let _ = h.send(Command::set_raw("/Sleep", if asleep { "true" } else { "false" }));
        }
    }

    /// Re-read already subscribed lanes on wake. A changed-only stream may
    /// have reached a new constant level while this socket was asleep.
    pub fn refresh_device_meters(&self, device: usize) {
        let Some(h) = &self.handle else { return };
        if self.local_transport() || self.model.tree.panel_restricted(device) { return; }
        let prefix = format!("/devices/{device}/");
        let mut paths: Vec<_> = self.subscribed.iter()
            .filter(|p| p.starts_with(&prefix) && MeterStore::is_meter_path(p))
            .cloned().collect();
        if paths.is_empty() { return; }
        self.meters.invalidate_fields(&paths);
        if self.subscribed.contains("/MeterPulse/value") {
            // The current counter is a baseline, never proof the stream is moving.
            self.meters.reset_progress();
            paths.push("/MeterPulse/value".into());
        }
        let _ = h.send(Command::SubscribeBatch(paths));
    }

    /// A `set` sent at once with no undo bracket: for properties that are not edits themselves
    /// (`/UndoRedo`, which an open `/UndoRecording` group would record).
    pub fn set_now(&mut self, path: &str, value: impl Into<Value>) {
        self.set(path, value);
        self.flush();
    }

    /// A discrete edit (button, menu): its own gesture, sent at once.
    pub fn commit(&mut self, path: &str, value: impl Into<Value>) {
        self.begin_gesture();
        self.set(path, value);
        self.end_gesture();
    }

    /// Opens an undo step (`set /UndoRecording/value true`). Nested calls are counted; only the
    /// outermost pair is sent.
    pub fn begin_gesture(&mut self) {
        self.writer.begin_gesture(&self.model, sink_of(&self.sink, &self.handle));
    }

    pub fn end_gesture(&mut self) {
        let closing = self.writer.gesture_depth() == 1;
        self.writer.end_gesture(&self.model, sink_of(&self.sink, &self.handle));
        // Console re-reads the undo list after every gesture (`get /UndoRedo/values?cmdID=15`,
        // 30–90 ms later in the 1.3.1 pcap) so Edit › Undo / Redo enable correctly.
        if closing && self.writer.writes_enabled {
            self.undo_values_due = Some(Instant::now() + UNDO_VALUES_DELAY);
        }
    }

    /// `post <path> <payload>` through the writer gate (suppressed and counted while writes are
    /// off), after any pending values.
    pub fn post(&mut self, path: &str, payload: Option<&Json>) {
        let command = Command::post(path, payload.map(Json::to_string));
        self.writer.send_now(&self.model, sink_of(&self.sink, &self.handle), command);
    }

    /// Runs a session command (load, save, new, …) through the writer gate. Loads move the
    /// local `/Session` value at once, like any `commit`.
    pub fn session(&mut self, command: &SessionCommand) {
        if !command.is_sendable() {
            log::warn!("session command refused (empty name or path): {command:?}");
            return;
        }
        match command {
            SessionCommand::Load(name) => self.commit(session::SESSION, name.as_str()),
            SessionCommand::RestoreModified(v) => self.commit(session::MODIFIED_SESSIONS, v.as_str()),
            other => self.writer.send_now(&self.model, sink_of(&self.sink, &self.handle), other.command()),
        }
    }

    /// Runs a snapshot command through the writer gate. Recall and prime move the local values
    /// at once, like any `commit`; the posts re-read `/Snapshot/values` after them (the engine
    /// pushes no list change; Console re-reads it too).
    pub fn snapshot_command(&mut self, command: &crate::session::SnapshotCommand) {
        use crate::session::SnapshotCommand as S;
        match command {
            S::Recall(n) => self.commit(session::SNAPSHOT, n.as_str()),
            S::Prime(n) => self.commit(session::PRIMED_SNAPSHOT, n.as_str()),
            other => {
                self.writer.send_now(&self.model, sink_of(&self.sink, &self.handle), other.command());
                self.model.values_wanted = self.model.live;
            }
        }
    }

    /// The open session, the Sessions folder tree and the modified sessions.
    pub fn session_state(&self) -> SessionState {
        SessionState::from_tree(&self.model.tree)
    }

    /// Re-reads `<property>/values` (read-only `get`) and replaces the property's list when the
    /// reply arrives (in a later `drain`). False when not live.
    pub fn refresh_values(&mut self, property: &str) -> bool {
        self.refresh_values_query(property, None)
    }

    /// [`refresh_values`](Self::refresh_values) with Console's request query (`cmdID=15` for
    /// `/UndoRedo`; `func_id` is added by the connection).
    fn refresh_values_query(&mut self, property: &str, query: Option<&str>) -> bool {
        let prop = path::property_path(property).to_owned();
        if self.status != Status::Live || !self.model.tree.has_property(&prop) {
            return false;
        }
        let Some(handle) = &self.handle else {
            return false;
        };
        if self.values_inflight.iter().any(|(p, _)| *p == prop) {
            return true;
        }
        let mut target = session::values_path(&prop);
        if let Some(q) = query {
            target = format!("{target}?{q}");
        }
        let reply = handle.request(&target, false);
        self.values_inflight.push((prop, reply));
        true
    }

    fn poll_values(&mut self) {
        if std::mem::take(&mut self.model.values_wanted) {
            for p in session::LIST_PATHS {
                self.refresh_values(p);
            }
        }
        // Console polls the MIDI input list every second (1.3.1 pcap:
        // `get /MidiInputDevice/values?func_id=n` at exactly 1.000 s).
        let now = Instant::now();
        if self.status == Status::Live && self.model.tree.has_property(MIDI_INPUT_DEVICE) {
            if self.midi_poll_due.is_none_or(|t| now >= t) {
                self.midi_poll_due = Some(now + MIDI_POLL);
                self.refresh_values(MIDI_INPUT_DEVICE);
            }
        } else {
            self.midi_poll_due = None;
        }
        for list in std::mem::take(&mut self.model.lists_wanted) {
            self.refresh_values(list);
        }
        let undo_due = self.undo_values_due.is_some_and(|t| Instant::now() >= t);
        if undo_due || std::mem::take(&mut self.model.undo_values_wanted) {
            self.undo_values_due = None;
            self.refresh_values_query(UNDO_REDO, Some("cmdID=15"));
        }
        let mut done = Vec::new();
        self.values_inflight.retain(|(prop, reply)| match reply.try_take() {
            None => true,
            Some(Ok(msg)) => {
                done.push((prop.clone(), msg.data.unwrap_or(Json::Null)));
                false
            }
            Some(Err(e)) => {
                log::debug!("values refresh of {prop} failed: {e}");
                false
            }
        });
        for (prop, data) in done {
            let Some(mut p) = self.model.tree.property(&prop).cloned() else {
                continue;
            };
            let values = (!data.is_null()).then_some(data);
            if p.meta.values != values {
                p.meta.values = values;
                self.model.tree.set_property(&prop, p);
                self.model.record(&prop);
            }
        }
    }

    /// Sends (or counts as suppressed) every pending value now.
    pub fn flush(&mut self) {
        self.writer.flush(&self.model, sink_of(&self.sink, &self.handle));
    }

    // MARK: Simulated meters (offline UI work)

    /// Drives the meter store with moving values for every strip in the topology (offline use).
    pub fn simulate_meters(&mut self, on: bool) {
        self.simulation = None;
        if !on {
            return;
        }
        let t = &self.topology;
        let keys: Vec<String> = t
            .all_inputs
            .iter()
            .flat_map(|s| s.meters.iter())
            .chain(t.auxes.iter().flat_map(|a| a.meters.iter()))
            .chain(t.monitor.iter().flat_map(|m| m.meters.iter()))
            .map(|m| m.base.clone())
            .collect();
        let meters = self.meters.clone();
        let stop = Arc::new(AtomicBool::new(false));
        let flag = stop.clone();
        let thread = std::thread::Builder::new()
            .name("ua-engine meter sim".into())
            .spawn(move || {
                let mut seed = 0x9e37_79b9_7f4a_7c15u64;
                let mut t = 0.0f64;
                while !flag.load(Relaxed) {
                    for (i, key) in keys.iter().enumerate() {
                        seed ^= seed << 13;
                        seed ^= seed >> 7;
                        seed ^= seed << 17;
                        let noise = (seed % 600) as f64 / 100.0 - 3.0;
                        let phase = t * (0.7 + (i % 7) as f64 * 0.13) + i as f64;
                        let level = (-40.0 + 30.0 * phase.sin() + noise).clamp(-77.0, 0.0) as f32;
                        let prev = meters.reading(key);
                        meters.set(
                            key,
                            MeterReading {
                                level_db: level,
                                peak_db: level.max(prev.peak_db - 0.5),
                                clip: level > -1.0,
                                updates: prev.updates + 1,
                            },
                        );
                    }
                    t += 0.033;
                    std::thread::sleep(Duration::from_millis(33));
                }
            })
            .ok();
        self.simulation = Some(Simulation { stop, thread });
    }
}

#[cfg(test)]
mod refresh_tests;

#[cfg(test)]
mod error_notice_tests {
    use super::*;

    #[test]
    fn failed_insert_assignment_refreshes_authoritative_slot() {
        let slot = "/devices/0/inputs/2/effects/0";
        let property = format!("{slot}/EffectName");
        let mut tree = Tree::new();
        tree.set_value(&property, "".into());
        let server = crate::MockEngine::start(tree, crate::MockOptions::default()).unwrap();
        let mut store = Store::new();
        store.connect(server.endpoint(), crate::Options::default());
        let end = Instant::now() + Duration::from_secs(5);
        while store.status != Status::Live {
            assert!(Instant::now() < end);
            store.drain();
            std::thread::sleep(Duration::from_millis(5));
        }
        store.model.set_value(&property, "Rejected plug-in".into());
        store.model.holds.insert(
            property.clone(),
            Hold {
                until: Instant::now() + Duration::from_secs(30),
                written: Instant::now(),
                echoed: false,
                reread_on_release: false,
                latest: Some("Rejected plug-in".into()),
                local: "Rejected plug-in".into(),
            },
        );
        store.handle_update(Update::Error {
            path: format!("{property}/value"),
            message: "Device refused this plug-in".into(),
        });
        assert!(!store.model.holds.contains_key(&property));
        assert!(store.refresh_due.contains_key(slot));
        while store.value(&property).and_then(Value::as_str) != Some("") {
            assert!(Instant::now() < end, "failed assignment was not refreshed");
            store.drain();
            std::thread::sleep(Duration::from_millis(5));
        }
        assert!(server.write_commands().is_empty(), "recovery must be read-only");
        assert!(store.last_error().unwrap().contains("Device refused"));
    }

    #[test]
    fn engine_refusal_is_visible_and_marks_the_model_changed() {
        let mut store = Store::new();
        let previous = store.model.revision;
        store.handle_update(Update::Error {
            path: "/devices/0/inputs/2/effects/0/EffectName".into(),
            message: "Native provider validation failed".into(),
        });
        assert!(store.last_error().unwrap().starts_with("Native provider validation failed"));
        assert!(store.model.revision > previous);
        store.clear_error();
        assert!(store.last_error().is_none());
    }
}

#[cfg(test)]
mod hi_z_tests {
    use super::hi_z_inputs;

    #[test]
    fn hi_z_refreshes_the_input_and_its_partner() {
        let got = hi_z_inputs("/devices/0/inputs/1/preamps/0", "HiZ").unwrap();
        assert_eq!(got, ["/devices/0/inputs/1".to_owned(), "/devices/0/inputs/0".to_owned()]);
        assert_eq!(hi_z_inputs("/devices/1/inputs/2/preamps/0", "HiZ").unwrap()[1], "/devices/1/inputs/3");
        assert!(hi_z_inputs("/devices/0/inputs/1/preamps/0", "IOType").is_none());
        assert!(hi_z_inputs("/devices/0/outputs/1", "HiZ").is_none());
    }
}
