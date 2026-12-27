//! Present small fluctuations in the bottom 6 dB of the scale together.
//! The observer and its peak/clip detection continue at their full rate.
use std::collections::HashMap;
use std::time::{Duration, Instant};
use ua_engine::{MeterPaths, MeterReading, Store};

#[derive(Default)]
pub struct Meters {
    /// Only the window renderer can reuse a layer beneath the meters.
    pub separate_layer: bool,
    // Keep a quiet reading with its physical path when rows move. One
    // deadline bounds the cache and avoids alternating per-channel redraws.
    shown: HashMap<String, MeterReading>,
    sampled: Option<Instant>,
}

fn quiet(r: MeterReading) -> bool {
    !r.clip
        && r.level_db > MeterReading::FLOOR
        && r.peak_db > MeterReading::FLOOR
        && r.level_db < -54.0
        && r.peak_db < -54.0
}

impl Meters {
    pub fn reset(&mut self) {
        self.sampled = None;
        self.shown.clear();
    }

    pub fn begin(&mut self, now: Instant) {
        if self.sampled.is_none_or(|t| now.duration_since(t) >= Duration::from_millis(250)) {
            self.sampled = Some(now);
            self.shown.clear();
        }
    }

    pub fn read(&mut self, store: &Store, path: &MeterPaths) -> MeterReading {
        let mut reading = store.meters().reading(&path.base);
        if !store.tree().panel_reports(&path.clip()) { reading.clip = false; }
        if !store.tree().panel_reports(&path.peak()) { reading.peak_db = MeterReading::FLOOR; }
        self.update(&path.base, reading)
    }

    fn update(&mut self, path: &str, next: MeterReading) -> MeterReading {
        let Some(old) = self.shown.get_mut(path) else {
            self.shown.insert(path.to_owned(), next);
            return next;
        };
        if quiet(*old)
            && quiet(next)
            && (next.level_db - old.level_db).abs() < 6.0
            && (next.peak_db - old.peak_db).abs() < 6.0
        {
            return *old;
        }
        *old = next;
        next
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn level(db: f32) -> MeterReading {
        MeterReading { level_db: db, peak_db: db, ..MeterReading::SILENT }
    }

    #[test]
    fn near_floor_variation_shares_a_presentation_deadline() {
        let mut meters = Meters::default();
        let t = Instant::now();
        meters.begin(t);
        assert_eq!(meters.update("lane/0", level(-58.0)), level(-58.0));
        for ms in [50, 100, 150, 200, 249] {
            meters.begin(t + Duration::from_millis(ms));
            assert_eq!(meters.update("lane/0", level(-56.3)), level(-58.0));
            assert_eq!(meters.update("lane/3", level(-61.0)), level(-61.0));
            assert_eq!(meters.update("lane/3", level(-60.0)), level(-61.0));
        }
        meters.begin(t + Duration::from_millis(250));
        assert_eq!(meters.update("lane/0", level(-56.3)), level(-56.3));
        assert_eq!(meters.update("lane/3", level(-60.0)), level(-60.0));
    }

    #[test]
    fn onset_clip_loss_and_recovery_always_show_immediately() {
        let mut meters = Meters::default();
        meters.begin(Instant::now());
        for event in [
            level(-54.0),
            level(-63.0),
            level(-15.0),
            MeterReading { peak_db: -53.0, ..level(-57.0) },
            MeterReading { peak_db: MeterReading::FLOOR, ..level(-57.0) },
            MeterReading { clip: true, ..level(-57.0) },
            MeterReading::SILENT,
        ] {
            assert_eq!(meters.update("lane/1", level(-57.0)), level(-57.0));
            assert_eq!(meters.update("lane/1", event), event);
            assert_eq!(meters.update("lane/1", level(-57.0)), level(-57.0));
        }
    }

    #[test]
    fn a_quiet_recovery_does_not_reuse_the_pre_gap_reading() {
        let mut meters = Meters::default();
        meters.begin(Instant::now());
        meters.update("lane/2", level(-60.0));
        meters.update("lane/2", MeterReading::SILENT);
        assert_eq!(meters.update("lane/2", level(-59.0)), level(-59.0));
        assert_eq!(meters.update("lane/2", level(-58.0)), level(-59.0));
    }
}
