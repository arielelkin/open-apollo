//! Meter values, fed straight from the network task and read lock-free by the UI.
//!
//! Meters never go through the store's change stream: a 33 Hz push would mark every strip
//! changed. The UI polls [`MeterStore::reading`] (or, cheaper, a [`MeterHandle`] it keeps per
//! strip) when it draws. Keys are meter node paths, e.g. `/devices/0/inputs/0/meters/0`; the
//! standalone dBFS properties (`CustomIntegratedPreampInputMeter`) are keyed by their property
//! path.

use std::collections::{HashMap, VecDeque};
use std::sync::atomic::{AtomicBool, AtomicI64, AtomicU32, AtomicU64, Ordering::Relaxed};
use std::sync::{Arc, Mutex, RwLock};
use std::time::Instant;

use crate::path;
use crate::topology::{HeadphoneOutput, MeterPaths};
use crate::tree::Tree;
use crate::value::Value;

/// Latest reading of one meter (`…/meters/K/{MeterLevel,MeterPeakLevel,MeterClip}`).
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct MeterReading {
    /// dBFS, −77 (silence) … 0.
    pub level_db: f32,
    /// Engine-held peak (honours `/PeakHold`), dBFS.
    pub peak_db: f32,
    /// Engine-held clip flag (honours `/ClipHold`).
    pub clip: bool,
    /// Pushes received for this meter (any of its three properties).
    pub updates: u32,
}

impl MeterReading {
    pub const FLOOR: f32 = -77.0;
    pub const SILENT: MeterReading = MeterReading {
        level_db: Self::FLOOR,
        peak_db: Self::FLOOR,
        clip: false,
        updates: 0,
    };
}

impl Default for MeterReading {
    fn default() -> Self {
        Self::SILENT
    }
}

/// Which property of a meter a path names.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum MeterProperty {
    Level,
    Peak,
    Clip,
    /// `/MeterPulse`, the engine's meter tick counter.
    Pulse,
}

/// One meter's atomics.
#[derive(Debug)]
pub struct MeterSlot {
    // Keep availability in the same atomic as the sample so a concurrent
    // null cannot produce a spurious, available floor reading.
    level: AtomicU32,
    peak: AtomicU32,
    clip: AtomicBool,
    updates: AtomicU32,
}

impl Default for MeterSlot {
    fn default() -> Self {
        MeterSlot {
            level: AtomicU32::new(f32::NAN.to_bits()),
            peak: AtomicU32::new(MeterReading::FLOOR.to_bits()),
            clip: AtomicBool::new(false),
            updates: AtomicU32::new(0),
        }
    }
}

impl MeterSlot {
    fn level_db(&self) -> Option<f32> {
        let level = f32::from_bits(self.level.load(Relaxed));
        level.is_finite().then_some(level)
    }

    pub fn reading(&self) -> MeterReading {
        self.reading_at(self.level_db().unwrap_or(MeterReading::FLOOR))
    }

    fn reading_if_available(&self) -> Option<MeterReading> {
        Some(self.reading_at(self.level_db()?))
    }

    fn reading_at(&self, level_db: f32) -> MeterReading {
        MeterReading {
            level_db,
            peak_db: f32::from_bits(self.peak.load(Relaxed)),
            clip: self.clip.load(Relaxed),
            updates: self.updates.load(Relaxed),
        }
    }

    fn store_measurement(&self, r: MeterReading) {
        self.level.store(r.level_db.to_bits(), Relaxed);
        self.peak.store(r.peak_db.to_bits(), Relaxed);
        self.clip.store(r.clip, Relaxed);
    }

    fn apply(&self, prop: MeterProperty, value: &Value) {
        match prop {
            MeterProperty::Level => {
                let level = match value {
                    Value::Number(db) => *db as f32,
                    _ => f32::NAN,
                };
                self.level.store(level.to_bits(), Relaxed);
            }
            MeterProperty::Peak => self.peak.store(
                value.as_f32().unwrap_or(MeterReading::FLOOR).to_bits(),
                Relaxed,
            ),
            MeterProperty::Clip => self.clip.store(value.as_bool().unwrap_or(false), Relaxed),
            MeterProperty::Pulse => {}
        }
    }
}

/// A shared, lock-free reader for one meter. Get one per strip from [`MeterStore::handle`] when
/// the topology changes, then call [`MeterHandle::reading`] every frame.
#[derive(Clone, Debug)]
pub struct MeterHandle(Arc<MeterSlot>);

impl MeterHandle {
    pub fn reading(&self) -> MeterReading {
        self.0.reading()
    }

