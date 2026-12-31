# A private 48 kHz session for the Twin MkII DUO · Beta

This opt-in path gives selected applications two LINE inputs and MON L/R.
It keeps one duplex transport running across app starts, pauses, idle
periods and client sample rate changes. The existing daemon serves panel
readback to Console and the CLI at the same time. It leaves the desktop
PipeWire service, sound defaults and other Apollo models alone.

The software tests use clocked simulated PCMs. **Keep powered speakers
and headphones disconnected.** For a physical check, use only a padded
recorder on MON L/R, with monitoring and phantom off and no return cable.
The [direct monitor setting](../driver/TWIN-MKII.md#direct-monitoring)
controls the analog mix into MON independently of recording and host
playback. It defaults to off when setup succeeds. The stereo session
requires a driver that reports this setting. Both Console and the CLI
show each send separately. See [hardware results](#what-ran-on-hardware)
for the driver readback and independent recorder checks.

The default owner is a foreground terminal. A desktop supervisor may
use `--stereo-owner desktop` and hold the write end of an empty pipe to
the daemon's standard input. Disconnecting the parent ends the session.
With the default `mkii_controls=0`, both modes require the driver’s MON
command gate disabled and direct monitoring off throughout. The separate
[local controls](PANEL-MONITOR.md#local-panel-controls) require an
explicit driver mode and a private socket.
Without a socket, a session on the bounded driver (`mkii_controls=1`)
also leaves controls read-only and requires both direct sends off.
The bench driver (`mkii_controls=2`) requires the H5 owner and socket.
Once a stream has run with `mkii_controls` enabled, even read-only,
`mixer_state` reports the mailbox counts and busy and invalid flags after
the streams close. Direct sends use the same flags and their separate
route readback.
The same snapshot reports the oldest panel generation still usable for
a request while both flags are zero. This bound can be one ahead of the
current readback while a new sample is pending. In mode 1,
`monitor unmuted_at_zero 1` means the driver observed an unmuted MON
at minimum with DIM and MONO off during this transport. It records
panel state even when playback is silent.

Only `--stereo-owner h5` accepts a prepared attended session with the
original `mkii_monitor_test` gate enabled. It requires a supervisor lifetime pipe, direct monitoring
off at startup and a padded recorder as the only load. It gives the
audio server no device write privileges. The local supervisor uses
`panel_monitor.MonitorSession(..., direct=True)` to offer one switch on
one input to Console or the CLI. A change requires MON muted at minimum, a one-use
local confirmation and fresh driver readback.
The sequence enables 1, enables 2, disables 1, then disables 2.
Read `/devices/0/inputs/N/DirectMonitor/value` (zero-based N) for each send
or use `oa-daemon-client.py direct --input 2 status` (one-based input).

Restore **OFF** before stopping either stream. If the switch fails,
assume monitoring may be on. Keep MON muted at minimum, leave only the
recorder connected, and stop through the supervisor. Never retry a failed
write. After verified removal a cold start clears the live mix. Confirm
**OFF** with the recorder before reconnecting speakers.

## What ran on hardware

One Twin MkII DUO on native Thunderbolt 2 ran the private PipeWire
1.4.9 profile below at 48 kHz with the 8,192-frame playback buffer
primed. Firefox ran first, then Ardour, on one continuous transport.
An independent JACK observer counted 2,421 consecutive 2,048-frame
periods without a reported fault or xrun. A padded Zoom H5 recorded
both MON outputs from before driver load through removal. The driver
unloaded and PCI bus mastering was off at the end of the run.

| Check | Result |
|---|---|
| Firefox over Pulse | All three stereo passages matched the source at 16-bit precision in the digital capture. The first resume matched the pause position. The second repeated 128 frames. |
| Ardour 8.4 via JACK | All 1,103,872 saved stereo frames matched the LINE tap. A second Ardour process reopened the session. After accounting for replay gain, 1,100,986 frames matched exactly between the edge fades. |
| Analog MON L/R | Both H5 channels matched Firefox playback and Ardour replay. MON stayed quiet during LINE recording with both sends off. Peaks in all six quiet windows stayed below −71 dBFS at the padded recorder inputs. |
| Direct monitoring | Console enabled input 1 then input 2. The CLI disabled them in the same order. Driver readback confirmed each change. The H5 matched the combined mix with both sends on. MON was muted in both single-input states during this run. |

A later H5 recording matched the expected mix on MON L/R for input 1
alone, both inputs and input 2 alone. Each comparison used the recorded
LINE tracks as its reference.

The physical test used Ardour's Lua host, disconnected playback while
recording, then routed the unarmed track directly to MON for replay.
The stereo template and its master bus have separate simulated-device
coverage. The recorder measurements apply only to the tested gain
setting and run. They do not establish protection against fault
transients. An earlier [monitor control test](../driver/TWIN-MKII.md#extended-playback-and-physical-outputs)
measured a 6 dB level change, mute, unmute and restore.

### Installed desktop

For the same desktop audio session without a window, run
[`oa-daemon-client session`](../docs/console-fx.md#starting-audio).
With Console open, the CLI can already control the mixer, subscribe to
meters and edit input effects.

The [optional Console desktop setup](../console-rs/README.md#desktop-audio-on-linux)
ran on one Twin MkII DUO at 48 kHz over native Thunderbolt 2. Ubuntu's
PipeWire 1.0.5 served regular desktop applications.

**Current desktop bridge.** The installed Console used the system
PipeWire graph for playback and recording together. A padded H5 recorded
MON L/R from before power-up through driver removal. There were brief
pulses at power-up and during the [optional cold clock change](../driver/twin-service/README.md#optional-cold-clock-change)
from 44.1 to 48 kHz, despite MON mute at minimum. Keep speakers off for
these transitions and shutdown.

- Spotify played, paused and resumed on both channels. OS mute and MON
  mute each silenced the signal and restored the previous level.
- Ardour 8's Lua host used JACK and the stereo template. The H5 matched
  both inputs with **In** selected on the unarmed track. With external
  monitoring, Auto and both input sends off, MON stayed quiet during
  recording. A second Ardour process reopened the 999,808-frame stereo
  take. The active passage on each channel matched on MON through the master bus.
  The test disconnected the click and auditioner from the analog source
  device. It did not measure physical monitoring latency.
- The driver reported one transport generation, no xruns and a normal
  removal. On a separate start already at 48 kHz, the listener confirmed
  clean Spotify playback, pause and resume through both powered monitors.
- In a separate headphone test, ALSA playback ran out of samples while idle after
  about 7½ minutes. Capture then closed. The driver reported no PCIe,
  AX or DSP errors. After powering the Twin off and on, the open Console
  reconnected without a reboot. The cause of the underrun is unresolved.
- On that new connection, a stereo reference reached the correct sides
  of a padded H5 on the headphone jack. With MON muted at minimum, HP at
  −28 dB and computer playback paused, enabling **Input monitoring** on
  MIC 1 sent the mic to both headphone channels. Both returned to the
  noise floor when disabled. Capture contained the mic in all three
  passes. This tests the shared mix. Independent cues and direct
  monitoring latency remain unmeasured.

**Earlier desktop tunnels.** The private engine used PipeWire 1.4.9.
These observations cover separate sessions.

- Ardour 8's Lua host recorded both LINE inputs via JACK, saved, closed
  and reopened the session. All six stereo links through the track and
  master bus were present for replay. A padded H5 on MON L/R recorded
  both channels. The whole-file comparison failed on playback onset
  (about 496 ms) and the quiet lead-in. The separate 16-second check
  of the active phrases matched both channels without a detected gap.
- With the source set physically to MIC 1, the user recorded a mono
  dynamic microphone in the Ardour GUI and heard the saved take through
  powered monitors. The user also heard clean Spotify playback.
- A listener identified left and right in headphones and heard simultaneous
  playback while a recorder on MON showed stereo. Headphones remained
  audible with MON muted.
- The user heard the live mic through headphones using Ardour's software
  monitoring with substantial delay. With software monitoring disabled,
  the driver reported the input 1 send as active, but the
  listener heard no mic in headphones. MON was muted at minimum level.
  The cause remains unknown.

For playback and overdub planning, a [simulated LINE-to-MON link](#build-and-test-without-hardware)
using those PipeWire versions took about 150 ms in the private engine and
590–610 ms through both desktop tunnels. The simulation omitted the DAW
and hardware. Changing Ardour's buffer alone cannot remove that delay.

## Prerequisites

* Build with a C compiler, make, pkg-config and development files for
  `libpipewire-0.3` and `alsa`. PipeWire must provide the target rate and
  period fields in `spa_io_clock` (0.3.68 or newer). Check the development
  files with `pkg-config --print-errors --exists 'libpipewire-0.3 >= 0.3.68' alsa`.
  Use the system packages for PipeWire, its Pulse module and CLI tools,
  WirePlumber, udev and setpriv.
* The private graph supports WirePlumber 0.4 with `policy.conf` and the
  0.5 series starting at [0.5.6](https://pipewire.pages.freedesktop.org/wireplumber/resources/releases.html#wireplumber-0-5-6)
  with the packaged [policy profile](https://pipewire.pages.freedesktop.org/wireplumber/daemon/multi_instance.html).
  The supervisor looks for `share/wireplumber` under the installation
  prefix of the system binary. On 0.5 it loads only the base file and
  a private fragment that disables hardware discovery and stream state
  restoration. A missing policy is a startup error. The private process
  may report unavailable D-Bus or RTKit services because it has no
  connection to the desktop or system bus.
* For hardware use, first prepare the
  [isolated duplex driver](../driver/TWIN-MKII.md#duplex-mode)
  with both input strips live, `pcm_live_start=1` and
  `mkii_monitor_test=0`. Use the default hrtimer path (`period_irq=0`).
  Keep the raw card out of desktop discovery using
  `ACP_IGNORE=1` and `PULSE_IGNORE=1`. The desktop user needs authorized
  access to the prepared card's control and both PCM nodes. The session
  does not grant access, load modules or upload DSP code. Only an
  explicit [local control request](PANEL-MONITOR.md#local-panel-controls)
  can change the input monitor sends in an active session.
* Use rear LINE 1/2 with both stored MIC phantom settings off, LINK,
  ALT, DIM and MONO off and the Hi-Z jack empty. Start muted at minimum.
  Stay at the terminal and keep the wiring and power unchanged. Keep a
  sleep inhibitor active from driver preparation through driver removal.
  Do not suspend, hibernate or disconnect Thunderbolt.

## Build and test without hardware

From the checkout root, as a normal user, run

```sh
make -C mixer-engine/audio oa-pw-duplex
python3 mixer-engine/tests/audio/run.py
```

The test builds a fresh bridge and a temporary ALSA plugin. It supplies
only file-backed devices. The simulated clock advances from prepare so
the test can measure startup headroom in both join orders. It checks
the exact 48 kHz stereo sequence before and after idle, 44.1 kHz conversion
in both directions, silent unused outputs and shutdown on injected faults.
One case makes two capture periods available at a time. The bridge spaces
successive graph cycles by at least half a period (21.3 ms at 48 kHz) so
recording clients have time to consume each block. Normal capture still
sets the pace. The test checks delivery timing and every recorded frame.
A second case starts playback first and delays one pair by another
32 ms. It checks that playback stays live and both LINE blocks arrive.
The unlink case plays a marker, waits for three seconds of silence and
removes both playback links individually while a recorder stays connected.
It requires continuous LINE data and silent output for two more ring lengths.
This case and the Ardour test below run the driver's extracted PCM callbacks
against simulated CPU and device buffers. Each helper has a separate image.
These tests can catch an empty playback ring even if the pointer has wrapped.
The driver host tests cover shared locking separately. Neither fixture runs
a kernel interrupt or accesses hardware. The unlink case needs `pw-dump`.

To isolate the delay heard when monitoring through a DAW, run
`python3 mixer-engine/tests/audio/run.py --desktop-latency`. This needs
the Pulse tunnel module and `pactl`. A direct link takes the place of DAW
processing. The first run connects LINE to MON in the private engine.
The second connects the corresponding endpoints in a simulated desktop
at 1,024 frames. Add `--pipewire-prefix /absolute/path` to test a different
engine runtime while retaining the system desktop packages.

The test reports three stereo marker delays on the same simulated clock,
including the offset between capture and playback preparation. It checks
both channels for gaps between markers and the other outputs for silence.
These numbers exclude converters, DSP and DAW processing. They measure
software routing delay and cannot establish the latency of a hardware send.
Each run samples one startup per route. Compare separate runs to see the
variation in tunnel buffering.

To check the Console path, add the PipeWire JACK library directory.
The test inserts a stereo JACK client between the public desktop ports,
uses the driver's PCM callbacks at both ends and exercises both startup
orders. The first pass delays a playback wake by one 1,024-frame graph
cycle during the signal. The second starts playback later, batches capture
and delays one capture notification by the same amount. A third pass
allows the JACK client to follow ordinary block size changes. A second
app plays silence at a smaller quantum and exits. Check that the graph
runs at both sizes, the initial ring is silent, both channels are
continuous between markers and the other eight lanes stay silent.
Compare the measured delays with the latency published to JACK.
The fourth pass switches JACK into freewheel between two stereo marker
trains. It checks that all routes stay connected, that neither the offline
signal nor capture from the pause reaches MON, and that both trains meet
the same latency and continuity checks.
The test also withholds the process callbacks after a simulated clock
switch and checks that both directions report a timeout.

```sh
python3 mixer-engine/tests/audio/run.py --desktop-latency --desktop-jack "$JACK_DIR"
python3 mixer-engine/tests/audio/ardour.py --desktop "$JACK_DIR"
```

These commands use a temporary desktop and simulated PCMs. No application
needs to be running. Use the system JACK headers and PipeWire JACK library,
and install `pw-play` and `pactl`. An explicit `--pipewire-prefix` selects the bridge
client libraries. The desktop server still uses the system installation.
The Ardour test checks a fresh profile and a separate software-monitoring
profile. It records on Auto, requires silence at MON through Stop and
verifies both signals after reopening and replaying through Master.
Independent clocks require resampling, so this test checks the signals,
channel assignment, duration, level and gaps. The private test retains
its sample-exact check.

The clocked PCM regression suite runs from pytest when its dependencies
are present. Run the JACK latency and Ardour commands separately.
`python3 -m pytest mixer-engine/tests/test_panel_audio.py -k desktop_tunnels`
also runs the desktop and backend on two isolated graphs. It resumes a
paused player after the default output changes, checks that a second
stream pinned to another output stays muted, records stereo LINE and
verifies the original routes and mutes after shutdown. It needs the
PipeWire Pulse tunnel module, `pacat`, `pactl`, `pw-cli`, `pw-metadata`,
`gst-launch-1.0`, `gst-inspect-1.0` and the GStreamer `audiotestsrc` and
`pulsesink` elements.

The simulated tests have passed with the following userspace packages on
an Ubuntu 24.04 host. Additional stacks were unpacked privately. These
checks cover the private software graph only.

| Packages | PipeWire | WirePlumber |
|---|---|---|
| Ubuntu 24.04 | 1.0.5 | 0.4.17 |
| Ubuntu 24.10 | 1.2.4 | 0.5.6 |
| Debian 13 | 1.4.2 | 0.5.8 |
| Ubuntu 25.10 | 1.4.7 | 0.5.10 |
| Arch Linux (2025-02-01 archive) | 1.2.7 | 0.5.7 |
| Arch Linux (2026-01-01 archive) | 1.4.9 | 0.5.13 |

## Keep an older desktop and use a private audio runtime

The basic tests above do not cover a client disappearing in the middle
of a graph cycle. With PipeWire 1.0.5 a dummy driver test lost a whole
block on that event even with zero reported xruns. The stereo bridge
waits for MON to complete each cycle, so an unfinished cycle can also
stop both streams. Reconnecting clients automatically would discard audio.

On systems with an older desktop, the optional private runtime uses a
matching PipeWire server, graph client and JACK library. The
`--pipewire-prefix` option on a private session requires PipeWire
1.4.9 or newer and verifies both asynchronous endpoints. The private Pulse
server and explicitly selected JACK clients use [asynchronous scheduling](https://pipewire.pages.freedesktop.org/pipewire/page_scheduling.html).
Native PipeWire clients choose their own settings. Budget an extra 2,048
frames (42.7 ms at 48 kHz) on playback and potentially another block on
capture. The tests verify audio content. Capture latency and overdub
alignment remain unmeasured. Use hardware monitoring for live input.
WirePlumber, the ALSA processes and the desktop keep their system libraries.
Omitting the options keeps the original system runtime.

Use an absolute, trusted install prefix. The tested layout puts
`bin/pipewire`, `lib/libpipewire-0.3.so.0`, `lib/libjack.so.0`,
`lib/pipewire-0.3/` and `lib/spa-0.2/` in one tree. The server also
accepts a single lib64 or multiarch library directory. Use that directory
in place of `$PREFIX/lib` below. The private library directory is used
for loading executable code. Keep unrelated libraries out of it.

For example, from a clean [PipeWire 1.4.9 source tree](https://gitlab.freedesktop.org/pipewire/pipewire/-/tree/1.4.9),
build into a fresh user directory with Meson and Ninja. No service changes
or root access are needed. This minimal build disables D-Bus, so the
private JACK library cannot request realtime priority through RTKit.

```sh
PREFIX="$HOME/.local/opt/pipewire-1.4.9"
meson setup build-stereo --prefix="$PREFIX" --libdir=lib --buildtype=release \
  --wrap-mode=nodownload -Dauto_features=disabled -Dsession-managers=[] \
  -Dtests=disabled -Dexamples=disabled -Ddbus=disabled -Dflatpak=disabled \
  -Dpipewire-jack=enabled -Dlibjack-path=lib -Djack-devel=true \
  -Dpipewire-v4l2=disabled -Dvideoconvert=disabled -Dvideotestsrc=disabled \
  -Daudiotestsrc=disabled -Dcontrol=disabled
meson compile -C build-stereo
meson install -C build-stereo
```

Back in open-apollo, exercise the configuration without a device first.
The host still needs the build and test dependencies above, `pw-dump`
and the Ardour tools described below. Keep the JACK headers installed.
The test interrupts a disposable JACK client inside a callback and checks
every stereo frame from a second client. It then records and replays
through the Ardour master, including a muted pass. Separate qualification
on simulated devices exercised Firefox over Pulse and 600 JACK link
changes under normal and paired capture wakeups.

```sh
python3 mixer-engine/tests/audio/ardour.py "$PREFIX/lib" --pipewire-prefix "$PREFIX"
```

For an attended H5 check with a prepared card, use
`--stereo-session N --stereo-pipewire-prefix "$PREFIX"` on the daemon.
It checks asynchronous endpoints before opening either PCM. Use the
normal Firefox command. For Ardour 9.8, use a separate fixed-rate
profile. It disables the I/O resampler and vari-speed. An earlier
measurement on Ardour 8.4 found 12 unwanted frames before playback
with the resampler enabled on an asynchronous JACK connection from
track to master. The fixed-rate profile removed those frames while
keeping the master bus. Keep both engine and session at 48 kHz.

Set up the profile once with Ardour closed. Run from the repository root.
Use a new directory so that your normal preferences stay unchanged.

```sh
profile="${XDG_CONFIG_HOME:-$HOME/.config}/open-apollo"
mkdir -p "$profile" &&
  mkdir "$profile/ardour9" &&
  mkdir "$profile/ardour9/scripts" &&
  cp mixer-engine/ardour/fixed-rate.xml "$profile/ardour9/config" &&
  cp mixer-engine/ardour/open_apollo_stereo.lua "$profile/ardour9/scripts/"
```

For each launch, use the same profile and JACK library. Omit `pw-jack`.
**Always pass `--jack-libdir` for JACK clients on this profile.** Without
it a client can use the system JACK library, run synchronously and stall
audio on exit.

```sh
XDG_CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}/open-apollo" \
  python3 tools/oa-daemon-client.py audio --jack-libdir "$PREFIX/lib" "$DIR" ardour
```

In **Preferences → Signal Flow**, verify **I/O Resampler (vari-speed)
quality → Off (no vari-speed)**. Restart the audio engine if you
changed it. Follow the New Session steps below.

## Make both channels available in Sound Settings

For everyday use the [installed Console](../console-rs/README.md#desktop-audio-on-linux)
connects the bridge to the desktop server. The public source and sink
provide independent OS routing, mute and volume. Two internal streams
start on silence with automatic routing disabled. The owner checks the
hardware, the stream identities and four active stereo links before
opening the audio gate. On shutdown it closes the gate first, then stops
the bridge and removes unused endpoints. Clients still attached to an
endpoint keep a silent route. This protects a recording from switching
to another microphone. Other devices keep their own mute and volume.

The [hardware results](#installed-desktop) cover playback, monitoring
and recording. The following timing tests used simulated PCMs and real
PipeWire and Ardour processes. At 48 kHz on PipeWire 1.0.5, a JACK echo took
about 100 ms from LINE to MON. This is still audible when monitoring
vocals. JACK reported 56 ms on capture and 45 ms on playback.
Two Ardour 8.4 checks with **In** selected included an armed recording.
Nine markers per run passed from simulated inputs through the track
to MON in 104–107 ms. One run exercised the driver's PCM callbacks with
a simulated DMA ring. The tests omit converter, DSP and plug-in delay. See
[the latency tests](#build-and-test-without-hardware).

The two internal streams share a timer created for the life of the
bridge. It lets the virtual sink forward MON in the same graph cycle
without changing routes or server settings. The devices share scheduling
when an app connects both Apollo and another sound card. That card may
follow the timer and resample its audio.

Ardour can request JACK freewheel to finish encoding a real-time export.
The bridge timer has priority 18000, below the stock PipeWire 1.0.5
Freewheel-Driver at 19000. The stock Dummy-Driver at 20000 would prevent
the switch. During freewheel the PCM clock keeps running, MON plays
silence and the desktop LINE source delivers silence. The bridge discards
audio from the pause and refills its queues when real time resumes. It
silences the first MON blocks to clear any delayed offline samples and
resampler tail (about 43 ms at 1,024 frames). If either stream fails
to resume within half a second, the bridge stops with an error.
Leave the routes connected. Pause other players before export because
apps sharing the graph can advance during the silence. Avoid recording
another take until audio returns. On PipeWire 1.0.5 the first freewheel cycle can take about
10 seconds to arrive. Use real-time export for hardware inserts.

Leave Ardour at the negotiated buffer size. A forced buffer change
can suspend the entire graph and interrupt an active take. PipeWire
1.0.5 can also miss cycles at small buffer sizes under ordinary scheduling
without reporting an xrun. Use the recorded signal to check continuity.

The separate attended desktop command below publishes the running private session as
**Apollo Twin MkII MON L/R** for output and **Apollo Twin MkII LINE 1/2**
for input. The distinct names allow JACK applications to save and reopen
routes without a transient PipeWire node number. Desktop apps
use their existing profiles. Leave the raw ALSA card isolated.
This uses two local PipeWire [Pulse tunnels](https://pipewire.pages.freedesktop.org/pipewire/page_module_pulse_tunnel.html)
over the session's Unix socket. It requires `pw-cli`, `pw-dump`,
`pw-metadata`, `pactl` with JSON support, and
`libpipewire-module-pulse-tunnel` on the desktop. It installs no service
or configuration files. The extra clock conversion and buffering favor
music playback over latency-sensitive tracking.

Desktop launchers can call `oa_desktop.Desktop().preflight()` before
starting the driver. This reads the local server without moving streams
or changing any default. It requires idle audio, unique device names
within each direction and no existing Apollo tunnels. Publication repeats
the check on a fresh snapshot. The current system defaults can be any
local devices.

The CLI restores the previous configured devices on exit. A desktop
supervisor can set `Desktop.keep_defaults = True` after confirming both
selections. A clean disconnect then leaves the user's choices in
WirePlumber. If those names remain preferred, they can be selected again
when the nodes return. Apps using the default input can then follow LINE
without another visit to Sound Settings. This never forces a default, moves a pinned stream
or changes the fallback mute checks. A failed startup or an unclean
session still attempts to restore the previous preferences.

1. Prepare the private session as above with a padded recorder on
   MON L/R. Keep speakers and headphones disconnected. Pause playback
   and stop recording on the desktop.
2. Set `DIR` to the private directory printed by the daemon. In a second
   terminal run `python3 tools/oa-daemon-client.py desktop "$DIR"`.
3. In Sound Settings select the Apollo **MON L/R** output and **LINE 1/2**
   input. Use applications normally. The volume keys change the desktop
   level. They do not operate the physical MON knob. Selecting the input
   makes both LINE channels available to desktop recording apps.
4. To finish, pause media, stop recording, save and quit Ardour, close
   Sound Settings and mute MON at minimum. Stop the desktop command with Ctrl+C before stopping
   the daemon. Check the original devices in Settings.

The command temporarily mutes existing alternative outputs and inputs
before publishing either node. Keep device connections and profiles
unchanged. If a stream is still active, the backend is lost, or an old
device changed, a fallback can remain muted. Pause media and check
the route and volume before unmuting it. A desktop restart or a new
device can bypass these software mutes.

## Use the existing apps

For an attended test on an already prepared card, replace `N` with its
ALSA card number and leave the daemon in the foreground.

```sh
python3 mixer-engine/ua_mixer_daemon.py --stereo-session N
```

In another terminal, set `DIR` to the private directory printed when
both streams are running. Check the two inputs and MON with either client.

```sh
python3 tools/oa-daemon-client.py panel --observer --meters --watch
uaconsole --panel
```

The CLI labels MON left and right separately. Each input has one meter
and its own monitor state. A question mark means the switch state is
unknown. The HP row reports its hardware level. The panel has no HP
signal meter.

For a long session, add `--json --initial-only` to the watch command
to log one complete snapshot. The client continues checking for a
stopped heartbeat, a restart or a disconnection and exits with an
error if any of these occur.

After the ready message, with only the padded H5 connected to MON L/R,
select MONITOR and check mute separately. Raise the level slowly
while muted. Stay at or below −22 dB (raw 148) and check the readback
before unmuting. Watch both H5 inputs. Mute and stop if a level or a
route is unexpected. The daemon stops on a reading above this ceiling.
It cannot limit a physical knob movement or mute the device on failure.
This mode leaves hardware controls read-only.
[Supervised monitor changes](PANEL-MONITOR.md) use a separate driver
gate and independent analog verification.

### Ardour

The desktop and private stereo graph publish
[JACK pretty names](https://jackaudio.org/api/group__Metadata.html)
when PipeWire provides a writable default metadata store and
`pw-metadata`. Existing names take priority. Saved connections stay
the same, including when a preamp switches to MIC.

| Display name | JACK connection saved by Ardour |
| --- | --- |
| Apollo Input 1 | `Apollo Twin MkII LINE 1/2:capture_FL` |
| Apollo Input 2 | `Apollo Twin MkII LINE 1/2:capture_FR` |
| Apollo MON L | `Apollo Twin MkII MON L/R:playback_FL` |
| Apollo MON R | `Apollo Twin MkII MON L/R:playback_FR` |

Some clients display only the connection name. Ardour 9.8's
[short selectors](https://github.com/Ardour/ardour/blob/9.8/gtk2_ardour/io_button.cc#L276-L421)
can show just the JACK client name for a virtual device. For individual
channel labels, create mono user bundles in the session's Bundle Manager.
Use the display names above. Each Apollo capture port belongs in an
**output** bundle because it sends audio to a track. Each MON port
belongs in an **input** bundle because it receives playback. Add stereo
bundles for paired connections as needed. Bundles preserve existing
patches. The stereo Lua template does not create them.

Selecting the Twin in the OS sets the desktop defaults. A blank
[Ardour 9.8 session](https://github.com/Ardour/ardour/blob/9.8/libs/ardour/session.cc#L1105-L1143)
can auto-connect to the first physical JACK ports, often the internal
sound card. The Apollo bridge exposes virtual ports. Check the actual
ports in the routing grid, including the Monitor section if enabled.

The optional **Open Apollo stereo** template creates one unarmed stereo
track in a new 48 kHz Ardour session. It connects LINE 1/2 to the track,
the track to the stereo master, and the master to MON L/R.
It requires a stereo master without Ardour's optional monitor section,
so the template cannot bypass that section's mute and dim controls.
It replaces the new track and master output auto-connections. It leaves
other sessions and global monitoring preferences alone.

For recording without software monitoring, select **Preferences →
Monitoring → Record monitoring handled by → Audio Hardware**. With the
session on Auto and normal layered recording, the template leaves both
**In** and **Disk** unselected. Ardour silences the track during capture
and replays it from disk. The template chooses this once, at creation.
Select **Disk** before switching to software monitoring or moving the
session to another computer if you want to keep live input out of MON.
Changing this preference can enable a live path on tracks set to Auto.
This setting leaves the Apollo's own input sends alone.

With software monitoring configured, forced session monitoring or
sound-on-sound recording, the template requests **Disk** to avoid a second
copy of the live input. In Ardour 8.4 with **Disk** forced we sometimes
measured a fragment of the new take at Stop in a simulated session. Use the
Audio Hardware and Auto combination above for a silent recording pass.

For direct tracking on the tested Twin MkII DUO, leave Ardour on Audio
Hardware and Auto. With the speakers off, mute MON and start HP low.
In Console, unmute the mic strip and enable **Input monitoring** there.
Adjust HP to taste. This path also works with Ardour closed. Turn off
the send before unmuting MON to keep the live mic out of the speakers.

To hear the live track through Ardour on headphones, first mute the
Twin's physical MON and start HP low. Turn off both Console **Input
monitoring** sends and select **In** alone on the track. This also
works with transport stopped. Allow for the [measured software
delay](#make-both-channels-available-in-sound-settings) of about 100 ms.
Check the track and Master meters and leave both unmuted.
Turning up HP cannot restore a muted Ardour Master or OS
output. The track still feeds Master, so unmuting MON can put the live
mic on the speakers. Return the track to its previous [monitoring
mode](https://manual.ardour.org/appendix/monitor-modes/) before
listening to the take.

Ardour routes the metronome and audition preview separately from Master.
Before using either, check its destination in Ardour's routing grid.
Ardour 9.8 stores the [click connections](https://github.com/Ardour/ardour/blob/9.8/libs/ardour/session.cc#L1037-L1065)
in the user profile. With no saved connection available it tries the
first two physical outputs. Keep the Twin connected when opening the
session.

With the desktop devices selected and PipeWire providing the system JACK
library, use the normal Ardour icon. Close Ardour first and install
`mixer-engine/ardour/open_apollo_stereo.lua` in the normal Ardour 9
scripts directory (`~/.config/ardour9/scripts` by default). Choose **New
Session → Open Apollo stereo** and **JACK/Pipewire** at 48 kHz. For fixed-rate
work use **I/O Resampler (vari-speed) quality → Off** in Preferences.
Check the LINE 1-2 strip and master destinations before arming.
The desktop bridge converts between clocks. Use the private graph
for sample-exact checks.

For the private runtime use the profile and launch command above and
skip to **New Session**. For the system runtime, with Ardour 9 closed,
copy the template into its scripts directory.
Use the versioned directory for your installation.

```sh
scripts="${XDG_CONFIG_HOME:-$HOME/.config}/ardour9/scripts"
mkdir -p "$scripts"
cp -i mixer-engine/ardour/open_apollo_stereo.lua "$scripts/"
```

With PipeWire JACK installed, launch Ardour in the private session.
Use the name of the Ardour executable installed on your distribution.
If PipeWire already supplies the system JACK library, omit `pw-jack`.

```sh
python3 tools/oa-daemon-client.py audio "$DIR" pw-jack ardour
```

Choose **New Session → Open Apollo stereo** and select JACK. Check
that **In** is unselected on LINE 1-2 and that both channels are
connected before arming. Without the template, connect `oa_line` FL/FR
to the track inputs and the master L/R to `oa_monitor` FL/FR manually.
Check the actual links with
`python3 tools/oa-daemon-client.py audio "$DIR" pw-link -l`.

Arm LINE 1-2 and enable global record. Start transport, record a take,
then stop, disarm and save. Close Ardour and launch it again with the
same command. Reopen the session, return to the start and press Play.
Verify both MON outputs on the recorder.

To exercise the template without hardware, use the directory containing
PipeWire's `libjack.so.0` as `JACK_DIR`. The test uses `readelf` from
binutils to check the library's dependencies. It needs Ardour 9.8 with
its Lua command-line host (`ardour9-lua` or set `ARDOUR_LUA`). It records
a known stereo signal on simulated PCMs, reopens the project in another
process and matches the saved audio and the ten-channel playback stream.
The `--pipewire-prefix` variant also starts a simulated physical JACK
output. It checks that Master starts there, then routes exclusively to
MON L/R both after applying the template and after reopening the take.

```sh
python3 mixer-engine/tests/audio/ardour.py "$JACK_DIR"
```

### Firefox

An app that hands off to an existing desktop process or
runs in a sandbox can ignore the selected session. For a separate native
Firefox instance, create an empty profile directory, set `PROFILE` to its
absolute path and use

```sh
python3 tools/oa-daemon-client.py audio "$DIR" firefox --no-remote --profile "$PROFILE"
```

### Buffering and shutdown

The desktop bridge keeps the 8,192-frame hardware ring and starts playback
only after filling it with silence. It then drains the initial silence to
a running lead of 1,536 frames. Capture and playback transfer 256 frames
at a time using independent workers on the same hardware clock. The
bridge requests 1,024 frames from PipeWire. LINE keeps a full request
ready plus 1,536 frames for a delayed capture wake and paired periods.
MON can wait for new samples while the ALSA lead plays, so it keeps
only 512 frames in reserve. The bridge asks PipeWire's
resampler to track the difference between the desktop and hardware clocks.
It publishes separate capture and playback delays to JACK. These estimates
exclude the analog converters and DSP. The full round trip is still
audible when monitoring a microphone through software.

On a LINE underrun the bridge logs the requested and available frame
counts, plus the failed read and last capture handoff times in nanoseconds
on the boot clock. It stops without filling the missing samples.

The private graph uses 2,048-frame blocks at 48 kHz. The bridge fills the four
playback periods with silence at startup so playback can start without
waiting for capture. This adds one period (42.7 ms) compared with
prefilling three. Each capture period then drives one graph cycle.
The installed desktop owner uses mode 3 and `--desktop-unity`. The two
bridge workers check the same gain profile before exchanging samples.
Host playback passes at unity. The bounded and attended commands retain
their factor of 1/64 (about −36 dB). In both profiles all eight other
playback lanes remain zero. The gain applies only to host playback.
Audio capture runs continuously while the session is open. The daemon
stores no recording.

Close the apps, mute MON, turn it down and stop the daemon with Ctrl+C.
The session ends on a failed endpoint, a stalled audio clock, a transport
restart or stale panel data. A blocked application can stall the entire
graph and interrupt a take. The ALSA workers stop on transfer errors,
including an XRUN or suspend, without recovery or a second prepare.
On failure, mute MON, inspect the driver and confirm both PCMs are
closed before any separate strip teardown. The driver counts stops and
fallbacks since module load. A nonzero count or a dead IRQ blocks a new
session until the fault has been investigated and the driver reloaded.
If the device state is uncertain, leave cabling and power unchanged and
avoid forced removal.

On desktop playback failure, compare the worker's `oa_output pull` line
with the bridge's `Desktop pull` line. The times are monotonic nanoseconds.
`prev_write_ns` precedes the watermark wait. `writable` is ALSA's last
reported availability in frames or a negative wait error. The hardware
pointer can advance before the next write.

For a failed write, match `period` to `completed_periods`. Follow
`request_ns` → `received_ns` → `send_ns` → `reply_ns` → `submit_ns`
to separate the handoff from the ALSA call. A nonzero `empty_ns` marks
the first time the bridge lacked a block. Its wait includes scheduling
delay. A failed watermark sends no new request, so the bridge can still
show the preceding pull. The final `mono_ns` records when the worker
noticed the failure.
