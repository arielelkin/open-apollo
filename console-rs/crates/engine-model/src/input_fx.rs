//! Shared insert and editor data, including the catalog's parameter grid.
use serde_json::Value;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum InputFxState {
    Idle,
    Pending,
    Declined,
}

pub(super) static CLASSICS: std::sync::LazyLock<Value> = std::sync::LazyLock::new(|| {
    serde_json::from_str(include_str!("../../../../vst3/classics.json")).unwrap()
});

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct InputSlot<'a> {
    pub active: &'a str,
    pub bypassed: bool,
    pub editor: Option<InputEditor<'a>>,
}

/// One physical input's confirmed insert and the choices offered by its owner.
#[derive(Debug, PartialEq)]
pub struct InputFx<'a> {
    /// Owner's persistent notice and observed signal path, separate from edit permission.
    pub alert: Option<(&'a str, &'a str)>,
    pub editor: Option<InputEditor<'a>>,
    pub active: Option<&'a str>,
    /// Only owners with a separate monitor/print selector publish this.
    pub mode: Option<&'a str>,
    pub bypassed: bool,
    pub choices: Vec<(&'a str, &'a str)>,
    pub reason: Option<&'a str>,
    /// The owner is serializing a knob change. Keep the confirmed layout
    /// and appearance, but do not grant any additional writes.
    pub adjusting: bool,
    /// Blocks placement or restoration without trapping an existing insert.
    pub placement_reason: Option<&'a str>,
    pub state: InputFxState,
    /// The last confirmed state no longer describes the live DSP reliably.
    pub unknown: bool,
    /// Absent on single-insert owners. The first slot must match the legacy fields above.
    pub slots: Option<Vec<InputSlot<'a>>>,
    pub saved: Option<&'a str>,
    pub incomplete: bool,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum InputEffect {
    Legacy1176,
    Neve88Legacy,
    Neve88,
    Catalog(&'static str),
}

impl InputEffect {
    /// Resolve against the embedded catalog only. The owner still has to
    /// offer this exact route and confirm its bank before it can be edited.
    pub fn lookup(key: &str) -> Option<Self> {
        Some(match key {
            "1176" => Self::Legacy1176,
            "neve88legacy" => Self::Neve88Legacy,
            "neve88" => Self::Neve88,
            _ => {
                let (name, entry) = CLASSICS.as_object()?.get_key_value(key)?;
                if !(1..=64).contains(&entry["ids"].as_array()?.len()) { return None; }
                Self::Catalog(name)
            }
        })
    }

    pub fn is_neve(self) -> bool {
        matches!(self, Self::Neve88Legacy | Self::Neve88)
    }

    pub fn title(self) -> &'static str {
        match self {
            Self::Legacy1176 => "1176LN Legacy",
            Self::Neve88Legacy => "Neve 88RS Legacy",
            Self::Neve88 => "Neve 88RS",
            Self::Catalog(_) => self.catalog()["title"].as_str().unwrap(),
        }
    }

    pub fn catalog(self) -> &'static Value {
        match self {
            Self::Legacy1176 => &Value::Null,
            Self::Neve88Legacy => &CLASSICS["neve88legacy"],
            Self::Neve88 => &CLASSICS["neve88"],
            Self::Catalog(key) => &CLASSICS[key],
        }
    }

    pub fn count(self) -> usize {
        self.catalog()["ids"].as_array().map_or(5, Vec::len)
    }

    pub fn stride(self, k: usize) -> u32 {
        if self == Self::Legacy1176 { return if k == 4 { 1 } else { 64 }; }
        self.catalog()["strides"][k].as_u64().unwrap() as u32
    }

    pub fn maximum(self, k: usize) -> u32 {
        if self == Self::Legacy1176 { return if k == 4 { 4 } else { 32768 }; }
        self.catalog()["maxima"][k].as_u64().unwrap() as u32
    }

    pub fn default_position(self, k: usize) -> u32 {
        if self == Self::Legacy1176 { return [16384, 20480, 16384, 21823, 0][k]; }
        self.catalog()["defaults"][k].as_u64().unwrap() as u32
    }

    /// The factory position replaces the nearest cell, including for
    /// thresholds, release times and level controls between grid lines.
    pub fn quantize(self, k: usize, value: f64) -> u32 {
        let raw = (value.clamp(0., 1.) * self.maximum(k) as f64).round() as u32;
        let stride = self.stride(k);
        let cell = |v| (v + stride / 2) / stride;
        let default = self.default_position(k);
        if cell(raw) == cell(default) { default } else { cell(raw) * stride }
    }

    pub(super) fn valid(self, k: usize, target: u32) -> bool {
        k < self.count() && self.quantize(k, target as f64 / self.maximum(k) as f64) == target
    }
}

/// A bounded snapshot. Never expose the unreported tail to an older owner.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct InputPositions {
    values: [u32; 64],
    len: usize,
}

impl InputPositions {
    pub(super) fn empty(len: usize) -> Option<Self> {
        (len <= 64).then_some(Self { values: [0; 64], len })
    }

    pub const fn new<const N: usize>(values: [u32; N]) -> Self {
        let mut positions = Self { values: [0; 64], len: N };
        positions.values.split_at_mut(N).0.copy_from_slice(&values);
        positions
    }
}

impl std::ops::Deref for InputPositions {
    type Target = [u32];
    fn deref(&self) -> &[u32] { &self.values[..self.len] }
}

impl std::ops::DerefMut for InputPositions {
    fn deref_mut(&mut self) -> &mut [u32] { &mut self.values[..self.len] }
}

/// Confirmed positions on the physical insert, in wire order.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct InputEditor<'a> {
    pub alert: Option<(&'a str, &'a str)>,
    pub neve_meter: bool,
    pub effect: InputEffect,
    pub bypassed: bool,
    pub generation: u32,
    pub slot: Option<usize>,
    pub positions: InputPositions,
    pub needle: Option<u32>,
    pub sample: Option<u32>,
    pub pending: bool,
    pub reason: Option<&'a str>,
    pub mode: &'a str,
}

impl InputEditor<'_> {
    pub fn enabled(&self) -> bool {
        !self.bypassed && !self.pending && self.reason.is_none()
    }

    /// Read-only monitoring still has live gain reduction. A pending
    /// control transaction takes priority over meter reads.
    pub fn can_meter(&self) -> bool {
        (self.effect == InputEffect::Legacy1176 || self.neve_meter) && !self.pending && !self.bypassed
    }
}

impl<'a> InputFx<'a> {
    /// The owner addresses individual DSP routes. Show the title once
    /// and send only the route corresponding to this strip's selector.
    pub fn titles(&self) -> impl Iterator<Item = (&'a str, &'a str)> + '_ {
        self.choices.iter().filter_map(|&(id, name)| {
            let Some(mode) = self.mode else { return Some((id, name)) };
            let (title, label) = name.rsplit_once(" · ")?;
            (id.rsplit_once('-')?.1 == mode && label.eq_ignore_ascii_case(mode)).then_some((id, title))
        })
    }

    pub fn editor_for(&self, generation: u32) -> Option<InputEditor<'a>> {
        match &self.slots {
            None => self.editor.filter(|e| e.generation == generation),
            Some(slots) => slots.iter().filter_map(|s| s.editor).find(|e| e.generation == generation),
        }
    }
}
