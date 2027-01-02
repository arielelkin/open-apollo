//! Numbers from console-port/protocol/ui-to-path.md and the live Apollo x4 tree.

use std::collections::BTreeSet;

use ua_engine::tapers::{self, fader, monitor, pan, preamp};

fn close(a: f64, b: f64, tol: f64) -> bool {
    (a - b).abs() < tol
}

#[test]
fn fader_unity_and_ends() {
    assert!(close(fader::UNITY, 0.7818182, 1e-7));
    assert!(close(fader::db_from_tapered(0.7818182), 0.0, 1e-4));
    assert_eq!(fader::db_from_tapered(1.0), 12.0);
    assert_eq!(fader::db_from_tapered(0.0), -144.0);
    assert!(close(fader::tapered_from_db(0.0), 43.0 / 55.0, 1e-12));
    assert_eq!(fader::tapered_from_db(12.0), 1.0);
    assert_eq!(fader::tapered_from_db(-200.0), 0.0);
}

#[test]
fn fader_lower_table_anchors() {
    for (t, db) in [
        (0.05, -86.1),
        (0.10, -71.3),
        (0.15, -56.5),
        (0.20, -48.5),
        (0.25, -40.8),
        (0.30, -33.0),
        (0.35, -28.3),
        (0.40, -24.1),
        (0.45, -19.8),
        (0.50, -16.1),
    ] {
        assert!(
            close(fader::db_from_tapered(t), db, 0.051),
            "{t} → {}",
            fader::db_from_tapered(t)
        );
        assert!(
            close(fader::tapered_from_db(db), t, 0.002),
            "{db} → {}",
            fader::tapered_from_db(db)
        );
    }
}

#[test]
fn fader_linear_section() {
    // dB = 55t − 43 above t = 0.5528.
    assert!(close(fader::db_from_tapered(0.6), -10.0, 1e-9));
    assert!(close(fader::tapered_from_db(-6.0), 37.0 / 55.0, 1e-12));
    // Live engine pairs (tapered, dB) read from the Apollo x4 tree.
    for (t, db) in [
        (0.7816363573074341, -0.009999999776482582),
        (0.782672643661499, 0.04699379950761795),
        (0.6114145517349243, -9.372200012207031),
        (0.6727272868156433, -6.0),
    ] {
        assert!(close(fader::db_from_tapered(t), db, 1e-4));
    }
}

#[test]
fn fader_is_monotonic_and_round_trips() {
    let mut last = f64::NEG_INFINITY;
    for i in 0..=10_000 {
        let db = fader::db_from_tapered(i as f64 / 10_000.0);
        assert!(db >= last);
        last = db;
    }
    for i in 0..=224 {
        let db = -100.0 + i as f64 * 0.5;
        assert!(
            close(fader::db_from_tapered(fader::tapered_from_db(db)), db, 0.15),
            "{db}"
        );
    }
}

#[test]
fn preamp_taper() {
    assert_eq!(preamp::db_from_tapered(0.0), 10.0);
    assert_eq!(preamp::db_from_tapered(1.0), 65.0);
    assert_eq!(preamp::db_from_tapered(0.5), 38.0); // 37.5 rounds up
    assert_eq!(preamp::db_from_tapered(0.3148148059844971), 27.0); // live input 0
    assert_eq!(preamp::db_from_tapered(0.5636363636363636), 41.0); // open-apollo state file
    assert!(close(preamp::tapered_from_db(41.0), 31.0 / 55.0, 1e-12));
    assert_eq!(preamp::tapered_from_db(0.0), 0.0);
    for db in 10..=65 {
        assert_eq!(
            preamp::db_from_tapered(preamp::tapered_from_db(db as f64)),
            db as f64
        );
    }
}

#[test]
fn monitor_anchors() {
    for (t, db) in [
        (0.0, -96.0),
        (0.0111, -95.5),
        (0.0278, -75.0),
        (0.0472, -60.0),
        (0.0667, -55.0),
        (0.1583, -40.0),
        (0.325, -20.0),
        (0.4361, -15.0),
        (0.6222, -10.0),
        (0.7694, -6.0),
        (0.8806, -3.0),
        (0.992, 0.0),
        (1.0, 0.0),
    ] {
        assert_eq!(monitor::db_from_tapered(t), db, "t = {t}");
    }
}

