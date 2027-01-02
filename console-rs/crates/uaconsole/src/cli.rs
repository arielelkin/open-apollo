//! Command line.

use std::fmt;
use std::path::PathBuf;
use std::str::FromStr;

use crate::view::ViewMode;

pub const USAGE: &str = "\
uaconsole — a native UAD Console for open-apollo

usage:
  uaconsole --layout panel [--device-index N] [--engine host[:port] [--writes] | --mock FILE]
  uaconsole --engine-socket PATH [--layout panel|console] [--writes] [--drive FILE]
  uaconsole --panel [--engine 127.0.0.1:PORT]           local front-panel observer
             [--monitor-socket PATH]                  use controls offered by a local owner (Linux)
  uaconsole --panel --desktop-session                  panel managed by a local session owner
  uaconsole [--compact] [--fit|--1to1] [--engine host[:port]] [--mock snapshot.json]
            [--preview] [--writes] [--live-meters] [--stats] [--open-plugin STRIP:SLOT]
            [--open SHEET] [--view SPEC]
  uaconsole --render out.png [--compact] [--scale N] [--size WxH] [--view SPEC] [--menu SPEC] [--menu-bar]
                                                         headless render (preview data);
                                                         --size is the window in points
  uaconsole --bench N [--compact] [--scale N]            render N frames headless, print timings
  uaconsole --drive FILE [--engine host[:port] --writes | --mock snapshot.json]
                                                         run a script headless (see crates/uaconsole/src/drive.rs)

  --open settings[:hardware|io-matrix|options|midi|network], cue-outputs,
  monitor-controller[:1], headphone-correction, plugin-scenes, meters, talkback,
  aux-sends:N, add-device, io-presets, input-source:N, tempo or about opens that window;
  snapshots shows the Snapshots section.
  --view sets the mixer view at start (window and --render), comma-separated items:
  inputs|inserts|sends|fader=0|1, small|large, fixed=0|1, overview=0|1, scroll=F, aux-scroll=F,
  browser=0|1, tab=plugins|presets, hint=0|1, aux=0|1, ctrl=0|1, scenes=0|1, scene-info=0|1,
  first=N, assign=STRIP:SLOT (e.g. --view ctrl=1,overview=1,small).
  --stats starts with the F1 overlay; --open-plugin in0:0 (or in0:unison) opens that insert's
  panel at start (window and --render). --menu opens a Console menu in --render: bar:N,
  insert:STRIP:SLOT, label:STRIP, solo:STRIP, meter:STRIP, preamp:STRIP, browser:N, then >I
  to open submenu entry I; --menu-bar draws Windows Console's in-window menu bar.

window keys: Ctrl+Q quit · Ctrl+W or Alt+F4 close window · F11 fullscreen ·
             Ctrl+0/=/- zoom · Ctrl+1 fit/1:1 · Tab compact ·
             F1 stats overlay · Esc close panel · wheel pans · Alt+wheel adjusts a knob/fader
             Panel knobs also accept plain wheel and arrow keys
             right click / long press: Console's context menus; Console's own shortcuts
             (Ctrl+Z, Ctrl+, settings, Ctrl+A auxes, Ctrl+R control room, ←/→ scroll, …)

Use --layout panel for Open Apollo's artwork-free interface with the same mixer engine
and write permissions as --layout console. A window uses the panel if there is no
Console artwork and no layout was requested. The panel shows device 0 unless
--device-index selects another engine device. A --mock snapshot is view-only.

--engine-socket selects a private local engine by absolute path (Linux, local-socket feature).
Use device 0. --writes permits only the operations offered by the local engine.
The full output profile allows MON and HP1 levels up to 0 dB, mute and unmute,
DIM on or off, and MONO. A mixer can also offer preamp gain on the current
input source. A mute-only profile can only mute MON.

Without --engine/--engine-socket/--mock the window connects to the local engine (127.0.0.1:4710); --preview
forces preview data. Engine writes (set/post) stay off unless --writes is given.";

pub const DEFAULT_ENGINE_PORT: u16 = 4710;

/// `host[:port]` (IPv6 hosts in brackets).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct EngineAddr {
    pub host: String,
    pub port: u16,
}

