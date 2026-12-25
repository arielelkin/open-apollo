// SPDX-License-Identifier: GPL-2.0-only
//! Exercise the real Console, local supervisor and CLI without a device,
//! display, UA artwork or third-party Python packages.
#[cfg(target_os = "linux")]
#[test]
fn shared_monitor_session() {
    use std::{env, path::Path, process::Command};
    let required = env::var_os("GITHUB_ACTIONS").is_some()
        || env::var("OA_REQUIRE_MONITOR_TEST").as_deref() == Ok("1");
    let tests = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../mixer-engine/tests");
    let script = tests.join("test_monitor_console.py");
    if !script.is_file() {
        assert!(!required, "missing {}", script.display());
        return;
    }
    let status = Command::new("python3")
        .arg("-B").arg(script)
        .env("OA_TEST_UACONSOLE", env!("CARGO_BIN_EXE_uaconsole"))
        .env("OA_REQUIRE_MONITOR_TEST", if required { "1" } else { "0" })
        .status().expect("launch Python monitor integration test");
    assert!(status.success());
}
