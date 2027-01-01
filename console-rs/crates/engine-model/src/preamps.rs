//! Physical inputs can have independent preamp settings even when one mixer
//! strip controls the stereo pair.

use super::{EngineMixer, surfaces::source_label};
use ua_engine::{InputKind, InputStrip, PreampPaths, Value};

/// A read-only view of engine values, including offline snapshots. A map
/// default or a local edit is no evidence of a hardware readback or write.
#[derive(Debug)]
pub struct PhysicalPreamp<'a> {
    /// Physical input path within this tree, independent of names, links and cascade order.
    pub base: String,
    pub index: usize,
    /// The mono or linked mixer strip. Its base can differ from this input's.
    pub strip: &'a InputStrip,
    pub name: Option<&'a str>,
    pub source: Option<String>,
    pub gain_db: Option<f64>,
    /// Stored setting. Line or Hi-Z can mask it even when true.
    pub phantom: Option<bool>,
    pub phantom_enabled: bool,
    pub pad: Option<bool>,
    pub pad_enabled: bool,
    pub low_cut: Option<bool>,
    pub phase: Option<bool>,
}

impl EngineMixer {
    /// Iterate a unit's preamps, including hidden inputs and both legs of a
    /// linked pair. Use the same unit's `monitor` and `headphones` directly
    /// from [`ua_engine::Store::topologies`]. Device IDs are engine indices.
    pub fn physical_preamps(&self, device: usize) -> impl Iterator<Item = PhysicalPreamp<'_>> {
        self.store.topology_for_device(device).into_iter().flat_map(|t| &t.all_inputs).flat_map(move |strip| {
            std::iter::once(strip.index)
                .chain(strip.right_index)
                .filter_map(move |index| self.physical_preamp(strip, index))
        })
    }

    fn physical_preamp<'a>(&'a self, strip: &'a InputStrip, index: usize) -> Option<PhysicalPreamp<'a>> {
        let right;
        let (base, p) = if index == strip.index {
            let paths = strip.preamp.as_ref()?;
            (strip.base.clone(), paths)
        } else {
            let base = format!("/devices/{}/inputs/{index}", strip.device);
            right = PreampPaths::for_input(self.store.tree(), &base)?;
            (base, &right)
        };
        // The subscription plan skips N/A inputs with a null IOType.
        let io = self.str_at(&format!("{base}/IOType"))?.trim();
        if io.is_empty() || InputKind::classify(Some(io), true) != InputKind::Analog {
            return None;
        }
        let flag = |path: &str| match self.store.value(path)? {
            Value::Bool(v) => Some(*v),
            _ => None,
        };
        // A missing jack sensor is different from a sensor with a null reading.
        let hi_z = if p.has_hi_z { flag(&p.hi_z()) } else { Some(false) };
        Some(PhysicalPreamp {
            name: self.str_at(&format!("{base}/Name")),
            source: hi_z.map(|plugged| if plugged { "HI-Z".into() } else { source_label(io) }),
            gain_db: match self.store.value(&p.gain_db()) {
                Some(Value::Number(db)) if db.is_finite() => Some(*db),
                _ => None,
            },
            phantom: flag(&p.phantom()),
            phantom_enabled: p.phantom_enabled,
            pad: flag(&p.pad()),
            pad_enabled: p.pad_enabled,
            low_cut: flag(&p.low_cut()),
            phase: flag(&p.phase()),
            strip,
            base,
            index,
        })
    }
}