impl EngineAddr {
    /// The open-apollo daemon on this machine.
    pub fn local() -> Self {
        Self {
            host: "127.0.0.1".into(),
            port: DEFAULT_ENGINE_PORT,
        }
    }
}

impl FromStr for EngineAddr {
    type Err = String;
    fn from_str(s: &str) -> Result<Self, String> {
        let s = s.trim();
        let bad = || format!("bad engine address {s:?} (expected host[:port])");
        let (host, port) = if let Some(rest) = s.strip_prefix('[') {
            let (host, tail) = rest.split_once(']').ok_or_else(bad)?;
            match tail.strip_prefix(':') {
                Some(p) => (host, p.parse().map_err(|_| bad())?),
                None if tail.is_empty() => (host, DEFAULT_ENGINE_PORT),
                None => return Err(bad()),
            }
        } else {
            match s.rsplit_once(':') {
                Some((h, p)) if !h.contains(':') => (h, p.parse().map_err(|_| bad())?),
                _ => (s, DEFAULT_ENGINE_PORT),
            }
        };
        if host.is_empty() {
            return Err(bad());
        }
        Ok(Self {
            host: host.to_string(),
            port,
        })
    }
}

impl fmt::Display for EngineAddr {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        if self.host.contains(':') {
            write!(f, "[{}]:{}", self.host, self.port)
        } else {
            write!(f, "{}:{}", self.host, self.port)
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Layout {
    Console,
    Panel,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Args {
    pub render: Option<PathBuf>,
    pub bench: Option<usize>,
    /// `--drive FILE`: run a script headless (`crate::drive`).
    pub drive: Option<PathBuf>,
    pub scale: Option<f32>,
    /// Window size in points for `--render` (Console lays out to its window).
    pub size: Option<(f32, f32)>,
    pub compact: bool,
    pub layout: Option<Layout>,
    pub device_index: Option<usize>,
    /// Strict observer mode, independent of the normal engine layout choice.
    pub panel: bool,
    pub monitor_socket: Option<PathBuf>,
    pub desktop_session: bool,
    pub view: Option<ViewMode>,
    pub engine: Option<EngineAddr>,
    pub engine_socket: Option<PathBuf>,
    pub mock: Option<PathBuf>,
    pub preview: bool,
    pub writes: bool,
    pub live_meters: bool,
    pub stats: bool,
    /// (strip id, slot) to open at start.
    pub open_plugin: Option<(String, u8)>,
    /// Settings window / panel to open at start (`ViewState::open_named`).
    pub open: Option<String>,
    /// Mixer view spec (`rack::ViewState::apply_spec`).
    pub view_spec: Option<String>,
    /// `--menu SPEC` (`ViewState::open_menu_spec`) for `--render`.
    pub menu: Option<String>,
    /// `--menu-bar`: the in-window menu bar in `--render`.
    pub menu_bar: bool,
    /// `--screen X,Y,W,H`: the display's usable area in mixer-window points. `--render` then
    /// places Console's menus, Settings and panels as separate windows on that screen and
    /// renders them composited around the mixer (`rack::layers::canvas`).
    pub screen: Option<houston::Rect>,
    /// `--window-pos ID=X,Y` (repeatable): where a movable window (`settings`,
    /// `panel:monitor-controller`, …) was left, in mixer-window points.
    pub window_pos: Vec<(String, (f32, f32))>,
    /// `--windows separate|inline`: Console's menus and panels as OS windows (default where
    /// the platform can place windows) or drawn inside the mixer window.
    pub windows: Option<WindowsMode>,
    /// `--x11`: use X11 (XWayland) on Linux, where windows can be placed.
    pub x11: bool,
    pub help: bool,
}

/// Where Console's menus, Settings and panels go.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum WindowsMode {
    /// Separate OS windows at Console's screen positions.
    Separate,
    /// Inside the mixer window (single surface).
    Inline,
}

impl Args {
    pub fn headless(&self) -> bool {
        self.render.is_some() || self.bench.is_some() || self.drive.is_some()
    }

    pub fn panel_device(&self) -> Option<usize> {
        (self.layout == Some(Layout::Panel)).then_some(self.device_index.unwrap_or(0))
    }

    fn needs_console_artwork(&self) -> bool {
        self.preview || self.compact || self.open_plugin.is_some() || self.open.is_some()
            || self.view_spec.is_some() || self.menu.is_some() || self.menu_bar
            || self.screen.is_some() || !self.window_pos.is_empty()
    }

    /// Missing artwork can only change the presentation. Keep headless
    /// scripts, explicit layout choices and authorization modes intact.
    pub fn fallback_panel(&self) -> bool {
        !self.panel && self.layout.is_none() && !self.needs_console_artwork()
            && !self.headless()
            && (self.mock.is_none() || !self.writes)
    }

    pub fn parse(args: impl IntoIterator<Item = String>) -> Result<Self, String> {
        let mut out = Args::default();
        let args: Vec<_> = args.into_iter().collect();
        let local = args.iter().any(|a| a == "--engine-socket");
        let mut seen = std::collections::HashSet::new();
        let mut it = args.into_iter();
        while let Some(a) = it.next() {
            if local {
                let key = match a.as_str() {
                    "--1:1" | "--1to1" | "--fit" => "--fit",
                    "-h" => "--help",
                    other => other,
                };
                if !seen.insert(key.to_owned()) {
                    return Err(format!("duplicate or conflicting option {a} with --engine-socket"));
                }
            }
            let mut value = |name: &str| {
                it.next().filter(|v| !local || !v.starts_with("--"))
                    .ok_or_else(|| format!("{name} needs a value"))
            };
            match a.as_str() {
                "--panel" => out.panel = true,
                "--layout" => {
                    if out.layout.is_some() {
                        return Err("specify --layout only once".into());
                    }
                    out.layout = Some(match value("--layout")?.as_str() {
                        "console" => Layout::Console,
                        "panel" => Layout::Panel,
                        _ => return Err("--layout needs console or panel".into()),
                    });
                }
                "--device-index" => {
                    out.device_index = Some(value("--device-index")?.parse()
                        .map_err(|_| "--device-index needs a non-negative integer")?);
                }
                "--desktop-session" => out.desktop_session = true,
                "--monitor-socket" => out.monitor_socket = Some(value("--monitor-socket")?.into()),
                "--render" => out.render = Some(value("--render")?.into()),
                "--drive" => out.drive = Some(PathBuf::from(value("--drive")?)),
                "--bench" => {
                    out.bench = Some(
                        value("--bench")?
                            .parse()
                            .map_err(|_| "--bench needs a frame count")?,
                    )
                }
                "--scale" => {
                    out.scale = Some(
                        value("--scale")?
                            .parse()
                            .map_err(|_| "--scale needs a number")?,
                    )
                }
                "--size" => out.size = Some(parse_size(&value("--size")?)?),
                "--compact" => out.compact = true,
                "--fit" => out.view = Some(ViewMode::Fit),
                "--1to1" | "--1:1" => out.view = Some(ViewMode::OneToOne),
                "--engine-socket" => out.engine_socket = Some(value("--engine-socket")?.into()),
                "--engine" => out.engine = Some(value("--engine")?.parse()?),
                "--mock" => out.mock = Some(value("--mock")?.into()),
                "--preview" => out.preview = true,
                "--writes" => out.writes = true,
                "--live-meters" => out.live_meters = true,
                "--stats" => out.stats = true,
                "--open-plugin" => out.open_plugin = Some(parse_slot(&value("--open-plugin")?)?),
                "--view" => {
                    let spec = value("--view")?;
                    rack::ViewState::default().apply_spec(&spec)?;
                    out.view_spec = Some(spec);
                }
                "--open" => {
                    let v = value("--open")?;
                    if !rack::ViewState::default().open_named(&v) {
                        return Err(format!("unknown --open {v:?}"));
                    }
                    out.open = Some(v);
                }
                "--menu" => out.menu = Some(value("--menu")?),
                "--menu-bar" => out.menu_bar = true,
                "--screen" => out.screen = Some(parse_rect(&value("--screen")?)?),
                "--window-pos" => {
                    let v = value("--window-pos")?;
                    let (id, xy) = v.split_once('=').ok_or_else(|| format!("bad --window-pos {v:?} (expected ID=X,Y)"))?;
                    let (x, y) = xy.split_once(',').ok_or_else(|| format!("bad --window-pos {v:?} (expected ID=X,Y)"))?;
                    let n = |s: &str| s.trim().parse::<f32>().map_err(|_| format!("bad --window-pos {v:?}"));
                    out.window_pos.push((id.to_string(), (n(x)?, n(y)?)));
                }
                "--windows" => {
                    out.windows = Some(match value("--windows")?.as_str() {
                        "separate" => WindowsMode::Separate,
                        "inline" => WindowsMode::Inline,
                        v => return Err(format!("bad --windows {v:?} (separate or inline)")),
                    })
                }
                "--x11" => out.x11 = true,
                "-h" | "--help" => out.help = true,
                other => return Err(format!("unknown argument {other:?}")),
            }
        }
        if let Some(path) = &out.engine_socket {
            if !cfg!(all(feature = "local-socket", target_os = "linux")) {
                return Err("--engine-socket requires the local-socket feature on Linux".into());
            }
            if !path.is_absolute() {
                return Err("--engine-socket needs an absolute socket path".into());
            }
            if out.panel || out.desktop_session || out.monitor_socket.is_some()
                || out.engine.is_some() || out.mock.is_some() || out.preview
            {
                return Err("--engine-socket cannot be combined with another source or --panel".into());
            }
            if out.device_index.is_some_and(|index| index != 0) {
                return Err("--engine-socket supports device 0 only".into());
            }
            if out.render.is_some() || out.bench.is_some() {
                return Err("--engine-socket cannot be combined with --render or --bench".into());
            }
        }
        if out.engine.is_some() && out.mock.is_some() {
            return Err("--engine and --mock are exclusive".into());
        }
        if (out.desktop_session || out.monitor_socket.is_some()) && !cfg!(all(feature = "panel-compat", target_os = "linux")) {
            return Err("local desktop attachment requires the panel-compat feature on Linux".into());
        }
        if out.desktop_session && !out.panel {
            return Err("--desktop-session requires --panel".into());
        }
        if out.monitor_socket.as_ref().is_some_and(|s| !cfg!(target_os = "linux") || !out.panel || !s.is_absolute()) {
            return Err("--monitor-socket needs --panel and an absolute Linux socket path".into());
        }
        if out.panel && out.layout.is_some() {
            return Err("--panel selects a dedicated observer and cannot take --layout".into());
        }
        if out.device_index.is_some() && out.panel_device().is_none() {
            return Err("--device-index requires --layout panel".into());
        }
        if out.panel_device().is_some() && out.mock.is_some() && out.writes {
            return Err("a panel snapshot is read only".into());
        }
        if out.panel_device().is_some() && out.mock.is_none() && out.engine.is_none()
            && out.engine_socket.is_none() && out.headless()
        {
            return Err("headless --layout panel requires --mock, --engine or --engine-socket".into());
        }
        if out.panel {
            if out.engine.as_ref().is_some_and(|a| a.host != "127.0.0.1" || a.port == 0) {
                return Err("--panel requires a local observer at 127.0.0.1:PORT".into());
            }
            if out.mock.is_some() || out.writes {
                return Err("--panel uses live readback only".into());
            }
        }
        if (out.panel || out.panel_device().is_some()) && out.needs_console_artwork() {
            return Err("these options require the Console artwork layout".into());
        }
        Ok(out)
    }
}

/// `WxH` in points, e.g. `1470x1105`.
fn parse_rect(s: &str) -> Result<houston::Rect, String> {
    let v: Vec<f32> = s.split(',').map(|p| p.trim().parse::<f32>()).collect::<Result<_, _>>().map_err(|_| format!("bad --screen {s:?} (expected X,Y,W,H in points)"))?;
    match v[..] {
        [x, y, w, h] if w > 0.0 && h > 0.0 => Ok(houston::Rect::new(x, y, w, h)),
        _ => Err(format!("bad --screen {s:?} (expected X,Y,W,H in points)")),
    }
}

fn parse_size(s: &str) -> Result<(f32, f32), String> {
    let bad = || format!("bad --size {s:?} (expected WxH in points, e.g. 1470x1105)");
    let (w, h) = s.split_once(['x', 'X']).ok_or_else(bad)?;
    let (w, h): (f32, f32) = (w.trim().parse().map_err(|_| bad())?, h.trim().parse().map_err(|_| bad())?);
    if !(w > 0.0 && h > 0.0) {
        return Err(bad());
    }
    Ok((w, h))
}

/// `strip:slot` with a 0-based slot or `unison`.
fn parse_slot(s: &str) -> Result<(String, u8), String> {
    let bad = || format!("bad --open-plugin {s:?} (expected strip:slot, e.g. in0:0 or in0:unison)");
    let (strip, slot) = s.rsplit_once(':').ok_or_else(bad)?;
    let slot = if slot.eq_ignore_ascii_case("unison") {
        crate::overlay::UNISON_SLOT
    } else {
        slot.parse().map_err(|_| bad())?
    };
    if strip.is_empty() {
        return Err(bad());
    }
    Ok((strip.to_string(), slot))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn parse(s: &str) -> Result<Args, String> {
        Args::parse(s.split_whitespace().map(String::from))
    }

    #[test]
    fn engine_addr() {
        assert_eq!(
            "10.0.0.5".parse::<EngineAddr>().unwrap(),
            EngineAddr {
                host: "10.0.0.5".into(),
                port: 4710
            }
        );
        assert_eq!(
            "apollo.local:4711".parse::<EngineAddr>().unwrap().port,
            4711
        );
        assert_eq!(
            "[::1]:9".parse::<EngineAddr>().unwrap(),
            EngineAddr {
                host: "::1".into(),
                port: 9
            }
        );
        assert_eq!("::1".parse::<EngineAddr>().unwrap().host, "::1");
        assert!("host:notaport".parse::<EngineAddr>().is_err());
        assert!(":4710".parse::<EngineAddr>().is_err());
        assert_eq!(
            EngineAddr {
                host: "::1".into(),
                port: 9
            }
            .to_string(),
            "[::1]:9"
        );
    }

    #[test]
    fn artwork_fallback_preserves_explicit_choices_and_scripts() {
        for args in ["", "--writes", "--engine studio:1234", "--mock example.json"] {
            assert!(parse(args).unwrap().fallback_panel(), "{args}");
        }
        for args in ["--panel", "--layout console", "--layout panel", "--compact", "--preview",
                     "--mock example.json --writes", "--drive script", "--render frame.png"] {
            assert!(!parse(args).unwrap().fallback_panel(), "{args}");
        }
    }

    #[test]
    fn normal_engine_layout_is_independent_of_observer_authority() {
        let ordinary = parse("--layout panel --device-index 2 --engine studio:4710 --writes").unwrap();
        assert_eq!(ordinary.panel_device(), Some(2));
        assert!(!ordinary.panel && !ordinary.desktop_session && ordinary.writes);
        assert_eq!(parse("--layout panel --mock file --render out").unwrap().panel_device(), Some(0));
        assert_eq!(parse("--layout console --engine studio").unwrap().panel_device(), None);
        for args in ["--panel --layout panel", "--layout panel --desktop-session",
                     "--layout panel --monitor-socket /run/session", "--layout console --device-index 1",
                     "--device-index 0", "--layout panel --device-index -1", "--layout panel --preview",
                     "--layout panel --drive file", "--layout panel --mock file --writes",
                     "--layout panel --layout console", "--layout bogus"] {
            assert!(parse(args).is_err(), "{args}");
        }
    }

    #[test]
    fn engine_socket_rejects_mixed_sources_and_ambiguous_options() {
        for suffix in [
            "--panel", "--monitor-socket /run/session", "--desktop-session",
            "--engine studio", "--connect studio", "--mock file", "--snapshot file", "--preview",
            "--engine-socket /other", "--writes --writes", "--layout panel --device-index 1",
            "--fit --1:1", "--1to1 --1:1",
            "--layout panel --device-index 1 --device-index 0", "--drive --writes",
            "--bench 5", "--render frame.png",
        ] {
            let cmd = format!("--engine-socket /run/private/socket {suffix}");
            assert!(parse(&cmd).is_err(), "{cmd}");
        }
        for cmd in [
            "--engine-socket", "--engine-socket relative", "--engine --engine-socket",
            "--preview --engine-socket /run/private/socket",
        ] {
            assert!(parse(cmd).is_err(), "{cmd}");
        }
    }

    #[test]
    fn engine_socket_preserves_layout_and_explicit_authorization() {
        use crate::source::ModelSource;

        let base = "--engine-socket /run/private/socket";
        if !cfg!(all(feature = "local-socket", target_os = "linux")) {
            assert!(parse(base).is_err());
            let unsupported = ModelSource::Local {
                path: "/run/private/socket".into(), writes: false, panel: false,
            };
            assert!(unsupported.open_or_preview().is_err());
            return;
        }
        for (layout, panel) in [("--layout panel --device-index 0", true), ("--layout console", false)] {
            for (flags, writes) in [("", false), ("--writes", true), ("--drive test", false), ("--drive test --writes", true)] {
                let args = parse(&format!("{layout} {flags} {base}")).unwrap();
                let source = ModelSource::from_args(&args, args.panel_device());
                assert_eq!(source, ModelSource::Local {
                    path: "/run/private/socket".into(), writes, panel,
                });
                assert_eq!(source.uses_panel(), panel);
                assert!(!source.persists_settings());
            }
        }
        let args = parse(base).unwrap();
        assert!(args.fallback_panel());
        assert!(matches!(ModelSource::from_args(&args, Some(0)), ModelSource::Local {
            writes: false, panel: true, ..
        }));
    }

    #[test]
    fn panel() {
        assert!(parse("--panel --engine 127.0.0.1:14710 --drive test").unwrap().panel);
        assert!(parse("--monitor-socket /run/session").is_err());
        assert!(parse("--desktop-session").is_err());
        assert!(parse("--panel --desktop-session --monitor-socket relative").is_err());
        assert_eq!(parse("--panel --desktop-session --monitor-socket /run/session").is_ok(), cfg!(all(feature = "panel-compat", target_os = "linux")));
        assert!(parse("--panel --monitor-socket relative").is_err());
        assert_eq!(parse("--panel --monitor-socket /run/session").is_ok(), cfg!(all(feature = "panel-compat", target_os = "linux")));
        for conflict in ["--writes", "--preview", "--mock file", "--engine studio:4710",
                         "--engine 127.0.0.1:0", "--compact", "--open settings"] {
            assert!(parse(&format!("--panel {conflict}")).is_err());
        }
    }

    #[test]
    fn flags() {
        assert_eq!(parse("--size 1470x1105").unwrap().size, Some((1470.0, 1105.0)));
        assert!(parse("--size 1470").is_err());
        let a = parse("--compact --1to1 --engine studio:4710 --writes").unwrap();
        assert!(a.compact && a.writes);
        assert_eq!(a.view, Some(ViewMode::OneToOne));
        assert_eq!(a.engine.unwrap().host, "studio");
        assert_eq!(parse("--bench 50 --scale 1.5").unwrap().bench, Some(50));
        assert!(parse("--bench").is_err());
        assert!(parse("--nope").is_err());
        assert!(parse("--engine a --mock b.json").is_err());
        assert_eq!(
            parse("--open-plugin in2:3").unwrap().open_plugin,
            Some(("in2".into(), 3))
        );
        assert_eq!(
            parse("--open-plugin in0:UNISON").unwrap().open_plugin,
            Some(("in0".into(), 255))
        );
        assert!(parse("--open-plugin in0").is_err());
        assert_eq!(parse("--view ctrl=1,overview=1").unwrap().view_spec.as_deref(), Some("ctrl=1,overview=1"));
        let a = parse("--screen -853,-300,3200,1770 --window-pos settings=-393,-155 --windows inline --x11").unwrap();
        assert_eq!(a.screen, Some(houston::Rect::new(-853.0, -300.0, 3200.0, 1770.0)));
        assert_eq!(a.window_pos, vec![("settings".to_string(), (-393.0, -155.0))]);
        assert_eq!(a.windows, Some(WindowsMode::Inline));
        assert!(a.x11);
        assert!(parse("--screen 1,2,3").is_err());
        assert!(parse("--window-pos settings").is_err());
        assert!(parse("--view nope=1").is_err());
    }
}
