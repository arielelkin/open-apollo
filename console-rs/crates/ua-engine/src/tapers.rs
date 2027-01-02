//! Conversions between the engine's tapered (0…1) control values and display units, as specified
//! in `console-port/protocol/ui-to-path.md`.
//!
//! The engine is authoritative: write the tapered value, then show the dB it pushes back. These
//! functions exist for optimistic local display and for gestures that start from a dB value.

/// Input, send and aux faders share one curve: −144 (−∞) … +12 dB.
pub mod fader {
    use super::FADER_LUT;

    /// Tapered value for 0 dB, 43/55 = 0.7818182. The engine's default for every fader.
    pub const UNITY: f64 = 43.0 / 55.0;
    pub const MIN_DB: f64 = -144.0;
    pub const MAX_DB: f64 = 12.0;
    /// Above this the curve is `dB = 55·t − 43` (exact to ±0.1 dB against the captured LUT).
    pub const LINEAR_FROM: f64 = 0.5528;
    const LINEAR_FROM_DB: f64 = 55.0 * LINEAR_FROM - 43.0;

    /// Tapered 0…1 → dB.
    pub fn db_from_tapered(t: f64) -> f64 {
        if t <= 0.0 {
            return MIN_DB;
        }
        if t >= 1.0 {
            return MAX_DB;
        }
        if t >= LINEAR_FROM {
            return 55.0 * t - 43.0;
        }
        let pos = t * 360.0;
        let i = (pos as usize).min(359);
        let frac = pos - i as f64;
        FADER_LUT[i] + frac * (FADER_LUT[i + 1] - FADER_LUT[i])
    }

    /// dB → tapered 0…1.
    pub fn tapered_from_db(db: f64) -> f64 {
        if db <= MIN_DB {
            return 0.0;
        }
        if db >= MAX_DB {
            return 1.0;
        }
        if db >= LINEAR_FROM_DB {
            return (db + 43.0) / 55.0;
        }
        // Binary search the monotonic LUT below the linear section.
        let (mut lo, mut hi) = (0usize, 360usize);
        while lo < hi - 1 {
            let mid = (lo + hi) / 2;
            if FADER_LUT[mid] <= db {
                lo = mid;
            } else {
                hi = mid;
            }
        }
        let span = FADER_LUT[hi] - FADER_LUT[lo];
        let t = if span == 0.0 {
            lo as f64 / 360.0
        } else {
            (lo as f64 + (db - FADER_LUT[lo]) / span) / 360.0
        };
        t.min(LINEAR_FROM)
    }
}

/// Mic preamp (`preamps/0/GainTapered` ↔ `Gain`): `dB = round(10 + 55·t)`, 10…65 dB in integer
/// steps; `t = (dB − 10)/55`. Line-mode range and Unison custom scales (`PreampInputKnobSteps`)
/// are not covered.
pub mod preamp {
    pub const MIN_DB: f64 = 10.0;
    pub const MAX_DB: f64 = 65.0;

    pub fn db_from_tapered(t: f64) -> f64 {
        (MIN_DB + 55.0 * t.clamp(0.0, 1.0)).round()
    }

    pub fn tapered_from_db(db: f64) -> f64 {
        ((db - MIN_DB) / 55.0).clamp(0.0, 1.0)
    }
}

/// Monitor knob (`CRMonitorLevelTapered` ↔ `CRMonitorLevel`): −96 … 0 dB in 0.5 dB steps. The
/// engine's hardware code is `hw = 192 + 2·dB`.
pub mod monitor {
    include!(concat!(env!("OUT_DIR"), "/monitor_models.rs"));

    /// Map identity is independent of the presence of a monitor taper.
    pub fn known_model(model: &str) -> bool {
        MODELS.iter().any(|(name, _)| *name == model)
    }

