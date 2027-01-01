# uaconsole: a native mixer console for open-apollo

`uaconsole` is a Rust rebuild of UA's UAD Console mixer. It runs natively on Linux, so
open-apollo users no longer need to run the Windows Console under Wine. It talks to the
open-apollo mixer daemon (`mixer-engine/ua_mixer_daemon.py`) on TCP 4710, the same
protocol UA's own Mixer Engine speaks.

The full mixer uses artwork from your own UAD Console installation.
See [Where the art comes from](#where-the-art-comes-from). The built-in front panel
works without that installation.

## Direct monitoring

The ordinary mixer uses the existing channel faders, pan, mute and solo
for the control-room mix, including with live DSP strips or hosting enabled.
The Twin MkII desktop starts its separate input sends off as before.

On the x4 and Twin X Gen 2 DUO, start the PCIe mixer with
`--independent-monitoring` to opt into a separate **MON** switch for each
analog input. Each starts off on every connection and resume, including
with `--preserve-hardware`. Switching it off leaves recording, DAW
playback and the stored mix intact. DAW software monitoring is separate.

```sh
python3 tools/oa-daemon-client.py direct
python3 tools/oa-daemon-client.py direct --input 1 status
python3 tools/oa-daemon-client.py direct --input 1 on
python3 tools/oa-daemon-client.py direct --input 1 off
```

Opt-in needs an identified device and a matching analog map at startup.
The switch requires Console writes enabled, 48 kHz and compatible live
strips. If these hardware conditions are lost, the mixer reports the
switch unavailable and does not restore the send automatically. An unknown
state cannot confirm silence. These two models have software coverage
only for the new switches.

## Front panel

The [local observer](../driver/TWIN-MKII.md#inspecting-the-front-panel-from-linux)
supplies live readings to the built-in panel. To view an existing observer,
use its loopback port.

```sh
uaconsole --panel --engine 127.0.0.1:14710
```

The green highlight follows the physical encoder. Each input shows its
source, gain, meter, 48 V, pad, low cut, polarity (**Ø Inv**) and stereo
link. On LINE and Hi-Z, **48V** and **Mic pad** display the stored
microphone settings. The output section shows monitor and headphone level,
monitor mute, dim, mono, talkback and speaker selection. The L/R meters
measure the monitor path in dBFS. A dash means a reading is unavailable
or a meter is at its floor. Console groups small fluctuations below
−54 dBFS into 250 ms display updates. Signal onset, 6 dB changes, clips
and missing readings still appear on the next panel refresh. This only
affects the display. Meter acquisition and recording run continuously.

On the Twin MkII a single maximum reading on a 12-bit MON meter can
light **CLIP** in red for two seconds by default. The 16-bit input
meters also trigger one step below maximum. The meters cannot tell
whether samples were truncated or measure peaks between samples. Use
MON to set listening level. For more digital headroom during playback,
lower the application or OS output volume.

**Input monitoring** selects a centered send to MON L/R for that input.
In a desktop session **MUTE** silences its contribution while preserving
the selection. Red **UNMUTE** restores the selected mix. Both choices
start off and neither silences the input to recording applications.
The [CLI and Console](../mixer-engine/PANEL-MONITOR.md#input-monitoring-and-mute)
share these settings. Earlier observers report just the actual send.
On the [tested Twin MkII DUO](../mixer-engine/PANEL-AUDIO.md#installed-desktop),
the monitor mix also reaches the headphones with MON muted. For direct
mic monitoring, mute MON, start HP low, unmute the input strip and turn
on **Input monitoring**. Leave software monitoring off to avoid an echo.
Turn off the send before unmuting the speakers. MON and HP have separate
levels and share this mix.

Filled switches show active settings. A dash indicates missing readback.
The [local session](../mixer-engine/PANEL-MONITOR.md#local-panel-controls)
supplies the available actions.
Drag a knob up or down, holding **Shift** for smaller steps, or scroll
over a knob. Each wheel notch changes MON or headphone level by 2 dB
or 0.5 dB with **Shift**. Input gain changes by 1 dB per notch.
Keep scrolling to continue the adjustment as the Twin responds. Console
limits each event and the movement waiting to be sent to three ordinary
notches (6 dB for outputs, three steps for inputs). Excess movement is
discarded. Reversing direction clears any leftover fraction of a step.
If a Twin MkII reads 0 dB on LINE, the first
upward step reaches 10 dB, its lowest writable gain. Scrolling down
from zero leaves the gain alone.
With the Twin's desktop controls, gain, MON and headphone levels change
as you drag. Console sends the first change immediately. While the device
confirms it, Console keeps just the latest position. An amber number shows
the requested value. The outline disappears when you release the knob or
stop scrolling. **Esc** cancels unsent changes. It cannot undo a change
that has already reached the device.

While a change is pending, a different knob can show a preview. Start a
fresh gesture after confirmation to change that second knob. An unexpected
readback or a declined request ends the current gesture. Switches wait for
fresh readback. A dimmed number is read-only.
The green strip header always follows the physical selector.

Clicking, dragging or scrolling a knob selects it for the arrow keys
without moving the physical selector. Wait for a scroll to finish before
using the keys. **Tab** or **Shift+Tab** moves keyboard focus between
available controls. A focused knob has an amber underline.
Arrow keys move outputs by 0.5 dB and input gain by 1 dB. In the desktop
session, hold **↑** or **↓** to keep turning the selected knob. Release
the key before changing direction. **Space** or **Enter** toggles a switch
once per press. **Esc** clears keyboard focus.

In the desktop session, MON and headphone levels are independent.
Both accept −96 to 0 dB. The hardware knob selects what you turn by hand.
Console can adjust either output, including while MON is muted, and
switch DIM, MONO and each input send independently. The stored level
takes effect on unmute. The output controls do not set a maximum listening
level. **MUTE** on MON leaves the headphone output active.

Each eligible unlinked LINE input has separate gain (10–65 dB), low cut
and polarity controls. On preamps with both sources, the filled **MIC**
or **LINE** segment follows the device. Only the other segment accepts a
click, and only with a [source change grant](../driver/TWIN-MKII.md#micline-selection).
The [gain-only option](../driver/twin-service/README.md#optional-mic-gain)
enables gain on an eligible input already set to MIC, even with MON or HP
selected. On one Twin MkII DUO, the [MIC 1 gain check](../driver/TWIN-MKII.md#mic-preamp-controls)
passed with MON selected. The [preamp edits option](../driver/twin-service/README.md#optional-preamp-edits)
also enables MIC low cut and polarity. **Stereo link** becomes available
when both rear LINE inputs have matching gains, pad, low cut and polarity,
with phantom and Hi-Z off. Unlink the pair to edit each preamp again.
The optional [guarded relay profile](../driver/twin-service/README.md#optional-guarded-preamp-relays)
enables **MIC**, **LINE** and MIC **PAD** when both outputs are at minimum,
MON is muted and the [input and clock conditions](../driver/TWIN-MKII.md#micline-selection)
are satisfied. Select MON on older drivers. With a matching driver and
owner you can leave PREAMP 1 or 2 selected while editing either strip.
Leave the knob and buttons untouched until confirmation.

On one Twin MkII DUO at native 48 kHz, both clients switched each input
to MIC, toggled PAD and restored LINE with MON selected. With PREAMP
selected, the hardware check covered Console edits to the opposite input.
The CLI reflected those edits and the earlier link and unlink changes.
48V, talkback and speaker selection follow the device.
Changing a setting during a drag can cancel the edit.
Console never repeats a stale command.

In the bench session keep the physical knob on MON. The owner can offer
headphone adjustment with MON muted at minimum or playing stereo at
−28 dB, with both sends, DIM and MONO off. With MON muted at minimum,
the owner can also offer LINE gain, low cut and polarity. Gain changes
by at most 1 dB per release within the 10–47 dB range.

In bench mode, input switching requires `--bench-inputs`. Leave headphones
disconnected at minimum and XLR empty.
With both sends, DIM, MONO and phantom power off, no Hi-Z jack inserted
and both gains in range, click **MIC** on either unlinked LINE input.
While on MIC, only that input's gain, **Pad** and return to **LINE**
are available. MIC gain also moves by 1 dB per release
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
has already been used for a cold start. A stream can continue on a different
device even when the OS default changes. Check its route in the OS mixer.
The owner can also report a muted, unassigned or silent OS input,
including a single channel at zero. This describes the OS audio route.
The hardware input meters can still move.
The launcher sends device availability, routing and level data over stdin
and receives desktop button requests over stdout. **MUTE** becomes a red
**UNMUTE** when muted. On input strips these buttons affect monitoring
only, leaving recording intact. **MON** controls the hardware monitor
outputs. The top bar shows the default OS input, default OS output
and playback volume. Adjust them in system sound settings. The input
knobs show the Apollo’s preamp gains. OS output volume acts on the virtual
playback device before both hardware volume controls. At 100% the
desktop bridge passes playback at unity gain. Earlier bounded sessions
attenuated playback by about 36 dB. Start at a low hardware level when
switching profiles. Desktop processing and individual app volumes can
also affect levels. Every knob uses a segmented ring. The white pointer
and the end of the lit ring share one angle. On MON and headphones
they follow the mixer's nonlinear scale, while a given drag distance
still corresponds to a fixed change in dB.
The owner can supply
`--monitor-socket PATH` separately for the hardware controls.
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
the main window stops accepting edits, clears active input sends and
closes the audio path. Console exits once the owner reports that audio
has disconnected. Powering off the interface while Console remains
open returns to device discovery.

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

With the optional [live host](../driver/twin-service/README.md#change-the-daw-insert-during-one-desktop-session),
choose an effect directly in your DAW. Standard track inserts leave the
recorded file unchanged. On the [input insert profile](../driver/twin-service/README.md#console-input-inserts),
choose **MON** to keep the recording dry or **REC** to print enabled
effects into new takes. This choice applies to the whole input strip.
Enable input monitoring separately to listen.

On a MIC or LINE strip, click **+ Add plug-in** and type to filter the
list. Click an occupied slot’s name to open its editor. Closing the
editor leaves the effect in place. The power button bypasses or resumes
one effect. When the session offers a chain, fill up to four slots in
order from top to bottom. Open a slot’s arrow to replace, insert before,
move or remove a plug-in. Single-slot sessions retain the **×** button.

Open **Audio FX** above the chain to **Save chain** for that input.
Recall replaces the current chain. **Recall in MON** keeps new takes dry
even if you saved in REC. **Recall in REC** is available only for chains
saved in REC. Reconnecting never recalls effects automatically. If
**Restore** appears after an interruption, open it and choose **Finish
restoring settings** to complete the remaining edits.

Both Neve 88RS editions start with EQ **Out**. Select **In** to hear
the EQ. Older sessions expose four band gains and EQ In/Out. Extended
sessions also offer dynamics, filters, routing and further EQ controls.
Percentages indicate knob positions. Drag or scroll to adjust, hold Shift
for fine changes, or double-click to reset a knob. Use Tab and the arrow
keys to edit from the keyboard. Escape closes the editor.

The older [fixed 1176 profile](../driver/twin-service/README.md#optional-1176-for-daws)
retains its disconnected **1176 for DAWs** switch.

Use the Rust prerequisites below, a C compiler, ALSA and PipeWire
development files, Python 3.10+ with PyGObject, systemd/logind, udev,
util-linux, a working PipeWire desktop with Pulse compatibility,
`pw-cli`, `pw-dump`, `pw-link` and a JSON-capable `pactl`. The bridge
uses the system PipeWire client (1.0.5 or newer) by default. It runs two
streams on the existing desktop server. The legacy Pulse tunnel and
private server are no longer required for Console. To select a separate
client runtime or Pulse utility, pass `--pipewire-prefix /absolute/prefix`
or `--pactl /absolute/path/to/pactl` to both commands. The desktop
server, OS defaults and application launchers stay under your control.

See the [hardware results](../mixer-engine/PANEL-AUDIO.md#installed-desktop)
and [simulated timing measurements](../mixer-engine/PANEL-AUDIO.md#make-both-channels-available-in-sound-settings).
For Ardour, use the system PipeWire JACK library.
See [recording and monitoring](../mixer-engine/PANEL-AUDIO.md#ardour)
for the stereo template, hearing a live input through Ardour and
replaying a take.

```sh
bash scripts/install-uaconsole.sh --desktop-audio --check
bash scripts/install-uaconsole.sh --desktop-audio
```

The check inspects tools without opening a device. The second command
installs the per-user files and one menu entry. The built-in front panel
needs no Console artwork. Follow the [one-time driver service setup](../driver/twin-service/README.md#one-time-setup)
separately. The service owns module loading and private firmware.
The app and CLI run as the desktop user.

1. Check the [driver requirements](../driver/twin-service/README.md).
   Keep powered speakers off during startup, clock changes and shutdown.
   Open **Open Apollo Console**. It watches for
   the device, including while disconnected.
2. Select **Apollo Twin MkII MON L/R** and **Apollo Twin MkII LINE 1/2**
   in the OS sound settings as needed. Playback and recording are
   available together. Applications using system defaults need no special
   launcher. Reopen a stream if it retained the previous device.
3. Keep Console open while using the interface. Other devices keep their
   OS mute and volume settings. If a stream is still connected at shutdown,
   its Apollo endpoint can remain visible and silent until reconnection or
   logout. Select a different device in OS settings to move the stream.
4. Save recordings before closing Console or powering off the interface. After a successful cold start
   the next attachment needs a power cycle of the Apollo. Close Console
   before reinstalling. The user uninstall option leaves the system
   service installed.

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
