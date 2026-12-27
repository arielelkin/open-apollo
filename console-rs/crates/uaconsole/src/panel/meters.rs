//! Present small fluctuations in the bottom 6 dB of the scale together.
//! The observer and its peak/clip detection continue at their full rate.
use std::time::{Duration, Instant};
use ua_engine::{MeterPaths, MeterReading, Store};

#[derive(Default)]
pub struct Meters {
    /// Only the window renderer can reuse a layer beneath the meters.
    pub separate_layer: bool,
    // Two inputs followed by monitor L/R. One deadline avoids alternating
    // redraws as each channel settles.
    shown: [MeterReading; 4],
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
        self.shown.fill(MeterReading::SILENT);
    }

    pub fn begin(&mut self, now: Instant) {
        if self.sampled.is_none_or(|t| now.duration_since(t) >= Duration::from_millis(250)) {
            self.sampled = Some(now);
            self.shown.fill(MeterReading::SILENT);
        }
    }

    pub fn read(&mut self, i: usize, store: &Store, path: Option<&MeterPaths>) -> MeterReading {
        let next = path.map_or(MeterReading::SILENT, |m| store.meters().reading(&m.base));
        self.update(i, next)
    }

    fn update(&mut self, i: usize, next: MeterReading) -> MeterReading {
        let old = self.shown[i];
        if quiet(old)
            && quiet(next)
            && (next.level_db - old.level_db).abs() < 6.0
            && (next.peak_db - old.peak_db).abs() < 6.0
        {
            return old;
        }
        self.shown[i] = next;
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
        assert_eq!(meters.update(0, level(-58.0)), level(-58.0));
        for ms in [50, 100, 150, 200, 249] {
            meters.begin(t + Duration::from_millis(ms));
            assert_eq!(meters.update(0, level(-56.3)), level(-58.0));
            assert_eq!(meters.update(3, level(-61.0)), level(-61.0));
            assert_eq!(meters.update(3, level(-60.0)), level(-61.0));
        }
        meters.begin(t + Duration::from_millis(250));
        assert_eq!(meters.update(0, level(-56.3)), level(-56.3));
        assert_eq!(meters.update(3, level(-60.0)), level(-60.0));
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
            assert_eq!(meters.update(1, level(-57.0)), level(-57.0));
            assert_eq!(meters.update(1, event), event);
            assert_eq!(meters.update(1, level(-57.0)), level(-57.0));
        }
    }

    #[test]
    fn a_quiet_recovery_does_not_reuse_the_pre_gap_reading() {
        let mut meters = Meters::default();
        meters.begin(Instant::now());
        meters.update(2, level(-60.0));
        meters.update(2, MeterReading::SILENT);
        assert_eq!(meters.update(2, level(-59.0)), level(-59.0));
        assert_eq!(meters.update(2, level(-58.0)), level(-59.0));
    }
}