    pub fn for_model(model: &str) -> Option<&'static Taper> {
        MODELS.iter().find(|(name, _)| *name == model)?.1
    }

    /// The original model-less API uses the captured x4 curve.
    fn default_taper() -> &'static Taper {
        for_model("Apollo x4").expect("missing Apollo x4 monitor descriptor")
    }

    pub struct Taper {
        detents: &'static [f64],
        sweep: [u8; 361],
    }

    impl Taper {
        // model_features.taper_luts: the engine rounds the product at f32
        // precision, then samples the detents at each of 361 positions.
        const fn new(detents: &'static [f64]) -> Self {
            let steps = detents.len() - 1;
            assert!(detents[0] == MIN_DB && detents[steps] == MAX_DB);
            let mut sweep = [0; 361];
            let mut i = 0;
            while i <= 360 {
                let step = (((i as f32 / 360.0) * steps as f32) as f64 + 0.5) as usize;
                let db = detents[step];
                let code = (192.0 + 2.0 * db) as u8;
                assert!((code as f64 - 192.0) / 2.0 == db);
                assert!(i == 0 || code >= sweep[i - 1]);
                sweep[i] = code;
                i += 1;
            }
            Self { detents, sweep }
        }

        pub fn steps(&self) -> u16 {
            (self.detents.len() - 1) as u16
        }

        /// Loudest detent that won't exceed an actual hardware reading.
        pub fn floor_step(&self, db: f64) -> u16 {
            self.detents.partition_point(|&level| level <= db).saturating_sub(1) as u16
        }

        pub fn db_from_tapered(&self, t: f64) -> f64 {
            db_from_hw(self.hw_from_tapered(t))
        }

        fn hw_from_tapered(&self, t: f64) -> u8 {
            let pos = t.clamp(0.0, 1.0) * 360.0;
            let i = (pos as usize).min(359);
            let a = f64::from(self.sweep[i]);
            let b = f64::from(self.sweep[i + 1]);
            (a + (pos - i as f64) * (b - a)).round_ties_even() as u8
        }

        /// A command must invert the forward mapping. Hardware readback
        /// reports a sweep midpoint, which can select a different code
        /// for quieter levels between two widely spaced detents.
        pub fn command_from_hw(&self, code: u8) -> Option<f64> {
            if code > MAX_HW { return None; }
            let db = db_from_hw(code);
            let tick = self.floor_step(db);
            if self.detents[usize::from(tick)] == db {
                return Some(f64::from(tick) / f64::from(self.steps()));
            }
            let hi = self.sweep.partition_point(|&v| v < code);
            if self.sweep[hi] == code { return Some(hi as f64 / 360.0); }
            let lo = self.sweep[hi - 1];
            let fraction = f64::from(code - lo) / f64::from(self.sweep[hi] - lo);
            Some(((hi - 1) as f64 + fraction) / 360.0)
        }

        /// Hardware readback uses sweep midpoints, interpolating across
        /// codes not produced by a detent. Only the final result is rounded.
        pub fn tapered_from_db(&self, db: f64) -> f64 {
            let code = (192.0 + 2.0 * db).round() as u8;
            if code == 0 { return 0.0; }
            if code >= MAX_HW { return 1.0; }
            let midpoint = |raw| {
                let first = self.sweep.partition_point(|&v| v < raw);
                let last = self.sweep.partition_point(|&v| v <= raw) - 1;
                (first + last) as f64 / 720.0
            };
            let i = self.sweep.partition_point(|&v| v < code);
            let hi = self.sweep[i];
            let t = if hi == code {
                midpoint(code)
            } else {
                let lo = self.sweep[i - 1];
                let start = midpoint(lo);
                start + (midpoint(hi) - start) * f64::from(code - lo) / f64::from(hi - lo)
            };
            (t * 1e6).round_ties_even() / 1e6
        }
    }

    pub const MIN_DB: f64 = -96.0;
    pub const MAX_DB: f64 = 0.0;
    pub const MAX_HW: u8 = 192;

    /// Convert a monitor or headphone encoder code (0…192) to dB.
    pub fn db_from_hw(code: u8) -> f64 {
        (f64::from(code) - f64::from(MAX_HW)) / 2.0
    }

    /// Only exact, in-range half-dB readings identify a hardware position.
    /// Test the fraction before adding the offset to preserve tiny errors near 0 dB.
    pub fn hw_from_db_exact(db: f64) -> Option<u8> {
        if !(MIN_DB..=MAX_DB).contains(&db) || (2.0 * db).fract() != 0.0 {
            return None;
        }
        Some((f64::from(MAX_HW) + 2.0 * db) as u8)
    }

    /// Tapered 0…1 → dB (a multiple of 0.5).
    pub fn db_from_tapered(t: f64) -> f64 {
        db_from_hw(hw_from_tapered(t))
    }

    pub fn tapered_from_db(db: f64) -> f64 {
        default_taper().tapered_from_db(db)
    }

    pub fn hw_from_tapered(t: f64) -> u8 {
        default_taper().hw_from_tapered(t)
    }

    /// Every hardware code the knob can produce (the captured sweep).
    pub fn codes() -> &'static [u8] {
        &default_taper().sweep
    }
}

