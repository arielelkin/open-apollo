//! Command line and where things are.

use std::path::{Path, PathBuf};

use crate::steps::StepId;

pub const USAGE: &str = "\
open-apollo-setup: set up open-apollo with your own UAD install

USAGE:
  open-apollo-setup [--demo] [--data DIR] [--repo DIR] [--step STEP] [--auto] [--window-size WxH]

  Setup always installs fresh: one privileged run (scripts/setup-root.sh, one
  password prompt) removes any earlier open-apollo install, imports the art,
  extracts the firmware and installs the driver; then the Console is built.

  --demo        Simulate the install and the Console build: fake log lines, no
                pkexec, no builds, nothing removed or written. Scanning still runs
                for real (read-only toward your UAD install).
  --data DIR    Import Console art into DIR instead of ~/.local/share/open-apollo
  --repo DIR    The open-apollo checkout holding scripts/setup-root.sh
                (default: found from this program's or the current folder)
  --step STEP   Open on STEP: welcome, system, find, review, remove, import,
                firmware, driver, console, done
  --auto        With --demo: walk through the steps by itself, stopping at --step
                (default: done). For showing the flow and taking screenshots.
  --window-size WxH  Initial window size in points (default 1040x720)
  -h, --help    Show this help

Environment: OA_SETUP_EXTRACTOR  the oa-assets program the install runs (default:
             oa-assets next to this program, else on PATH)";

#[derive(Clone, Debug, PartialEq)]
pub struct Options {
    pub demo: bool,
    pub data: PathBuf,
    /// `data` is the default folder, which uaconsole finds by itself.
    pub data_is_default: bool,
    pub repo: Option<PathBuf>,
    pub start: StepId,
    /// `--auto`: walk through the steps by itself and stop at this one.
    pub auto_until: Option<StepId>,
    pub window_size: [f32; 2],
}

#[derive(Debug, PartialEq)]
pub enum Parsed {
    Run(Options),
    Help,
}

pub fn parse(args: impl IntoIterator<Item = String>) -> Result<Parsed, String> {
    let mut it = args.into_iter();
    let mut demo = false;
    let mut data = None;
    let mut repo = None;
    let mut step = None;
    let mut auto = false;
    let mut window_size = [1040.0, 720.0];
    while let Some(a) = it.next() {
        let (flag, inline) = match a.split_once('=') {
            Some((f, v)) if f.starts_with("--") => (f.to_string(), Some(v.to_string())),
            _ => (a.clone(), None),
        };
        let mut value = |name: &str| inline.clone().or_else(|| it.next()).ok_or(format!("{name} needs a value"));
        match flag.as_str() {
            "--demo" => demo = true,
            "--auto" => auto = true,
            "--data" => data = Some(PathBuf::from(value("--data")?)),
            "--repo" => repo = Some(PathBuf::from(value("--repo")?)),
            "--step" => {
                let v = value("--step")?;
                step = Some(StepId::parse(&v).ok_or(format!("unknown step {v}"))?);
            }
            "--window-size" => {
                let v = value("--window-size")?;
                window_size = parse_wxh(&v).ok_or(format!("--window-size takes WxH, e.g. 1040x900, not {v}"))?;
            }
            "-h" | "--help" => return Ok(Parsed::Help),
            other => return Err(format!("unknown option {other}")),
        }
    }
    if auto && !demo {
        return Err("--auto only works with --demo".into());
    }
    let default_data = oa_assets::data_dir();
    let data = data.map(absolute).unwrap_or_else(|| default_data.clone());
    let data_is_default = data == default_data;
    let repo = match repo {
        Some(r) if is_repo(&r) => Some(absolute(r)),
        Some(r) => return Err(format!("{} isn't an open-apollo checkout (no scripts/setup-root.sh)", r.display())),
        None => find_repo(),
    };
    let (start, auto_until) = match auto {
        true => (StepId::Welcome, Some(step.unwrap_or(StepId::Done))),
        false => (step.unwrap_or(StepId::Welcome), None),
    };
    Ok(Parsed::Run(Options { demo, data, data_is_default, repo, start, auto_until, window_size }))
}

/// `1040x900` -> [1040.0, 900.0]; at least the window's minimum size.
fn parse_wxh(s: &str) -> Option<[f32; 2]> {
    let (w, h) = s.split_once(['x', 'X'])?;
    let (w, h): (f32, f32) = (w.trim().parse().ok()?, h.trim().parse().ok()?);
    (w >= 860.0 && h >= 560.0 && w <= 8192.0 && h <= 8192.0).then_some([w, h])
}

fn absolute(p: PathBuf) -> PathBuf {
    if p.is_absolute() { p } else { std::env::current_dir().map(|d| d.join(&p)).unwrap_or(p) }
}

pub fn is_repo(p: &Path) -> bool {
    p.join("scripts/setup-root.sh").is_file() && p.join("console-rs").is_dir()
}

/// `$OPEN_APOLLO_REPO`, else the checkout this program was built in or run from.
pub fn find_repo() -> Option<PathBuf> {
    if let Some(r) = std::env::var_os("OPEN_APOLLO_REPO").map(PathBuf::from).filter(|r| is_repo(r)) {
        return Some(r);
    }
    let starts = [std::env::current_exe().ok(), std::env::current_dir().ok()];
    starts.into_iter().flatten().find_map(|s| s.ancestors().find(|a| is_repo(a)).map(Path::to_path_buf))
}

/// The installed uaconsole: on PATH, or where install-uaconsole.sh puts it.
pub fn installed_console() -> Option<PathBuf> {
    crate::syscheck::in_path("uaconsole").or_else(|| {
        let p = PathBuf::from(std::env::var_os("HOME")?).join(".local/bin/uaconsole");
        p.is_file().then_some(p)
    })
}

/// Capture the ordinary menu choice before setup removes the previous installation.
/// Only remember which binary it belongs to. Never run or parse arbitrary Exec arguments.
pub fn panel_console(restore_if_removed: bool) -> Option<PathBuf> {
    let home = PathBuf::from(std::env::var_os("HOME")?);
    let data = std::env::var_os("XDG_DATA_HOME").map(PathBuf::from);
    panel_console_in(&home, data.as_deref(), restore_if_removed)
}

fn panel_console_in(home: &Path, data: Option<&Path>, restore_if_removed: bool) -> Option<PathBuf> {
    let prefix = home.join(".local");
    if !home.is_absolute() || prefix.join("lib/open-apollo/console/.installed-by-uaconsole").is_file() {
        return None;
    }
    let bin = prefix.join("bin/uaconsole");
    // Match desktop_exec in install-uaconsole.sh. A bare PATH fallback is ambiguous.
    let path = bin.to_str()?;
    if !path.bytes().all(|b| b.is_ascii_alphanumeric() || b"._/@+,= -".contains(&b)) {
        return None;
    }
    let quote = if path.contains(' ') { "\"" } else { "" };
    let expected = format!("Exec={quote}{path}{quote} --layout panel --writes");
    let default_data = prefix.join("share");
    let data = data.filter(|p| !p.as_os_str().is_empty()).unwrap_or(&default_data);
    let entry = data.join("applications/uaconsole.desktop");
    // A previous attempt can fail after removing the menu. Always prefer a new entry.
    if restore_if_removed && matches!(entry.try_exists(), Ok(false)) {
        return Some(bin);
    }
    if !entry.is_file() {
        return None;
    }
    let desktop = std::fs::read_to_string(entry).ok()?;
    let mut primary = false;
    let mut found = false;
    for line in desktop.lines() {
        if line.starts_with('[') {
            primary = line == "[Desktop Entry]";
        } else if primary && line.starts_with("Exec=") {
            if found || line != expected {
                return None;
            }
            found = true;
        }
    }
    found.then_some(bin)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn run(args: &[&str]) -> Result<Parsed, String> {
        parse(args.iter().map(|s| s.to_string()))
    }

    #[test]
    fn panel_choice_survives_removal_and_belongs_to_the_user_binary() {
        let home = std::env::temp_dir().join(format!("oa setup panel {}", std::process::id()));
        std::fs::create_dir(&home).unwrap();
        let bin = home.join(".local/bin/uaconsole");
        let entry = home.join(".local/share/applications/uaconsole.desktop");
        std::fs::create_dir_all(entry.parent().unwrap()).unwrap();
        let menu = format!("[Desktop Entry]\nExec=\"{}\" --layout panel --writes\n", bin.display());
        std::fs::write(&entry, menu).unwrap();
        let saved = panel_console_in(&home, None, false);
        std::fs::remove_file(&entry).unwrap();
        assert_eq!(saved.as_deref(), Some(bin.as_path()));
        assert_ne!(saved.as_deref(), Some(Path::new("/usr/bin/uaconsole")));
        assert!(panel_console_in(&home, None, false).is_none());
        assert_eq!(panel_console_in(&home, None, true), saved);
        std::fs::write(&entry, format!("[Desktop Entry]\nExec=\"{}\" --writes\n", bin.display())).unwrap();
        assert!(panel_console_in(&home, None, true).is_none());
        std::fs::remove_dir_all(home).unwrap();
    }

    #[test]
    fn panel_choice_requires_the_ordinary_primary_entry_in_the_selected_data_dir() {
        let home = std::env::temp_dir().join(format!("oa-setup-panel-{}", std::process::id()));
        std::fs::create_dir(&home).unwrap();
        let data = home.join("custom");
        let entry = data.join("applications/uaconsole.desktop");
        std::fs::create_dir_all(entry.parent().unwrap()).unwrap();
        let bin = home.join(".local/bin/uaconsole");
        let panel = format!("Exec={} --layout panel --writes", bin.display());
        for body in [
            format!("Exec={} --writes", bin.display()),
            format!("[Desktop Action Panel]\n{panel}"),
            format!("{panel}\nExec=other"),
            format!("{panel} --extra"),
            "Exec=uaconsole --layout panel --writes".into(),
            "Exec=/usr/bin/uaconsole --layout panel --writes".into(),
        ] {
            std::fs::write(&entry, format!("[Desktop Entry]\n{body}\n")).unwrap();
            assert!(panel_console_in(&home, Some(&data), false).is_none(), "{body}");
        }
        std::fs::write(&entry, format!("[Desktop Entry]\n{panel}\n[Desktop Action Other]\nExec=other")).unwrap();
        assert_eq!(panel_console_in(&home, Some(&data), false), Some(bin));
        assert!(panel_console_in(&home, None, false).is_none());
        let marker = home.join(".local/lib/open-apollo/console/.installed-by-uaconsole");
        std::fs::create_dir_all(marker.parent().unwrap()).unwrap();
        std::fs::write(marker, "").unwrap();
        assert!(panel_console_in(&home, Some(&data), false).is_none());
        std::fs::remove_dir_all(home).unwrap();
    }

    #[test]
    fn parses_flags() {
        let Parsed::Run(o) = run(&["--demo", "--data", "/tmp/x", "--step", "driver"]).unwrap() else { panic!() };
        assert!(USAGE.contains("review, remove, import"), "every step is listed");
        assert!(o.demo && o.auto_until.is_none());
        assert_eq!(o.data, PathBuf::from("/tmp/x"));
        assert!(!o.data_is_default);
        assert_eq!(o.start, StepId::Driver);
        let Parsed::Run(o) = run(&["--data=/tmp/y", "--step=find"]).unwrap() else { panic!() };
        assert_eq!((o.data, o.start), (PathBuf::from("/tmp/y"), StepId::Find));
        assert_eq!(run(&["--help"]), Ok(Parsed::Help));
        assert!(run(&["--step", "bogus"]).is_err());
        assert!(run(&["--data"]).is_err());
        assert!(run(&["--auto"]).is_err(), "--auto needs --demo");
        assert!(run(&["--repo", "/nonexistent"]).is_err());
        let Parsed::Run(o) = run(&["--window-size", "1100x900"]).unwrap() else { panic!() };
        assert_eq!(o.window_size, [1100.0, 900.0]);
        assert!(run(&["--window-size", "100x100"]).is_err());
        assert!(run(&["--window-size=wide"]).is_err());
        let Parsed::Run(o) = run(&["--demo", "--auto", "--step", "console"]).unwrap() else { panic!() };
        assert_eq!((o.start, o.auto_until), (StepId::Welcome, Some(StepId::Console)), "--auto walks from the start");
        let Parsed::Run(o) = run(&["--demo", "--auto"]).unwrap() else { panic!() };
        assert_eq!(o.auto_until, Some(StepId::Done));
    }

    #[test]
    fn finds_this_checkout() {
        let here = Path::new(env!("CARGO_MANIFEST_DIR"));
        let repo = here.ancestors().find(|a| is_repo(a));
        assert!(repo.is_some(), "the crate lives in an open-apollo checkout");
    }
}
