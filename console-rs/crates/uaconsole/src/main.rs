//! uaconsole — a native UAD Console for open-apollo. See `cli::USAGE`.

mod app;
mod bench;
mod cli;
mod drive;
mod frame;
mod input;
mod overlay;
mod panel;
mod plugin;
mod popups;
mod settings;
mod source;
mod view;

use std::process::ExitCode;
use std::time::Instant;

use houston::Resources;
use rack::Assets;

use cli::Args;
use settings::Settings;
use source::ModelSource;
use view::View;

fn main() -> ExitCode {
    let args = match Args::parse(std::env::args().skip(1)) {
        Ok(a) => a,
        Err(e) => {
            eprintln!("uaconsole: {e}\n\n{}", cli::USAGE);
            return ExitCode::from(2);
        }
    };
    if args.help {
        println!("{}", cli::USAGE);
        return ExitCode::SUCCESS;
    }
    let mut panel_device = args.panel_device();
    let assets = if args.panel || panel_device.is_some() {
        panel::assets()
    } else {
        let resources = Resources::locate();
        if resources.is_none() && args.fallback_panel() {
            eprintln!("uaconsole: Console artwork unavailable. Opening the built-in panel. Use --layout console for artwork setup details.");
            panel_device = Some(0);
            panel::assets()
        } else {
            let Some(assets) = load_assets(resources) else { return ExitCode::from(2) };
            assets
        }
    };
    let panel_layout = args.panel || panel_device.is_some();
    let source = ModelSource::from_args(&args, panel_device);
    let settings = if source.persists_settings() { Settings::load() } else { Settings::default() };
    if args.writes && !matches!(source, ModelSource::Engine { .. } | ModelSource::Local { .. }) {
        eprintln!("uaconsole: --writes has no effect without an engine");
    }

    if args.headless() {
        let mut opened = match source.open_or_preview() {
            Ok(model) => model,
            Err(error) => {
                eprintln!("uaconsole: {error}");
                return ExitCode::from(1);
            }
        };
        if !args.desktop_session
            && matches!(source, ModelSource::Engine { .. } | ModelSource::Local { .. } | ModelSource::Panel(..))
        {
            // Headless frames from a live engine: wait (≤10 s) for the tree and first pushes.
            let local_console = matches!(source, ModelSource::Local { panel: false, .. });
            let ready = |model: &dyn rack::MixerModel| {
                if panel_layout {
                    panel::observer(model).is_some_and(|p| p.surface_live())
                } else if local_console {
                    model.as_any().and_then(|m| m.downcast_ref::<engine_model::EngineMixer>())
                        .is_some_and(|m| m.store().status() == &ua_engine::Status::Live)
                } else {
                    !model.inputs().is_empty()
                }
            };
            let deadline = Instant::now() + std::time::Duration::from_secs(10);
            while Instant::now() < deadline {
                opened.model.pump();
                if ready(&*opened.model) {
                    std::thread::sleep(std::time::Duration::from_millis(500));
                    opened.model.pump();
                    if !(panel_layout || local_console) || ready(&*opened.model) {
                        break;
                    }
                }
                std::thread::sleep(std::time::Duration::from_millis(50));
            }
            if (panel_layout || local_console) && !ready(&*opened.model) {
                let target = if panel_layout { "front panel" } else { "local engine" };
                eprintln!("uaconsole: timed out waiting for a live {target}");
                return ExitCode::from(3);
            }
            eprintln!("engine: {} inputs, {} auxes", opened.model.inputs().len(), opened.model.auxes().len());
        }
        let scale = args.scale.unwrap_or(2.0);
        let result = match (&args.render, args.bench) {
            _ if args.drive.is_some() => drive::run(assets, opened.model, scale, args.drive.as_ref().expect("checked")),
            (Some(out), _) => bench::render_png(
                &assets,
                &*opened.model,
                args.compact,
                args.size,
                scale,
                args.open_plugin.as_ref(),
                args.open.as_deref(),
                args.view_spec.as_deref(),
                args.menu.as_deref(),
                args.menu_bar,
                args.screen,
                &args.window_pos,
                out,
            ),
            (None, Some(n)) => {
                bench::bench(&assets, &mut *opened.model, args.compact, scale, n.max(1))
            }
            (None, None) => unreachable!("headless without --render/--bench/--drive"),
        };
        return match result {
            Ok(()) => ExitCode::SUCCESS,
            Err(e) => {
                eprintln!("uaconsole: {e}");
                ExitCode::from(3)
            }
        };
    }

    let mode = args.view.unwrap_or(settings.view);
    let opts = app::Options {
        source,
        view: View::new(mode, settings.zoom),
        compact: args.compact || settings.compact,
        live_meters: args.live_meters,
        stats: args.stats,
        open_plugin: args.open_plugin,
        open: args.open,
        view_spec: args.view_spec,
        menu: args.menu,
        windows: args.windows.unwrap_or(cli::WindowsMode::Separate),
        x11: args.x11,
        settings,
    };
    match app::run(assets, opts) {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("uaconsole: {e}");
            ExitCode::from(1)
        }
    }
}

fn load_assets(resources: Option<Resources>) -> Option<Assets> {
    let Some(resources) = resources else {
        eprintln!("uaconsole: UAD Console resources not found. Looked in:");
        for c in Resources::candidates() {
            eprintln!("  {}", c.display());
        }
        eprintln!("For the artwork-free interface, try uaconsole --layout panel");
        return None;
    };
    let t = Instant::now();
    let assets = Assets::load(resources)
        .map_err(|e| eprintln!("uaconsole: appearance: {e}"))
        .ok()?;
    eprintln!(
        "resources: {} (Console {}), {} skins in {:.1} ms",
        assets.resources.root.display(),
        assets.resources.console_version.as_deref().unwrap_or("?"),
        assets.appearance.skins.len(),
        t.elapsed().as_secs_f64() * 1e3
    );
    Some(assets)
}
