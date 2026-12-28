# console-rs: a native UAD Console for open-apollo

A Rust rebuild of UA's UAD Console mixer that runs on Linux (where the Windows Console
cannot render under Wine), macOS and, later, iPad. It talks to a UA Mixer Engine on TCP
4710: either the open-apollo daemon (`mixer-engine/ua_mixer_daemon.py`) or the real engine.

## UA assets

The [front panel](README.md#front-panel) works without UA artwork.
The full mixer loads UA's art, layouts and Appearance.json at runtime.
These files are **never** in this repository. Console searches these locations.

1. `$CONSOLE_RESOURCES`
2. the Wine install, `$WINEPREFIX` (default `~/wine-ua`) + `drive_c/Program Files (x86)/Universal Audio/UAD Console/Resources`
3. `/Applications/Universal Audio/UAD Console.app/Contents/Resources` (macOS)
4. `~/.local/share/open-apollo/console-resources` (a copied Resources folder)

Plug-in icons come from `Resources/Plug-In Icons` (Windows) or
`/Library/Application Support/Universal Audio/Plug-In Icons` (macOS).

## Crates

| crate | role | depends on |
|---|---|---|
| `ua-engine` | Engine protocol and model: NUL-framed JSON over TCP (tokio), path tree, per-strip topology, tapers, lock-free meters, gated coalescing writer, snapshots. A port of ConsoleLab's UAEngineKit. | — |
| `houston` | Skin and layout runtime (UA's "houston" JUCE layer): resource discovery, Appearance.json (lenient JSON, parent inheritance, colours), layouts (box_model / flex_box), PNG decoding and the image cache, plug-in icons. A port of ConsoleLab's HoustonKit. | — |
| `rack` | Render-agnostic Console UI: geometry recovered from Rack.dll (strip, cells, fader & meters, monitor column, window), Rack components, `MixerModel` trait, and **a `DrawList` per frame** plus hit regions and input handling. Pure CPU, unit-testable. | `houston` |
| `gfx` | wgpu renderer for a `DrawList`: lazily uploaded textures (one per image, filmstrip frames as sub-rects), instanced textured quads, 9-slice, fills, glyphon text; render to a window surface or offscreen to PNG. | `rack`, `houston` |
| `engine-model` | `EngineMixer` implements `rack::MixerModel` over the engine store. It translates control actions, reads physical state and decides which controls a client can offer. | `ua-engine`, `rack` |
| `uaconsole` | The winit window, model selection, input routing and rendering. Use `uaconsole --render out.png [--snapshot f.json]` for headless mixer renders. | all |
| `uaconsole-ffi` | C ABI (`apple/include/uaconsole.h`) over houston + rack + gfx for native Apple hosts: a context renders into a host-owned `CAMetalLayer` (or offscreen), takes pointer events in view points and owns zoom/pan. Built as a staticlib into `UAConsoleFFI.xcframework`; see `apple/README.md`. | `houston`, `rack`, `gfx` |

UI surfaces (`rack::surfaces`): the side navigator, plug-in browser, session navigator,
status bar, monitor pages, cells (inserts, sends), popovers and the settings sheet. Their
UI-only state is a `rack::ViewState` that the app owns and passes to
`build_window_with`; `ViewState::route` / `dispatch` consume UI controls (section toggles,
browser filters, popovers, modifiers) and hand the rest to the `MixerModel` (`apply`, or
`set_text` for names, plug-in loads and tempo). New `MixerModel` methods all have defaults.
`cargo run -p rack --example surfaces -- shots` renders the surfaces in several states.

Console models: a strip's `StripInfo::console_model` (API Summing, Neve 8028, and the API
Vision / API 2500 / Century extensions, which use the API Summing skins) swaps its skins as
Console's `Rack_ExtensionCustomization_*` do: fader `Main-Input-Fader-*` (inputs and buses),
bus bottom `Aux-Channel-Bottom-*`, send plate `Lower-State-Plate-*`, send knob `Gain-*`, bus pan
`Pan-*` (input pans stay `Pan-Black`). The model comes from the strip's console slot, which
only the helper's (4720) supercore tracks and buses have (`effects/console/plugin_id`);
`engine-model` matches them to strips by name. Apollo (4710) strips have no console slot, so
the default skins apply. Evidence and addresses are on `rack::model::ConsoleModel`. Not done:
the model fader scales (`Rack_FaderMarksPainter_{APISumming,Neve8028}`), summing tapers and
the bus extension views (`Rack_ExtensionView_*`).

## Mixer state and front panel

Both engine-backed views and snapshots use [`EngineMixer`](crates/uaconsole/src/source.rs).
The built-in preview uses `PreviewMixer`. Each engine connection in Console
has one `ua-engine::Store` on the UI thread. The network task seeds the shared
`MeterStore` before queuing the live tree and writes meter pushes directly to
it. Draining the queue installs the tree without overwriting newer readings.
Offline snapshots seed their meters in `Store::load`. A full replacement
resets every known meter to the new tree's readings. Missing lanes and
fields fall back to silence and the displayed peak holds restart.
Existing `MeterHandle` readers stay connected.

`Topology` discovers strips, output paths and meter lanes. On a panel observer,
[`EngineMixer`](crates/engine-model/src/panel.rs) checks live readback and
resolves physical focus, source, preamp state and meter samples for both views.
The model distinguishes an unreported setting from a live value. A view
may use a display default, such as silence for an unreported meter.
Device map entries alone never authorize hardware writes.

Input and engine changes trigger redraws. The full mixer uses `rack` to
build its draw list and follows the display at 60–120 Hz for live meters.
The [front panel](crates/uaconsole/src/panel.rs) uses the same input and
rendering primitives. It checks meters every 50 ms and can reuse the
control layer when only the bars change. Keep geometry and gesture feedback
in the presentation and shared state interpretation in `engine-model`.

Regular mixer edits use the gated engine writer. Panel observers are read-only
on the engine connection. The CLI and Console can request authorized changes
from the same local owner over a [separate control socket](../mixer-engine/PANEL-MONITOR.md#local-panel-controls).
The owner checks current permission and confirms device readback.
The Twin MkII client rules live in the
[model backend](crates/engine-model/src/panel_monitor/twin_mkii.rs).

## Reference material (outside the repo)

- Geometry and skin bindings: `~/wine-ua-work/console-port/rack/mixer-geometry.md`, `layout-system.md`
- Protocol: `~/wine-ua-work/console-port/protocol/*`
- Swift reference implementation (ConsoleLab): `~/github/ConsoleLab/Packages/ConsoleLabKit/Sources/*`
- Reference screenshots and diff tools: `~/wine-ua-work/console-port/refshots/`, `~/github/ConsoleLab/tools/diff.py`

## Safety

The engine connection is read-only by default: `set`/`post` are refused unless writes
are explicitly enabled. Tests that write use a software-only daemon on a spare port, never
a daemon or engine driving real hardware.