/// Pan (`Pan`, `Pan2`, send `Pan`) is linear −1 (L100) … 0 (C) … +1 (R100).
pub mod pan {
    /// Pan −1…1 → knob 0…1.
    pub fn knob_from_pan(p: f64) -> f64 {
        (p.clamp(-1.0, 1.0) + 1.0) / 2.0
    }

    /// Knob 0…1 → pan −1…1.
    pub fn pan_from_knob(k: f64) -> f64 {
        k.clamp(0.0, 1.0) * 2.0 - 1.0
    }

    /// Console's readout: `L100` … `C` … `R100`.
    pub fn label(p: f64) -> String {
        let n = (p.abs() * 100.0).round() as i64;
        if n == 0 {
            return "C".to_owned();
        }
        format!("{}{n}", if p < 0.0 { 'L' } else { 'R' })
    }
}

/// Console's fader readout (Rack.dll 0x181bb1294, also aux faders and mini sends): `-∞` below
/// −143.9 dB, otherwise the engine's 32-bit value to one decimal (`%.1f`), with `+` when it is
/// above 0. The sign comes from the value before rounding: −0.01 prints `-0.0`, +0.047 `+0.0`,
/// and only exactly 0 prints `0.0`.
pub fn format_db(db: f64) -> String {
    let v = db as f32;
    // `(double)v < -143.9`; NaN reads as the floor too.
    if !(v as f64 >= -143.9) {
        return "-\u{221e}".to_owned();
    }
    format!("{}{:.1}", if v > 0.0 { "+" } else { "" }, v as f64)
}

/// Console's monitor level readout (Rack.dll 0x1811e8800): `-INF` below −95.9 dB, otherwise
/// `juce::String(v, 1)` + `" dB"` (no `+`).
pub fn format_monitor_db(db: f64) -> String {
    let v = db as f32;
    if !(v as f64 >= -95.9) {
        return "-INF".to_owned();
    }
    format!("{:.1} dB", v as f64)
}

/// The headphone encoder reports its minimum, not a mute state.
pub fn format_headphone_db(db: f64) -> String {
    if db <= monitor::MIN_DB { "MIN".into() } else { format_monitor_db(db) }
}