    /// Like [`MeterStore::reading_if_available`], without locking the slot map.
    pub fn reading_if_available(&self) -> Option<MeterReading> {
        self.0.reading_if_available()
    }
}

/// Push statistics, for measuring the engine's meter cadence.
#[derive(Clone, Debug, Default)]
pub struct MeterStats {
    /// Meter property pushes received.
    pub pushes: u64,
    /// `/MeterPulse` pushes received (one per engine meter tick).
    pub pulses: u64,
    /// Distinct meters that received at least one push.
    pub active_meters: u64,
    /// Seconds between consecutive `/MeterPulse` arrivals (most recent 512).
    pub pulse_intervals: Vec<f64>,
}

#[derive(Default)]
struct PulseTiming {
    last: Option<Instant>,
    intervals: VecDeque<f64>,
    panel: PanelProgress<Instant>,
}

/// Shared display timing and private session admission use the same tick
/// rules, but never share a source of ticks or a clock.
pub(crate) struct PanelProgress<T> {
    pub(crate) tick: Option<i64>,
    pub(crate) advanced: Option<T>,
}

impl<T> Default for PanelProgress<T> {
    fn default() -> Self {
        Self { tick: None, advanced: None }
    }
}

impl<T> PanelProgress<T> {
    pub(crate) fn observe(&mut self, value: &Value, now: impl FnOnce() -> T) {
        // The first subscribe response can be cached.
        if let Value::Number(n) = value
            && *n > 0.0 && *n < 9.0e15 && n.fract() == 0.0
        {
            let tick = *n as i64;
            if let Some(previous) = self.tick.replace(tick) {
                if tick > previous {
                    self.advanced = Some(now());
                } else if tick < previous {
                    self.advanced = None;
                }
            }
        } else {
            *self = Self::default();
        }
    }
}

/// Thread-safe store of meter values (`Send + Sync`).
///
/// Writes (network task) take a read lock on the slot map, plus a write lock only the first time
/// a meter is seen; values are atomics. Reads take the read lock, or none through a
/// [`MeterHandle`].
#[derive(Default)]
pub struct MeterStore {
    slots: RwLock<HashMap<Box<str>, Arc<MeterSlot>>>,
    pulse: AtomicI64,
    generation: AtomicU64,
    pushes: AtomicU64,
    pulses: AtomicU64,
    active: AtomicU64,
    timing: Mutex<PulseTiming>,
}

impl std::fmt::Debug for MeterStore {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("MeterStore")
            .field("meters", &self.len())
            .field("pulse", &self.pulse())
            .finish()
    }
}

const METER_PROPERTIES: [(&str, MeterProperty); 3] = [
    ("MeterLevel", MeterProperty::Level),
    ("MeterPeakLevel", MeterProperty::Peak),
    ("MeterClip", MeterProperty::Clip),
];

impl MeterPaths {
    /// A daemon may retain a silent compatibility value for a lane it cannot measure.
    /// A null level without this marker can still recover on a later push.
    pub fn level_advertised(&self, tree: &Tree) -> bool {
        tree.property(&self.level()).is_some_and(|p| {
            p.extra.get("meter_available").and_then(|v| v.as_bool()) != Some(false)
        })
    }
}

impl MeterStore {
    pub fn new() -> MeterStore {
        MeterStore::default()
    }

    /// Classifies a pushed path: the meter key it updates and which property, or `None` for a
    /// non-meter path. `/MeterPulse` is reported as (`/MeterPulse`, `Pulse`).
    pub fn meter_key(path: &str) -> Option<(&str, MeterProperty)> {
        let pp = path::property_path(path);
        let (node, name) = path::split(pp);
        if let Some(&(_, prop)) = METER_PROPERTIES.iter().find(|(n, _)| *n == name)
            && !node.ends_with("/meters")
            && node.contains("/meters/")
        {
            return Some((node, prop));
        }
        if name == "CustomIntegratedPreampInputMeter" {
            return Some((pp, MeterProperty::Level));
        }
        if pp == "/MeterPulse" {
            return Some((pp, MeterProperty::Pulse));
        }
        None
    }

    /// True when `path` is routed to the meter store rather than to the tree.
    pub fn is_meter_path(path: &str) -> bool {
        Self::meter_key(path).is_some()
    }

    fn slot(&self, key: &str) -> Arc<MeterSlot> {
        if let Some(s) = self
            .slots
            .read()
            .unwrap_or_else(|e| e.into_inner())
            .get(key)
        {
            return s.clone();
        }
        self.slots
            .write()
            .unwrap_or_else(|e| e.into_inner())
            .entry(key.into())
            .or_default()
            .clone()
    }

