# uaconsole: a native mixer console for open-apollo

`uaconsole` is a Rust rebuild of UA's UAD Console mixer. It runs natively on Linux, so
open-apollo users no longer need to run the Windows Console under Wine. It talks to the
open-apollo mixer daemon (`mixer-engine/ua_mixer_daemon.py`) on TCP 4710, the same
protocol UA's own Mixer Engine speaks.

> **Experimental.** The mixer window and engine connection are under active development.
> Expect missing features and rough edges.

Choose the built-in Open Apollo panel or the artwork layout. Both connect to
the same mixer. The built-in panel needs no UA artwork. The artwork layout
reads assets from your own UAD Console installation at run time.
See [Where the art comes from](#where-the-art-comes-from).

## Install

### From source (any distribution)

You need Rust 1.89 or newer from [rustup](https://rustup.rs); distribution Rust packages are
often too old. Then, as your normal user (not root):

```bash
bash scripts/install-uaconsole.sh
```

The script:

1. builds `uaconsole` with `cargo build --release`
2. installs it to `~/.local/bin/uaconsole`
3. adds an **Open Apollo Console** menu entry (`~/.local/share/applications/uaconsole.desktop`)
   with a generic mixer icon
4. checks for fonts and a Vulkan driver, and for Console art in automatic mode

| Option | Effect |
|---|---|
| `--prefix DIR` | install into `DIR/bin` and `DIR/share` instead of `~/.local` |
| `--layout panel` | make the menu entry open the built-in Open Apollo panel |
| `--layout auto` | restore automatic selection for the menu entry |
| `--no-build` | install the binary already built in `console-rs/target/release` |
| `--resources DIR` | copy a Console `Resources` folder to `~/.local/share/open-apollo/console-resources` |
| `--check` | check requirements for the selected layout without installing anything |
| `--smoke-test` | after installing, render one frame offscreen. The built-in panel uses a simulated device |
| `--uninstall` | remove the binary, launcher, menu entry and icon (a copied `Resources` folder is kept) |

### With the setup wizard

`bash scripts/setup.sh` builds and starts `open-apollo-setup` (crate `oa-setup`), which
builds and installs uaconsole for you at the end of a full install, after importing the
Console art and the plug-in panels from your UAD install (see the
[install guide](../docs/install.md)). Setup always reinstalls cleanly: one privileged run (`scripts/setup-root.sh`,
one password prompt) removes every trace of an earlier open-apollo install, uaconsole and the
imported art included (`uninstall.sh --yes --purge`), then imports the art, extracts the firmware
and installs a freshly built driver; uaconsole is then built as you and the mixer daemon
restarted so it sees the imported art. To remove everything by hand:
`sudo bash scripts/uninstall.sh --purge` (`install-uaconsole.sh --uninstall` removes only
uaconsole).

```bash
bash scripts/setup.sh          # from the repository root; --demo: simulated install, nothing changes
```

## Run

1. Start the mixer daemon. The open-apollo installer does this; by hand:

   ```bash
   python3 mixer-engine/ua_mixer_daemon.py
   ```

2. Open **Open Apollo Console** from the menu to control the mixer.
   Run `uaconsole` to start with engine writes disabled. The menu entry
   passes `--writes` and remembers the panel choice made during installation.

uaconsole connects to the local daemon on `127.0.0.1:4710` by default. To use an engine on
another machine, pass `--engine`:

```bash
uaconsole --engine 192.0.2.20        # port 4710
uaconsole --engine studio-pc.local:4710
```

### Choose the mixer layout

Run either command against an existing mixer. You can have both windows
open on the same daemon. Opening another view needs no additional driver,
DSP host or audio session.

```bash
uaconsole --layout panel --writes
uaconsole --layout console
```

With no explicit choice, an ordinary window uses the artwork layout when
its resources are available and the built-in panel otherwise. To make
the panel the everyday view, run `bash scripts/install-uaconsole.sh --layout panel`
from the repository root. The installer and the setup app keep that menu
choice when updating the same ordinary installation, even if you import
artwork later. To switch the menu back, run
`bash scripts/install-uaconsole.sh --layout auto`. Running a binary with
`--layout console` or `--layout panel` opens that view for this launch only.

The choice follows the generated menu entry with an absolute executable
path. A separate uninstall removes it. Reapply the choice if you moved
the program, replaced the launcher or use a PATH lookup in the menu.
Existing managed desktop bundles keep their own launcher and update path.

The panel follows the selected device's physical preamps and outputs.
It starts on engine device 0. Use `--device-index N` to choose another
device. A missing unit stays disconnected. Click an input to select it,
drag or scroll a knob, or use Tab and the arrow keys. Selection inside
the window does not send a physical focus command. A change to a knob's
target during a gesture can end that gesture.

On an ordinary mixer, the panel uses the same engine controls for monitor
level, mute, dim, mono, strip mute and supported preamp edits as the
artwork layout. Availability depends on the active device and its reported
state. A headphone cue selection and a headphone volume are different
settings. The panel only shows a level when the device reports one.

The optional Linux [Twin MkII panel observer](../docs/twin-panel-observer.md)
uses the same two views. A local connection is necessary only for its
explicitly enabled physical controls. Existing network engines keep
their existing transports and permissions. A window on either layout
can follow changes made in the other one, the CLI or on the device.
With the optional preamp profile both views use the same gain steps
for MIC and LINE and can adjust low cut and polarity. Physical focus can
move independently of the preamp you selected with the mouse or keyboard.
The [preamp workflow](../docs/twin-panel-observer.md#optional-physical-preamp-controls)
also describes current testing limits.

Open **Audio FX** to inspect a strip. On a native mixer, choose a slot
and type part of a name to filter the catalogue. Browsing sends no writes.
With `--writes` an empty slot can offer **Add**. An occupied slot can
offer **Remove** and, on hosts that support it, a separate **Replace**
action for each eligible title. If the slot changed in another client,
check the new state and choose again. A catalogue match alone cannot
guarantee DSP capacity or sound.

Check the recording mode **before adding an effect**. Saved settings and
device defaults can differ. **MON** records before the ordinary inserts.
The red **REC** setting prints enabled inserts. Unison is upstream of
both positions. This switch doesn't turn input monitoring on or off.
On a supported live chain, use the strip's **MON / REC** selector or
the **INS** switch in the artwork layout. The linked pair follows its
leader. Wait for the mixer to confirm the new mode before recording.
Change hosted strips individually. Existing engines without this
extension keep their original recording controls.

**Parameters** opens the built-in
editor for a powered native insert when the mixer identifies its current
load. With writes enabled, drag a writable parameter up or down. Both
layouts display values returned by the same mixer, including its rounding.
Replacing an insert ends the old edit even if the name stays the same.
An insert name alone cannot establish DSP processing. Use the artwork
layout for presets and for assignment on engines without guarded changes.

The CLI can read and edit that same load. For example, with a writable
first parameter on the first input of device 0, inspect the active load.

```sh
path=/devices/0/inputs/0/effects/0/parameters/0/NormalizedValue/value
python3 tools/oa-daemon-client.py --port 4710 get --plugin "$path"
```

Replace the placeholder below with the returned `PluginLoadId` before
setting a normalized value.

```sh
id='<PluginLoadId from get>'
python3 tools/oa-daemon-client.py --port 4710 set --if-plugin "$id" "$path" 0.5
```

Run these commands from the repository root. Read the resulting value
before making a further change. After a load change or lost confirmation,
inspect the slot again before deciding whether to edit it.

On the same native host the CLI can inspect a slot before adding or
removing an effect.

```sh
slot=/devices/0/inputs/0/effects/0
python3 tools/oa-daemon-client.py --port 4710 get --chain "$slot"
```

Check `RecordPreEffects` (true for MON, false for REC) and `EffectName`.
Use the returned `NativeChainId` for one decision. Supply the exact title
for an empty slot or the empty string to remove the current effect.

```sh
id='<NativeChainId from get>'
python3 tools/oa-daemon-client.py --port 4710 set --if-chain "$id" "$slot" '<exact title>'
```

To replace a loaded effect, pass the chain and the specific load from
the same read. For a live chain reporting `NativeRecordTapSupported`,
use the leader input's `RecordPreEffects` to move the recording point.
These examples are separate operations. Refresh the slot before each
one, including after a timeout or cleanup error. The previous request
may already have taken effect.

```sh
python3 tools/oa-daemon-client.py --port 4710 set --if-chain '<current NativeChainId>' \
    --replace-load '<current PluginLoadId>' "$slot" '<different exact title>'

# Select MON on input 1. Use false only to deliberately print the inserts.
python3 tools/oa-daemon-client.py --port 4710 set --if-chain '<fresh NativeChainId>' \
    /devices/0/inputs/0/RecordPreEffects/value true
```

The [paired checks](tools/drive/scripts/shared-chain.txt) run both layouts
on the same simulated x4. The panel runs without imported assets. The other
window uses a synthetic resource set. CI checks monitor state, CLI edits,
changes from each window on the same plug-in and its removal. These tests
exercise interaction and state updates. They do not measure audio.

Run them alongside the original mixer's [shortcut checks](tools/drive/scripts/interaction.txt)
after building `uaconsole` in this directory.

```sh
CONSOLE_RESOURCES="$PWD/tools/drive/fixtures/panel" \
  tools/drive/suite.sh "$PWD/target/debug/uaconsole" \
  tools/drive/scripts/shared-*.txt tools/drive/scripts/interaction.txt
```

The [Twin MkII DUO observer](../docs/twin-panel-observer.md) is read-only
over TCP in both layouts, even with `--writes`. The optional Linux
`local-socket` feature lets both layouts observe the same private mixer
connection as the CLI. Both [MON mute](../docs/twin-panel-observer.md#optional-local-mon-mute)
and the [full output profile](../docs/twin-panel-observer.md#optional-full-output-control)
require a matching controller and explicit `--writes` in each GUI. These
shared paths have been tested against a simulated device.

The separate Linux `panel-compat` build retains the existing managed Twin
launch protocol and its local input FX editor. Ordinary installations
need neither optional feature nor a Twin service. Other models have been checked
with synthetic and recorded device maps. The maps do not verify physical I/O.

## Where the art comes from

UA's images, layouts, `Appearance.json` and Console fonts are **not** in this repository or in
any package built from it, and uaconsole never downloads them. The setup wizard imports them
from your UAD install ([Getting a UAD install](../docs/uad-install.md)); uaconsole reads them at
run time, in this order:

1. `$CONSOLE_RESOURCES`
2. an imported or copied folder: `~/.local/share/open-apollo/console-resources`
   (`oa-assets import` puts it there; see below)
3. macOS: `/Applications/Universal Audio/UAD Console.app/Contents/Resources`
4. a Wine install: `$WINEPREFIX` (default `~/.wine`) +
   `drive_c/Program Files (x86)/Universal Audio/UAD Console/Resources`

Plug-in icons come from `Resources/Plug-In Icons` (Windows) or
`/Library/Application Support/Universal Audio/Plug-In Icons` (macOS). They are optional.
On Linux, `oa-assets import` also copies them into `console-resources/Plug-In Icons`, from your
install's `Plug-In Icons` folder or, if UAD never saw an Apollo, from the `apollo-32bit.msi` in
Windows' installer cache (`oa-assets icons` repeats just that step).

If you have none of these, get the `Resources` folder from your own UAD Console install:

- **Windows partition (dual boot):** mount it read-only and let `oa-assets` find UAD Console:
  `oa-assets scan`, then `oa-assets import`. `oa-assets mount /dev/…` mounts a partition
  read-only for you.
- **Windows VM:** install UAD in the VM, shut Windows down, then
  `oa-assets attach <raw disk image>` (Omarchy: `~/.windows/data.img`), `oa-assets import`, and
  `oa-assets detach <image>`.
- **Wine:** if UA's Windows UAD Console is installed in a Wine prefix, `oa-assets import` finds
  `~/.wine` and `~/wine…` prefixes (`--from` for others). uaconsole also reads it in place from
  `$WINEPREFIX`, or `~/.wine` when that isn't set.
- **Copy:** copy the `Resources` folder from a Windows computer
  (`C:\Program Files (x86)\Universal Audio\UAD Console\Resources`) or a Mac
  (`/Applications/Universal Audio/UAD Console.app/Contents/Resources`), then run
  `bash scripts/install-uaconsole.sh --resources /path/to/Resources`.

The copy is for your own use on your own machine. Don't share it or commit it.
`bash scripts/install-uaconsole.sh --check --layout auto` checks for artwork
even if your menu opens the built-in panel. It leaves the menu choice in place.

**Firmware.** The driver's input strips and the USB init need UA's Console strip DSP modules,
and USB Apollos need UA's FX3 boot images. open-apollo ships neither: `sudo oa-assets firmware
--from <Windows root>` reads them from your UAD install (any root `scan` accepts; without
`--from` it takes the first one found) and writes `dsp/<id>.bill` (0a5 0c2 0da 0db 0eb 12b
0c9, the on-disk records unmodified), `ApolloSolo.bin`, `ApolloTwin.bin`, `ApolloTwinX.bin`
and `manifest.json` to `/lib/firmware/universal-audio` (`--out DIR` puts them elsewhere).
Only versions whose SHA-256 is in `crates/oa-assets/data/firmware-pins.json` (hashes only, no UA
bytes) are written unless you pass `--accept-unknown`. Missing USB images are only a warning,
since PCIe Apollos don't need them. Exit codes: 0 done, 1 a required module missing, 2 an
unknown module version. Maintainers check a new UAD release with `oa-assets firmware --from
<root> --verify-golden`, which re-extracts into a temp dir and compares every file with the
pins. Like the Console art, these files are for your own machine only.

## Requirements

- **GPU:** rendering uses [wgpu](https://wgpu.rs). It prefers Vulkan and falls back to OpenGL ES
  3.0 through EGL. Mesa (AMD, Intel) and NVIDIA's driver both work. Software rendering
  (llvmpipe, lavapipe) works but is slow.
- **Display:** Wayland or X11.
- **Fonts:** Console's Helvetica and Arial labels are drawn with the metric-compatible
  **Nimbus Sans** (URW base35) and **Liberation Sans**:

  | Distribution | Packages |
  |---|---|
  | Debian, Ubuntu | `fonts-urw-base35 fonts-liberation` |
  | Fedora | `urw-base35-nimbus-sans-fonts liberation-sans-fonts` |
  | Arch | `gsfonts ttf-liberation` |
  | openSUSE | `urw-base35-fonts liberation-fonts` |

  Console's bundled fonts (such as Oxygen) are loaded from its `Resources/fonts`.
- **Console art:** see [above](#where-the-art-comes-from).
- **Mixer engine:** the open-apollo daemon on TCP 4710, or UA's Mixer Engine on another machine.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `UAD Console resources not found` | Run `bash scripts/install-uaconsole.sh --check --layout auto`, then see [Where the art comes from](#where-the-art-comes-from). Point uaconsole at any folder with `CONSOLE_RESOURCES=/path/to/Resources`. |
| `no GPU adapter`, or a black window | Check that `vulkaninfo --summary` lists your GPU, and install your distribution's Vulkan driver (`mesa-vulkan-drivers`, `vulkan-radeon`, `vulkan-intel`). Try another backend with `WGPU_BACKEND=gl` or `WGPU_BACKEND=vulkan`. `--render` reads this variable; the window may not yet. |
| Labels look too wide or narrow, or use the wrong typeface | Install Nimbus Sans and Liberation Sans (table above). Check with `fc-list "Nimbus Sans"`. |
| Nothing moves, or no connection | Check that the daemon is listening: `ss -tln \| grep 4710`. Start it (`systemctl --user start ua-mixer-daemon`, or by hand as under [Run](#run)). |
| Wayland issues | Force X11 for one run: `env -u WAYLAND_DISPLAY uaconsole`. |

## Development

The workspace layout and frame pipeline are described in [ARCHITECTURE.md](ARCHITECTURE.md).

```bash
cd console-rs
cargo build --release
cargo run --release -p uaconsole -- --render /tmp/console.png
cargo test --workspace
```

### Command-line flags

`uaconsole --help` is the authoritative list. The main ones:

| Flag | Purpose |
|---|---|
| `--engine HOST[:PORT]` | Engine to connect to. The default is `127.0.0.1:4710`, the local open-apollo daemon; the port defaults to 4710. |
| `--layout panel` | Use the self-contained controls without the Console Resources folder. |
| `--layout console` | Request the original artwork layout explicitly. |
| `--device-index N` | Select a device by its mixer index in the built-in panel. |
| `--writes` | Let the console change the engine (`set`/`post`) from the start; otherwise it only reads until you turn on Settings › WRITES. The menu entry passes it. |
| `--compact`, `--fit`, `--1to1` | Start in the compact view, or fitted / at 1:1 scale. |
| `--mock snapshot.json`, `--preview` | Run without an engine, from a saved snapshot or the built-in preview mixer, for UI work. |
| `--open SHEET`, `--open-plugin STRIP:SLOT`, `--view SPEC` | Start with a window, a plug-in panel or a mixer view open (see `--help`). |
| `--render out.png [--compact] [--scale N] [--size WxH]` | Headless render of one frame to a PNG: no window, no engine. Use it to compare against reference screenshots. |
| `--bench N` | Headless timing of N frames. |

To test against a daemon that cannot touch hardware, run it software-only on a spare port:

```bash
python3 mixer-engine/ua_mixer_daemon.py --no-hardware --no-bonjour --port 4711 -v
uaconsole --engine 127.0.0.1:4711
```

The engine connection is read-only by default. Tests that write use a software-only daemon on
a spare port, never a daemon or engine that drives real hardware.

### Tests in CI

The [Console job](../.github/workflows/ci.yml) runs for Console changes,
device maps and descriptors, the daemon CLI, mixer Python modules and the
simulated mixer used by the paired checks.

- `cargo build --workspace --all-targets --locked` and `cargo test --workspace --locked` on
  Ubuntu. These must pass. Keep `Cargo.lock` committed and current. The default build needs no
  system packages.
- The paired layouts and mixer shortcuts run the built Console headlessly with
  Python 3 and synthetic resources. No graphical session or hardware is required.
- `cargo fmt --check` for the crates that follow `rustfmt.toml` (today `oa-assets`) and
  `cargo clippy -- -D warnings` for `oa-assets` and `oa-setup`. The rest of the workspace is not
  rustfmt- or clippy-clean yet; format a crate with `cargo fmt -p <crate>` before adding it.
- `cargo check` with the `webview` feature (`plugin-ui`, `uaconsole`; installs the
  `libwebkit2gtk-4.1-dev` and `libgtk-3-dev` headers) when those crates or `Cargo.lock` change.

The CI runners have **no GPU and no UA resources**. A
test that needs either must detect that and skip itself at run time, not fail:

```rust
#[test]
fn renders_strip() {
    let Some(gpu) = gfx::Headless::new() else {
        eprintln!("skipped: no GPU adapter");
        return;
    };
    let Some(resources) = houston::Resources::locate() else {
        eprintln!("skipped: no Console resources (set CONSOLE_RESOURCES)");
        return;
    };
    // ...
}
```

Don't assume the opposite either: a runner may expose a software adapter such as llvmpipe, so
GPU tests must also pass on one. Pure CPU code (layout, `DrawList` building, protocol, tapers)
should be tested without either; that is most of `houston`, `rack` and `ua-engine`. Never commit
UA files as test fixtures. Tests that need them read them from the developer's own install,
like `houston/tests/oracle.rs`.

## License

GPL-2.0-only, like the rest of open-apollo. UA's art is not covered by this license and is not
distributed; see [NOTICE.md](../NOTICE.md).