// The engine's 361-point fader sweep (index i → dB at t = i/360), from open-apollo
// `mixer-engine/hardware.py` (captured on an Apollo x4 over 4710).
const FADER_LUT: [f64; 361] = [
    -144.0, -140.8, -137.6, -134.4, -131.1, -127.9, -124.7, -121.5, -118.3, -115.1, -111.8, -108.6,
    -105.4, -102.2, -99.0, -95.8, -92.5, -89.3, -86.1, -85.2, -84.4, -83.6, -82.7, -81.9, -81.1,
    -80.3, -79.5, -78.7, -77.8, -77.0, -76.2, -75.4, -74.6, -73.7, -72.9, -72.1, -71.3, -70.5,
    -69.6, -68.8, -68.0, -67.2, -66.4, -65.5, -64.7, -63.9, -63.1, -62.3, -61.4, -60.6, -59.8,
    -59.0, -58.2, -57.3, -56.5, -55.8, -55.4, -55.0, -54.6, -54.1, -53.7, -53.3, -52.8, -52.4,
    -52.0, -51.5, -51.1, -50.7, -50.2, -49.8, -49.4, -49.0, -48.5, -48.1, -47.7, -47.2, -46.8,
    -46.4, -45.9, -45.5, -45.1, -44.7, -44.2, -43.8, -43.4, -42.9, -42.5, -42.1, -41.6, -41.2,
    -40.8, -40.3, -39.9, -39.5, -39.1, -38.6, -38.2, -37.8, -37.3, -36.9, -36.5, -36.0, -35.6,
    -35.2, -34.7, -34.3, -33.9, -33.5, -33.0, -32.6, -32.2, -31.9, -31.6, -31.4, -31.1, -30.9,
    -30.7, -30.4, -30.2, -30.0, -29.7, -29.5, -29.3, -29.0, -28.8, -28.5, -28.3, -28.1, -27.8,
    -27.6, -27.4, -27.1, -26.9, -26.7, -26.4, -26.2, -26.0, -25.7, -25.5, -25.2, -25.0, -24.8,
    -24.5, -24.3, -24.1, -23.8, -23.6, -23.4, -23.1, -22.9, -22.6, -22.4, -22.2, -21.9, -21.7,
    -21.5, -21.2, -21.0, -20.8, -20.5, -20.3, -20.0, -19.8, -19.6, -19.3, -19.1, -18.9, -18.6,
    -18.4, -18.2, -17.9, -17.8, -17.6, -17.4, -17.2, -17.0, -16.9, -16.7, -16.5, -16.3, -16.1,
    -16.0, -15.8, -15.6, -15.4, -15.2, -15.1, -14.9, -14.7, -14.5, -14.3, -14.2, -14.0, -13.8,
    -13.6, -13.4, -13.2, -13.1, -12.9, -12.7, -12.5, -12.3, -12.2, -12.0, -11.8, -11.7, -11.5,
    -11.4, -11.2, -11.1, -10.9, -10.8, -10.6, -10.5, -10.3, -10.2, -10.0, -9.8, -9.7, -9.5, -9.4,
    -9.2, -9.1, -8.9, -8.8, -8.6, -8.5, -8.3, -8.2, -8.0, -7.9, -7.7, -7.6, -7.4, -7.3, -7.1, -6.9,
    -6.8, -6.6, -6.5, -6.3, -6.2, -6.0, -5.9, -5.7, -5.6, -5.4, -5.3, -5.1, -5.0, -4.8, -4.7, -4.5,
    -4.3, -4.2, -4.0, -3.9, -3.7, -3.6, -3.4, -3.3, -3.1, -3.0, -2.8, -2.7, -2.5, -2.4, -2.2, -2.1,
    -1.9, -1.8, -1.6, -1.4, -1.3, -1.1, -1.0, -0.8, -0.7, -0.5, -0.4, -0.2, -0.1, 0.1, 0.2, 0.4,
    0.5, 0.7, 0.8, 1.0, 1.2, 1.3, 1.5, 1.6, 1.8, 1.9, 2.1, 2.2, 2.4, 2.5, 2.7, 2.8, 3.0, 3.1, 3.3,
    3.4, 3.6, 3.8, 3.9, 4.1, 4.2, 4.4, 4.5, 4.7, 4.8, 5.0, 5.1, 5.3, 5.4, 5.6, 5.7, 5.9, 6.0, 6.2,
    6.3, 6.5, 6.7, 6.8, 7.0, 7.1, 7.3, 7.4, 7.6, 7.7, 7.9, 8.0, 8.2, 8.3, 8.5, 8.6, 8.8, 8.9, 9.1,
    9.2, 9.4, 9.6, 9.7, 9.9, 10.0, 10.2, 10.3, 10.5, 10.6, 10.8, 10.9, 11.1, 11.2, 11.4, 11.5,
    11.7, 11.8, 12.0,
];