    /// Applies a pushed value if `path` is a meter. Returns false (and does nothing) otherwise.
    pub fn ingest(&self, path: &str, value: &Value) -> bool {
        let Some((key, prop)) = Self::meter_key(path) else {
            return false;
        };
        self.generation.fetch_add(1, Relaxed);
        if prop == MeterProperty::Pulse {
            self.pulse.store(value.as_i64().unwrap_or(0), Relaxed);
            self.pulses.fetch_add(1, Relaxed);
            let now = Instant::now();
            let mut t = self.timing.lock().unwrap_or_else(|e| e.into_inner());
            if let Some(last) = t.last {
                t.intervals.push_back((now - last).as_secs_f64());
                if t.intervals.len() > 512 {
                    t.intervals.pop_front();
                }
            }
            t.last = Some(now);
            t.panel.observe(value, || now);
            return true;
        }
        let slot = self.slot(key);
        slot.apply(prop, value);
        if slot.updates.fetch_add(1, Relaxed) == 0 {
            self.active.fetch_add(1, Relaxed);
        }
        self.pushes.fetch_add(1, Relaxed);
        true
    }

    /// Replaces meter measurements from a tree, preserving handles and push statistics.
    pub fn seed(&self, tree: &Tree) {
        self.seed_with_pushes(tree, &HashMap::new());
    }

    /// A subscribe reply can omit null fields. Clear only the requested
    /// measurements without counting local invalidation as received pushes.
    pub(crate) fn invalidate_fields(&self, paths: &[String]) {
        let slots = self.slots.read().unwrap_or_else(|e| e.into_inner());
        for path in paths {
            if let Some((key, prop)) = Self::meter_key(path)
                && let Some(slot) = slots.get(key)
            {
                slot.apply(prop, &Value::Null);
            }
        }
        self.generation.fetch_add(1, Relaxed);
    }

    /// A disconnected engine cannot vouch for the next connection's heartbeat.
    pub(crate) fn reset_progress(&self) {
        let mut t = self.timing.lock().unwrap_or_else(|e| e.into_inner());
        t.last = None;
        t.panel = PanelProgress::default();
    }

    pub(crate) fn seed_with_pushes(&self, tree: &Tree, pushes: &HashMap<String, Value>) {
        self.reset_progress();
        // A new tree can omit whole lanes or individual properties on a reused path.
        // Keep each slot's update count so the next push doesn't count it as active twice.
        for slot in self.slots.read().unwrap_or_else(|e| e.into_inner()).values() {
            slot.store_measurement(MeterReading { level_db: f32::NAN, ..MeterReading::SILENT });
        }
        // TreeLoad retained only pushes newer than their tree values. They were already counted.
        let early = pushes.iter().map(|(path, v)| (path.as_str(), v, true));
        let values = tree.properties().filter_map(|(path, p)| Some((path, p.value.as_ref()?, false)));
        for (path, v, pushed) in values.chain(early) {
            if let Some((key, mp)) = Self::meter_key(path)
                && mp != MeterProperty::Pulse
            {
                // An observer can report a level while peak and clip are
                // just device map defaults. Filter each field independently.
                if let Some((device, _)) = path.strip_prefix("/devices/").and_then(|p| p.split_once('/'))
                    && let Ok(device) = device.parse::<usize>()
                {
                    if tree.panel_restricted(device) {
                        if !tree.panel_reports(path) { continue; }
                    } else if !pushed && let Some((base, _)) = key.split_once("/meters/")
                        && base.contains("/outputs/")
                    {
                        // Stock HP descriptors contain placeholder readings. Wait
                        // for this tree's subscription, even on a reused meter slot.
                        let field = |key| tree.value(&format!("{base}/{key}")).and_then(Value::as_str).unwrap_or_default();
                        if HeadphoneOutput::matches(field("IOType"), field("Name")) {
                            continue;
                        }
                    }
                }
                self.slot(key).apply(mp, v);
            }
        }
        self.generation.fetch_add(1, Relaxed);
    }

    /// Latest reading; [`MeterReading::SILENT`] for a meter never seen.
    pub fn reading(&self, key: &str) -> MeterReading {
        self.slots
            .read()
            .unwrap_or_else(|e| e.into_inner())
            .get(key)
            .map(|s| s.reading())
            .unwrap_or(MeterReading::SILENT)
    }

    /// A reported floor is genuine silence. A missing or null level is unavailable.
    /// Check connection and observer heartbeat separately for session freshness.
    pub fn reading_if_available(&self, key: &str) -> Option<MeterReading> {
        self.slots.read().unwrap_or_else(|e| e.into_inner()).get(key)?.reading_if_available()
    }