#[test]
fn exact_monitor_readback_keeps_every_half_db_without_rounding() {
    assert_eq!(tapers::format_monitor_db(monitor::MIN_DB), "-INF");
    assert_eq!(tapers::format_headphone_db(monitor::MIN_DB), "MIN");
    assert_eq!(tapers::format_headphone_db(-95.5), "-95.5 dB");
    for code in 0..=192 {
        let db = (f64::from(code) - 192.0) / 2.0;
        assert_eq!(monitor::db_from_hw(code), db);
        assert_eq!(monitor::hw_from_db_exact(db), Some(code));
    }
    for db in [
        -96.5,
        -2.25,
        -f64::EPSILON,
        f64::EPSILON,
        0.5,
        f64::NAN,
        f64::NEG_INFINITY,
        f64::INFINITY,
    ] {
        assert_eq!(monitor::hw_from_db_exact(db), None, "{db:?}");
    }
}

#[test]
fn monitor_defaults_and_round_trip() {
    assert_eq!(monitor::db_from_tapered(0.0740741), -55.0); // tree default
    assert_eq!(monitor::db_from_tapered(0.09259258955717087), -52.0); // live
    // Every dB the knob can produce round-trips exactly. From −17 dB up that is every 0.5 dB
    // step; below, the knob jumps (−95.5 → −75 → −60 → −55 → −52 …).
    for code in monitor::codes().iter().collect::<BTreeSet<_>>() {
        let db = (*code as f64 - 192.0) / 2.0;
        assert_eq!(monitor::db_from_tapered(monitor::tapered_from_db(db)), db);
    }
    let mut db = -17.0;
    while db <= 0.0 {
        assert_eq!(monitor::db_from_tapered(monitor::tapered_from_db(db)), db);
        db += 0.5;
    }
    for i in 0..=1000 {
        let v = monitor::db_from_tapered(i as f64 / 1000.0);
        assert_eq!(v % 0.5, 0.0);
    }
}

#[test]
fn pan_labels() {
    assert_eq!(pan::label(0.0), "C");
    assert_eq!(pan::label(-1.0), "L100");
    assert_eq!(pan::label(1.0), "R100");
    assert_eq!(pan::label(0.5), "R50");
    assert_eq!(pan::label(-0.254), "L25");
    assert_eq!(pan::label(0.004), "C");
    assert_eq!(pan::knob_from_pan(0.0), 0.5);
    assert_eq!(pan::pan_from_knob(0.0), -1.0);
    assert!(close(
        pan::pan_from_knob(pan::knob_from_pan(0.3)),
        0.3,
        1e-12
    ));
}

#[test]
fn db_readout() {
    // Rack.dll 0x181bb1294: the sign of the unrounded value, `-∞` below −143.9.
    assert_eq!(tapers::format_db(-144.0), "-\u{221e}");
    assert_eq!(tapers::format_db(-143.95), "-\u{221e}");
    assert_eq!(tapers::format_db(-143.8), "-143.8");
    assert_eq!(tapers::format_db(0.0), "0.0");
    assert_eq!(tapers::format_db(-0.009_999_999_776_482_582), "-0.0");
    assert_eq!(tapers::format_db(0.046_993_799_507_617_95), "+0.0");
    assert_eq!(tapers::format_db(-3.337_860_107_421_875e-6), "-0.0");
    assert_eq!(tapers::format_db(3.04), "+3.0");
    assert_eq!(tapers::format_db(-9.372_200_012_207_031), "-9.4");
    assert_eq!(tapers::format_db(-12.66), "-12.7");
    // Rack.dll 0x1811e8800.
    assert_eq!(tapers::format_monitor_db(-96.0), "-INF");
    // The engine's float −95.9 is just below the double −95.9.
    assert_eq!(tapers::format_monitor_db(-95.9), "-INF");
    assert_eq!(tapers::format_monitor_db(-95.8), "-95.8 dB");
    assert_eq!(tapers::format_monitor_db(-52.0), "-52.0 dB");
    assert_eq!(tapers::format_monitor_db(-0.01), "-0.0 dB");
}

