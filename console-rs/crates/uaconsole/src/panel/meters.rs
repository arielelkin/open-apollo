//! Present small fluctuations in the bottom 6 dB of the scale together.
//! The observer and its peak/clip detection continue at their full rate.
use std::collections::HashMap;
use std::time::{Duration, Instant};
use engine_model::EngineMixer;
use ua_engine::{MeterPaths, MeterReading};

#[derive(Default)]
pub struct Meters {
    /// Only the window renderer can reuse a layer beneath the meters.
    pub separate_layer: bool,
    // Keep a quiet reading with its physical path when rows move. One
    // deadline bounds the cache and avoids alternating per-channel redraws.
    shown: HashMap<String, MeterReading>,
    sampled: Option<(u64, Instant)>,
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

    pub fn begin(&mut self, revision: u64, now: Instant) {
        if self.sampled.is_none_or(|(tree, t)| tree != revision || now.duration_since(t) >= Duration::from_millis(250)) {
            self.sampled = Some((revision, now));
            self.shown.clear();
        }
    }

    pub fn read(&mut self, mixer: &EngineMixer, path: &MeterPaths) -> Option<MeterReading> {
        self.sample(&path.base, mixer.surface_meter_sample(path))
    }

    fn sample(&mut self, path: &str, next: Option<MeterReading>) -> Option<MeterReading> {
        let Some(next) = next else {
            self.shown.remove(path);
            return None;
        };
        Some(self.update(path, next))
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
        meters.begin(1, t);
        assert_eq!(meters.update("lane/0", level(-58.0)), level(-58.0));
        for ms in [50, 100, 150, 200, 249] {
            meters.begin(1, t + Duration::from_millis(ms));
            assert_eq!(meters.update("lane/0", level(-56.3)), level(-58.0));
            assert_eq!(meters.update("lane/3", level(-61.0)), level(-61.0));
            assert_eq!(meters.update("lane/3", level(-60.0)), level(-61.0));
        }
        meters.begin(1, t + Duration::from_millis(250));
        assert_eq!(meters.update("lane/0", level(-56.3)), level(-56.3));
        meters.begin(2, t + Duration::from_millis(251));
        assert_eq!(meters.update("lane/0", level(-58.0)), level(-58.0));
        assert_eq!(meters.update("lane/3", level(-60.0)), level(-60.0));
    }

    #[test]
    fn onset_clip_loss_and_recovery_always_show_immediately() {
        let mut meters = Meters::default();
        meters.begin(1, Instant::now());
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
        meters.begin(1, Instant::now());
        meters.update("lane/2", level(-60.0));
        assert_eq!(meters.sample("lane/2", None), None);
        assert_eq!(meters.sample("lane/2", Some(level(-59.0))), Some(level(-59.0)));
        assert_eq!(meters.update("lane/2", level(-58.0)), level(-59.0));
    }
}
