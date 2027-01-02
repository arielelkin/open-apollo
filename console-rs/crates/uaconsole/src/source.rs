//! Where the mixer model comes from. Everything above this (window, input, overlays) only sees
//! `Box<dyn MixerModel>`.

use std::path::PathBuf;

use rack::{MixerModel, PreviewMixer};

use crate::cli::{Args, EngineAddr};

#[derive(Clone, Debug, PartialEq)]
pub enum ModelSource {
    /// `rack::PreviewMixer`: offline data reproducing Console's default session.
    Preview,
    /// A recorded engine snapshot (`ua-engine` snapshot JSON).
    Mock(PathBuf, Option<usize>),
    /// A live UA Mixer Engine (open-apollo daemon or UA's). Read-only unless `writes`.
    Engine { addr: EngineAddr, writes: bool, panel_device: Option<usize> },
    /// Private engine connection. Only explicitly offered controls may be authorized.
    Local { path: PathBuf, writes: bool, panel: bool },
    /// Require the loopback daemon's panel readback, without a helper.
    Panel(EngineAddr, Option<PathBuf>, bool),
}

pub struct OpenedModel {
    pub model: Box<dyn MixerModel>,
    /// The model's meters move on their own: redraw at the meter rate.
    pub live_meters: bool,
    /// Device or session description for the title bar.
    pub label: String,
}

impl ModelSource {
    pub fn from_args(args: &Args, panel_device: Option<usize>) -> Self {
        if let Some(path) = &args.engine_socket {
            return Self::Local {
                path: path.clone(),
                writes: args.writes,
                panel: panel_device.is_some(),
            };
        }
        // Only ordinary windows default to a loopback connection.
        let engine = args.engine.clone().or_else(|| (!args.headless()).then(EngineAddr::local));
        match (&args.mock, engine) {
            (_, addr) if args.panel => Self::Panel(
                addr.unwrap_or_else(EngineAddr::local), args.monitor_socket.clone(), args.desktop_session,
            ),
            _ if args.preview => Self::Preview,
            (Some(path), _) => Self::Mock(path.clone(), panel_device),
            (None, Some(addr)) => Self::Engine { addr, writes: args.writes, panel_device },
            (None, None) => Self::Preview,
        }
    }

    pub fn persists_settings(&self) -> bool {
        !self.uses_panel() && !matches!(self, Self::Local { .. })
    }

    /// Both presentations use the normal engine or snapshot. Only the
    /// dedicated local observer can attach to the desktop session owner.
    pub fn uses_panel(&self) -> bool {
        matches!(self, Self::Panel(..) | Self::Local { panel: true, .. }
            | Self::Engine { panel_device: Some(_), .. } | Self::Mock(_, Some(_)))
    }

    pub fn open_or_preview(&self) -> Result<OpenedModel, String> {
        match self.open() {
            Err(e) if !self.uses_panel() && !matches!(self, Self::Local { .. }) => {
                eprintln!("uaconsole: {e}; showing preview data");
                Ok(preview("preview"))
            }
            result => result,
        }
    }

    pub fn open(&self) -> Result<OpenedModel, String> {
        Ok(match self {
            #[cfg(all(feature = "local-socket", target_os = "linux"))]
            ModelSource::Local { path, writes, panel } => {
                let mut mixer = engine_model::EngineMixer::connect_local(path.clone(), *writes);
                if *panel {
                    mixer.select_panel_device(0);
                }
                OpenedModel {
                    model: Box::new(mixer),
                    live_meters: true,
                    label: "Local engine".into(),
                }
            }
            #[cfg(not(all(feature = "local-socket", target_os = "linux")))]
            ModelSource::Local { .. } => return Err("this build has no local engine socket".into()),
            ModelSource::Panel(addr, socket, desktop) => {
                #[cfg(not(all(feature = "panel-compat", target_os = "linux")))]
                if socket.is_some() || *desktop {
                    return Err("this build has no local desktop attachment".into());
                }
                let mixer = engine_model::EngineMixer::connect_panel(
                    ua_engine::Endpoint::new(addr.host.clone(), addr.port),
                );
                #[cfg(all(feature = "panel-compat", target_os = "linux"))]
                let mixer = mixer.with_monitor_socket(socket.clone()).with_desktop(*desktop);
                OpenedModel {
                    model: Box::new(mixer),
                    live_meters: true,
                    label: if *desktop { "Apollo Console".into() } else { format!("Front panel · {addr}") },
                }
            }
            ModelSource::Preview => preview("preview"),
            ModelSource::Mock(path, panel_device) => OpenedModel {
                model: Box::new({
                    let mut m = engine_model::EngineMixer::from_snapshot(path).map_err(|e| e.to_string())?;
                    if let Some(device) = panel_device {
                        m.select_panel_device(*device);
                        if !m.uses_panel() {
                            return Err("this snapshot is restricted to the local observer".into());
                        }
                    }
                    m
                }),
                live_meters: false,
                label: file_name(path),
            },
            ModelSource::Engine { addr, writes, panel_device } => OpenedModel {
                // Read-only unless `writes` (both the writer gate and the connection refuse set/post).
                model: Box::new({
                    let mut m = engine_model::EngineMixer::connect(ua_engine::Endpoint::new(addr.host.clone(), addr.port), *writes);
                    if let Some(device) = panel_device { m.select_panel_device(*device); }
                    // Console's own preferences (OPTIONS, MIDI), next to uaconsole.toml.
                    m.set_prefs_path(crate::settings::Settings::path().map(|p| p.with_file_name("console-prefs.json")));
                    m
                }),
                live_meters: true,
                label: addr.to_string(),
            },
        })
    }
}

pub fn preview(label: &str) -> OpenedModel {
    OpenedModel {
        model: Box::new(PreviewMixer::default()),
        live_meters: false,
        label: label.to_string(),
    }
}

fn file_name(p: &std::path::Path) -> String {
    p.file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_else(|| p.display().to_string())
}