#[test]
fn monitor_models_follow_the_daemon_descriptors_and_half_db_readbacks() {
    let dir = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../devices");
    for file in std::fs::read_dir(dir).unwrap() {
        let path = file.unwrap().path();
        if path.extension().and_then(|s| s.to_str()) != Some("json") { continue; }
        let desc: serde_json::Value = serde_json::from_slice(&std::fs::read(path).unwrap()).unwrap();
        let name = desc["model"].as_str().unwrap();
        if !(name.starts_with("Apollo ") || name == "Arrow") { continue; }
        assert!(monitor::known_model(name));
        let Some(levels) = desc["monitor_taper"]["db"].as_array() else {
            assert!(monitor::for_model(name).is_none());
            continue;
        };
        let taper = monitor::for_model(name).unwrap();
        assert_eq!(taper.command_from_hw(193), None);
        let steps = taper.steps();
        assert_eq!(levels.len(), usize::from(steps) + 1);
        for (tick, level) in levels.iter().enumerate() {
            let db = level.as_f64().unwrap();
            assert_eq!(taper.db_from_tapered(tick as f64 / f64::from(steps)), db, "{name}");
            assert_eq!(taper.floor_step(db), tick as u16);
        }
        let mut last = -1.0;
        for code in 0..=192 {
            let db = monitor::db_from_hw(code);
            let position = taper.tapered_from_db(db);
            let write = taper.command_from_hw(code).unwrap();
            assert_eq!(taper.db_from_tapered(write), db, "{name} code {code}");
            assert_eq!(taper.db_from_tapered(f64::from(write as f32)), db);
            assert_eq!(taper.db_from_tapered((write * 1e6).round() / 1e6), db);
            assert!(position > last && position <= 1.0);
            last = position;
            let tick = taper.floor_step(db);
            assert!(levels[usize::from(tick)].as_f64().unwrap() <= db);
            if tick < steps { assert!(levels[usize::from(tick + 1)].as_f64().unwrap() > db); }
        }
    }
    assert!(!monitor::known_model("Unknown"));
    assert!(!monitor::known_model("Realtime Rack (MADI)"));
    let x4 = monitor::for_model("Apollo x4").unwrap();
    let x8p = monitor::for_model("Apollo x8p").unwrap();
    assert_eq!(x4.db_from_tapered(0.5), -13.5);
    assert_eq!(x8p.db_from_tapered(0.5), -12.0);
    assert_eq!(x4.tapered_from_db(-84.0), 0.028184);
    assert_eq!(x8p.tapered_from_db(-84.0), 0.032520);
}

#[test]
fn monitor_commands_round_trip_through_python_daemon() {
    use std::process::{Command, Stdio};

    // Only the pure converters are used. No router, daemon or device is opened.
    let script = r#"
import json, sys
import hardware, model_features

for path, commands in json.load(sys.stdin):
    with open(path) as f:
        desc = json.load(f)
    table = model_features.monitor_taper_table(desc)
    if table is None or hardware.set_monitor_taper(table) != desc["monitor_taper"]["steps"]:
        raise ValueError(f"{path}: taper not installed")
    for code, command in enumerate(commands):
        actual = hardware.monitor_tapered_to_hw(command)
        if actual != code:
            raise ValueError(f"{path}: code {code} -> {command} -> {actual}")
"#;
    let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..");
    let mut cases = Vec::new();
    for file in std::fs::read_dir(root.join("devices")).unwrap() {
        let path = file.unwrap().path();
        if path.extension().and_then(|s| s.to_str()) != Some("json") { continue; }
        let desc: serde_json::Value = serde_json::from_slice(&std::fs::read(&path).unwrap()).unwrap();
        if desc["monitor_taper"].is_null() { continue; }
        let name = desc["model"].as_str().unwrap();
        // MADI shares the x8p curve but is deliberately absent from the Console registry.
        let model = if name == "Realtime Rack (MADI)" { "Apollo x8p" } else { name };
        let taper = monitor::for_model(model).unwrap();
        let commands: Vec<_> = (0..=192).map(|code| taper.command_from_hw(code).unwrap()).collect();
        cases.push((path, commands));
    }
    assert!(!cases.is_empty());

    let python = std::env::var("OA_TEST_PYTHON").unwrap_or_else(|_| "python3".into());
    let mut child = match Command::new(python)
        .current_dir(root.join("mixer-engine"))
        .args(["-B", "-c", script])
        .stdin(Stdio::piped())
        .spawn()
    {
        Ok(child) => child,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound
            && std::env::var_os("OA_REQUIRE_DAEMON_E2E").is_none() => {
            eprintln!("skipped monitor round trip without Python or mixer-engine");
            return;
        }
        Err(e) => panic!("cannot start Python for monitor round trip: {e}"),
    };
    let sent = serde_json::to_writer(child.stdin.take().unwrap(), &cases);
    assert!(child.wait().unwrap().success());
    sent.unwrap();
}
