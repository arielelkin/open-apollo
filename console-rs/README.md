# uaconsole: a native mixer console for open-apollo

`uaconsole` is a Rust rebuild of UA's UAD Console mixer. It runs natively on Linux, so
open-apollo users no longer need to run the Windows Console under Wine. It talks to the
open-apollo mixer daemon (`mixer-engine/ua_mixer_daemon.py`) on TCP 4710, the same
protocol UA's own Mixer Engine speaks.

The full mixer uses artwork from your own UAD Console installation.
See [Where the art comes from](#where-the-art-comes-from). The built-in front panel
works without that installation.

## Direct monitoring

The shared mixer starts each supported device session with direct monitoring
off. **MON** on an analog input strip controls just that input's send
to MON L/R. Turning it off leaves recording, DAW playback and the channel mix
intact. It stays off on a new connection, including `--preserve-hardware`.
DAW software monitoring is separate.

```sh
python3 tools/oa-daemon-client.py direct
python3 tools/oa-daemon-client.py direct --input 1 status
python3 tools/oa-daemon-client.py direct --input 1 on
python3 tools/oa-daemon-client.py direct --input 1 off
```

The x4 and Twin X Gen 2 Duo use the existing strip faders at 48 kHz when
the device map and driver report compatible live strips. The switch
requires Console writes enabled. The mixer reports its configuration.
These paths have software coverage and await physical verification.
Other models retain their existing routing when capability is unknown.

## Front panel

The [local observer](../driver/TWIN-MKII.md#inspecting-the-front-panel-from-linux)
supplies live readings to the built-in panel. To view an existing observer,
use its loopback port.

```sh
uaconsole --panel --engine 127.0.0.1:14710
```

The green highlight follows the physical encoder. Each input shows its
source, gain, meter, 48 V, pad, low cut, polarity (**Ø Inv**) and stereo
link. On LINE and Hi-Z, **Mic 48 V** and **Mic pad** display the stored
microphone settings. The output section shows monitor and headphone level,
monitor mute, dim, mono, talkback and speaker selection. The L/R meters
measure the monitor path in dBFS. A dash means a reading is unavailable
or a meter is at its floor. Console groups small fluctuations below
−54 dBFS into 250 ms display updates. Signal onset, 6 dB changes, clips
and missing readings still appear on the next panel refresh. This only
affects the display. Meter acquisition and recording run continuously.

**Input monitoring** selects a centered send to MON L/R for that input.
In a desktop session **MUTE** silences its contribution while preserving
the selection. Red **UNMUTE** restores the selected mix. Both choices
start off and neither silences the input to recording applications.
The [CLI and Console](../mixer-engine/PANEL-MONITOR.md#input-monitoring-and-mute)
share these settings. Earlier observers report just the actual send.
Software monitoring in a recording application is separate.

Blue outlines identify hardware controls available through the current
[local session](../mixer-engine/PANEL-MONITOR.md#local-panel-controls).
Drag a knob up or down, holding **Shift** for smaller steps. The amber
target previews a change. Releasing the pointer submits it once. Press
**Esc** during a drag to cancel. The readout follows the device while
the change is pending.
One **Alt+wheel** notch moves one hardware step. MON and headphone levels
use 0.5 dB steps and input gain uses 1 dB steps.

Press **Tab** or **Shift+Tab** to move the amber outline between available
hardware controls. Arrow keys move a knob one step. **Space** or **Enter**
toggles a switch. Each press sends at most one change. **Esc** clears
keyboard focus.

The desktop session can offer separate monitor and headphone levels,
monitor mute, DIM, MONO, the two direct sends and LINE controls.
Use any blue control regardless of which input or output the hardware
knob selects. Changing the hardware selection cancels a drag in progress.
Dim captions on inactive knobs show a current constraint when known.
For example, **HP > MIN** means the headphone level is above minimum,
and **Send 1 on** means input 1 is feeding the monitor mix.
To change the effective direct send, including through strip mute,
mute MON at minimum and turn off DIM and MONO.
Enabling a send also requires HP at minimum. You can turn off an active
send at any HP level. Use the physical MON mute to silence a live mix.

Unmute starts at minimum. Later in the same session, the owner
can also offer unmute at or below the last unmuted level. Each gesture
can raise the level by up to 6 dB with a ceiling of −22 dB. While muted,
Console can only lower the level. You can still turn the physical MON
knob in either direction. With both sends off, the owner can offer
DIM or MONO individually through −28 dB. While either effect is active
only attenuation and mute remain available alongside a bounded clear.
Return to muted minimum to clear both separately if needed.

For headphones, turn off both direct sends, DIM and MONO. Keep MON muted
at minimum or playing at −28 dB or below after unmuting at minimum.
**Lower only** means
the owner allows attenuation. **Up to** shows the highest level available
on the next gesture, up to 6 dB higher and at most −22 dB. At **MIN**,
**Device limit** means no higher HP level is available yet. To establish
the limit, bring HP to minimum, then select HP and use the physical knob
to raise it to the desired maximum. Switching the knob to another target,
lowering HP in Console or adjusting MON up to −28 dB preserves this limit.
Turning HP down physically lowers it. Raising MON above −28 dB, enabling
DIM or MONO, or activating a send clears it. The first
reduction from above −22 dB goes to −22 dB or lower. **MIN** is the
headphone encoder's lowest reading. A headphone change leaves MON alone.

For LINE controls mute MON at minimum, set HP to minimum
and turn off both sends, DIM and MONO. On two unlinked LINE inputs
with gains between 10 and 47 dB, a desktop owner can offer low cut,
polarity and 1 dB gain steps. Each **Max** caption shows the upper
limit established on the physical panel for that channel. At **Max 10 dB**
the limit equals the minimum, so the knob stays inactive. Lowering a
gain in Console, adjusting MON or HP and then parking both outputs again
preserves the limit. Turning a gain on the Twin sets a new limit for that
input. Sends, effects, raising MON above −22 dB or a loss of input
eligibility or fresh readings reset both limits. A failed operation
also clears them once the driver has begun the change.

In the bench session keep the physical knob on MON. The owner can offer
headphone adjustment with MON muted at minimum or playing stereo at
−28 dB, with both sends, DIM and MONO off. With MON muted at minimum,
the owner can also offer LINE gain, low cut and polarity. Gain changes
by at most 1 dB per release within the 10–47 dB range.

Only a bench owner started with `--bench-inputs` can offer input
switching. Leave headphones disconnected at minimum and XLR empty.
With both sends, DIM, MONO and phantom power off, no Hi-Z jack inserted
and both gains in range, click **LINE** on either unlinked input to
select **MIC**. While on MIC, only that input's gain, **Pad** and return
to **LINE** are available. MIC gain also moves by 1 dB per release
within 10–47 dB. With two LINE inputs at matching gains, pad,
low cut and polarity, either **Stereo link** button controls the pair.
While linked, only unlinking is available. Each button shows its own
physical link bit. Phantom power, front-panel selection, talkback and
ALT are readouts.

**Change declined** means the owner did not send the command to the
device. **Change unconfirmed** means Console could not establish the
outcome and has disabled hardware controls. Console never retries a
hardware request automatically.

This view accepts only a local panel observer. It opens without the plug-in
helper, leaves full mixer preferences alone and rejects `--writes`. A stale
or disconnected observer hides the readings. The normal mixer and its
artwork remain available without `--panel`.

The [desktop launcher](#desktop-audio-on-linux) supplies
`--panel --desktop-session` when it owns the audio session.
The window shows **No Apollo connected** until the launcher
detects a device. The mixer appears automatically when the local observer
supplies fresh readings. The observer supplies the name, channel layout,
meter paths and available controls. The title bar shows whether the OS
uses the Apollo for input and output independently.
An owner can report **Waiting for Apollo power cycle** when an attachment
has already been used for a cold start. **App on muted output** or
**App on muted input** means an active stream is still routed to another
muted device. Console does not move that stream or unmute the device.
The owner can also report a muted, unassigned or silent OS input,
including a single channel at zero. This describes the OS audio route.
The hardware input meters can still move.
The launcher sends device availability, routing and level data over stdin
and receives desktop button requests over stdout. **MUTE** becomes a red
**UNMUTE** when muted. On input strips these buttons affect monitoring
only, leaving recording intact. **MON** controls the hardware monitor
outputs. **OS output volume** and its mute control act on the virtual
playback device, before the hardware volume controls. The monitor
and headphone rings follow the mixer taper while the dB values show the
device readback. The owner can supply
`--monitor-socket PATH` separately for the hardware controls. **Disconnect**
keeps the session open until the launcher receives a separate confirmation.
Additional windows show **Connected · Read only** and follow an existing
session. Starting the panel by itself grants no driver access.
**Driver update required** means the installed package is out of date or
the module does not match the running kernel. **Mixer already in use**
means the owner cannot claim the local mixer endpoint.

Use **Ctrl+1** to switch between fit and actual size, **Ctrl++** or
**Ctrl+−** to zoom, **Ctrl+0** to reset zoom, **F11** for full screen
and **F1** for performance statistics.

On Linux, **Ctrl+Q** quits Console. **Ctrl+W** and **Alt+F4** close
the focused window. During playback, quitting Console or closing
the main window starts the same process as **Disconnect**. Turn off your
speakers, then click **Speakers off** when the button becomes available.
If you asked to quit or close the main window, Console exits when the
launcher reports that audio has disconnected. **Disconnect** alone leaves
the window open.

During an attended Linux [monitor check](../mixer-engine/PANEL-MONITOR.md),
use the local port and socket supplied by the supervisor.

```sh
uaconsole --panel --engine "127.0.0.1:$PORT" --monitor-socket "$SOCKET"
```

An action appears only when the supervisor offers a change from the
displayed level and mute state. Click once and wait for confirmation.
Console keeps showing measured values while the daemon checks the panel
and external recorder. A verification applies to that change only.
The CLI shares the same single-use action. Use one client at a time.
Closing Console cannot cancel an operation the supervisor has accepted.
Keep the observer running until the client has displayed the last result.
If the connection drops before Console sees both the receipt and live
target, it treats the outcome as unknown even if the device has moved.
If confirmation fails, stop and check the physical controls. Do not retry.
Keep speakers and headphones disconnected throughout this test.

## Install

### Desktop audio on Linux

The optional desktop launcher runs the existing Console, mixer and CLI
with a single duplex audio session. This release has a live desktop
backend for one **Apollo Twin MkII DUO at 48 kHz**. Other models can use the
ordinary mixer installation below. A layout visible in a simulation does
not establish hardware support.

Use the Rust prerequisites below, a C compiler, ALSA and PipeWire
development files, Python 3.10+ with PyGObject, systemd/logind, udev,
util-linux, a PipeWire desktop with the Pulse tunnel module and JSON-capable
`pactl`, and WirePlumber 0.4.x or 0.5.6+ in the 0.5 series. The private
asynchronous graph needs PipeWire 1.4.9 or newer. The desktop server can
stay at its distribution version. To use a separate runtime, pass
`--pipewire-prefix /absolute/prefix` to both commands. Use
`--pactl /absolute/path/to/pactl` if needed.

```sh
bash scripts/install-uaconsole.sh --desktop-audio --check
bash scripts/install-uaconsole.sh --desktop-audio
```

The check inspects tools without opening a device. The second command
installs the per-user files and one menu entry. The built-in front panel
needs no Console artwork. Follow the [one-time driver service setup](../driver/twin-service/README.md#one-time-setup)
separately. The service owns module loading and private firmware.
The app and CLI run as the desktop user.

1. Follow the [driver startup conditions](../driver/twin-service/README.md)
   and pause other audio. Open **Open Apollo Console**. It watches for
   the device, including while disconnected.
2. Select **Apollo Twin MkII MON L/R** and **Apollo Twin MkII LINE 1/2**
   in the OS sound settings as needed. Playback and recording are
   available together. Applications using system defaults need no special
   launcher. Reopen a stream if it retained the previous device.
3. Keep Console open while using the interface. The launcher mutes other
   local devices to limit fallback and can leave them muted if audio is
   still active or devices changed. Check OS sound settings after disconnect.
4. Pause playback and finish recording before **Disconnect**. Switch
   speakers off, unplug headphones and mute MON before confirming. For
   active input sends, return MON to minimum and clear DIM and MONO.
   The next cold start requires a new power cycle. Close Console before
   reinstalling. The user uninstall option leaves the system service installed.

### From source (any distribution)

You need Rust 1.89 or newer from [rustup](https://rustup.rs); distribution Rust packages are
often too old. Then, as your normal user (not root):

```bash
bash scripts/install-uaconsole.sh
```

The script:

1. builds `uaconsole` with `cargo build --release`
2. installs it to `~/.local/bin/uaconsole` and, with Python 3.9 or newer available, installs
   `~/.local/bin/oa-daemon-client`. It keeps any existing personal command or symlink.
   The installed CLI includes its desktop helper and runs without the checkout.
3. adds an **Open Apollo Console** menu entry (`~/.local/share/applications/uaconsole.desktop`)
   with a generic mixer icon
4. checks for the Console art, the fonts and a Vulkan driver, and tells you what is missing

Run `oa-daemon-client --help` from any directory. The command includes its Python
helper and replaces `python3 tools/oa-daemon-client.py` in the examples. It uses
the same running mixer as Console. Available controls depend on the device and
session. The installer leaves an existing personal command or symlink in place.

| Option | Effect |
|---|---|
| `--prefix DIR` | install in `DIR/bin` and `DIR/share`, plus `DIR/lib` for desktop audio |
| `--desktop-audio` | install the desktop launcher, mixer and stereo bridge with the built-in panel |
| `--no-build` | install the binary already built in `console-rs/target/release` |
| `--resources DIR` | copy a Console `Resources` folder to `~/.local/share/open-apollo/console-resources` |
| `--check` | check fonts, graphics and either the artwork or the desktop audio tools without installing |
| `--smoke-test` | after installing, render one frame offscreen to check the GPU and art |
| `--uninstall` | remove the console, installed CLI, menu entry and icon (a copied `Resources` folder is kept) |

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
the console and its CLI).

```bash
bash scripts/setup.sh          # from the repository root; --demo: simulated install, nothing changes
```

## Run

1. Start the mixer daemon. The open-apollo installer does this; by hand:

   ```bash
   python3 mixer-engine/ua_mixer_daemon.py
   ```

2. Open the console in any of these ways:
   - the **Open Apollo Console** menu entry, which runs `uaconsole --writes`: the console
     controls your Apollo;
   - the `uaconsole` command, which shows the mixer and changes nothing until you turn on
     Settings › WRITES (or start it with `--writes`).

uaconsole connects to the local daemon on `127.0.0.1:4710` by default. To use an engine on
another machine, pass `--engine`:

```bash
uaconsole --engine 192.0.2.20        # port 4710
uaconsole --engine studio-pc.local:4710
```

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
`bash scripts/install-uaconsole.sh --check` shows what uaconsole will find.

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
| `UAD Console resources not found` | Run `bash scripts/install-uaconsole.sh --check`, then see [Where the art comes from](#where-the-art-comes-from). Point uaconsole at any folder with `CONSOLE_RESOURCES=/path/to/Resources`. |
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

The `console-rs` job of `.github/workflows/ci.yml` (see `.github/CI.md`) runs on every change
under `console-rs/` or `mixer-engine/device_maps/`:

- `cargo build --workspace --all-targets --locked` and `cargo test --workspace --locked` on
  Ubuntu. These must pass. Keep `Cargo.lock` committed and current. The default build needs no
  system packages.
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