    /// Several readings under one lock acquisition (one per frame for a whole strip row).
    pub fn readings<S: AsRef<str>>(&self, keys: &[S]) -> Vec<MeterReading> {
        let slots = self.slots.read().unwrap_or_else(|e| e.into_inner());
        keys.iter()
            .map(|k| {
                slots
                    .get(k.as_ref())
                    .map(|s| s.reading())
                    .unwrap_or(MeterReading::SILENT)
            })
            .collect()
    }

    /// A lock-free reader for `key` (the slot is created if the meter has not been seen yet).
    pub fn handle(&self, key: &str) -> MeterHandle {
        MeterHandle(self.slot(key))
    }

    /// Arrival time of the last advancing observer tick since the tree loaded.
    pub fn last_panel_progress(&self) -> Option<Instant> {
        self.timing.lock().unwrap_or_else(|e| e.into_inner()).panel.advanced
    }

    /// Latest `/MeterPulse` counter.
    pub fn pulse(&self) -> i64 {
        self.pulse.load(Relaxed)
    }

    /// Bumped on every meter push and pulse: redraw meters when it moves.
    pub fn generation(&self) -> u64 {
        self.generation.load(Relaxed)
    }

    /// Number of meters known.
    pub fn len(&self) -> usize {
        self.slots.read().unwrap_or_else(|e| e.into_inner()).len()
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    pub fn stats(&self) -> MeterStats {
        let t = self.timing.lock().unwrap_or_else(|e| e.into_inner());
        MeterStats {
            pushes: self.pushes.load(Relaxed),
            pulses: self.pulses.load(Relaxed),
            active_meters: self.active.load(Relaxed),
            pulse_intervals: t.intervals.iter().copied().collect(),
        }
    }

    pub fn reset_stats(&self) {
        let mut t = self.timing.lock().unwrap_or_else(|e| e.into_inner());
        t.last = None;
        t.intervals.clear();
        self.pushes.store(0, Relaxed);
        self.pulses.store(0, Relaxed);
        self.active.store(0, Relaxed);
        for slot in self
            .slots
            .read()
            .unwrap_or_else(|e| e.into_inner())
            .values()
        {
            slot.updates.store(0, Relaxed);
        }
    }

    /// Test and simulation hook: sets a reading directly.
    pub fn set(&self, key: &str, reading: MeterReading) {
        let slot = self.slot(key);
        slot.store_measurement(reading);
        slot.updates.store(reading.updates, Relaxed);
        self.generation.fetch_add(1, Relaxed);
    }

    /// Forgets every meter (handles keep their last values but stop updating).
    pub fn clear(&self) {
        self.reset_progress();
        self.slots
            .write()
            .unwrap_or_else(|e| e.into_inner())
            .clear();
        self.generation.fetch_add(1, Relaxed);
    }
}

#[test]
fn panel_heartbeat_requires_progress_after_tree_replacement() {
    let store = MeterStore::new();
    let tick = |n| {
        store.ingest("/MeterPulse/value", &Value::Number(n));
        store.last_panel_progress()
    };
    assert_eq!(tick(10.0), None);
    assert_eq!(tick(10.0), None);
    let progress = tick(11.0);
    assert!(progress.is_some());
    store.reset_stats();
    assert_eq!(store.last_panel_progress(), progress);
    assert_eq!(tick(11.0), progress);
    store.seed(&Tree::new());
    assert_eq!(store.last_panel_progress(), None);
    assert_eq!(tick(12.0), None);
    assert!(tick(13.0).is_some());
    assert_eq!(tick(1.0), None);
    assert_eq!(tick(1.5), None);
    assert_eq!(tick(2.0), None);
    assert!(tick(3.0).is_some());
    store.ingest("/MeterPulse", &Value::Null);
    assert_eq!(store.last_panel_progress(), None);
}

#[test]
fn headphone_map_defaults_never_replace_live_samples() {
    let store = MeterStore::new();
    let mut tree = Tree::new();
    let lane = MeterPaths::new("/devices/7/outputs/11/meters/0");
    tree.set_value("/devices/7/outputs/11/IOType", "Headphone".into());
    tree.set_value(&lane.level(), (-77.0).into());
    tree.set_value(&lane.clip(), true.into());
    store.seed(&tree);
    store.ingest(&lane.peak(), &(-18.0).into());
    assert_eq!(store.reading_if_available(&lane.base), None);
    store.seed_with_pushes(&tree, &HashMap::from([(lane.level(), (-15.0).into())]));
    let sample = store.reading_if_available(&lane.base).unwrap();
    assert_eq!((sample.level_db, sample.clip), (-15.0, false));
    store.seed(&tree);
    assert_eq!(store.reading_if_available(&lane.base), None);
}
