# A private 48 kHz session for the Twin MkII DUO

This opt-in path gives selected applications two LINE inputs and MON L/R.
It keeps one duplex transport running across app starts, pauses, idle
periods and client sample rate changes. The existing daemon serves panel
readback to Console and the CLI at the same time. It leaves the desktop
PipeWire service, sound defaults and other Apollo models alone.

The software tests use clocked simulated PCMs. **Keep powered speakers
and headphones disconnected.** For a physical check, use only a padded
recorder on MON L/R, with monitoring and phantom off and no return cable.
The Apollo can mix live inputs into MON independently of host playback.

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
  [isolated duplex driver](../driver/TWIN-MKII-EXPERIMENTAL.md#duplex-mode)
  with both input strips live, `pcm_live_start=1` and
  `mkii_monitor_test=0`. Use the default hrtimer path (`period_irq=0`).
  Keep the raw card out of desktop discovery using
  `ACP_IGNORE=1` and `PULSE_IGNORE=1`. The desktop user needs authorized
  access to the prepared card's control and both PCM nodes. The session
  does not grant access, load modules, upload DSP code or change routing
  on the Apollo.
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
The unlink case plays a marker, waits for three seconds of silence and
removes both playback links individually while a recorder stays connected.
It requires continuous LINE data and silent output for two more ring lengths.
This case and the Ardour test below run the driver's extracted PCM callbacks
against simulated CPU and device buffers. Each helper has a separate image.
These tests can catch an empty playback ring even if the pointer has wrapped.
The driver host tests cover shared locking separately. Neither fixture runs
a kernel interrupt or accesses hardware. The unlink case needs `pw-dump`.

The same test runs from pytest when these dependencies are present.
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

The optional **Open Apollo stereo** template creates one unarmed stereo
track in a new 48 kHz Ardour session. It connects LINE 1/2 to the track,
the track to the stereo master, and the master to MON L/R. It selects
**Disk** monitoring to avoid playing a second copy of the live inputs.
It leaves other sessions and global monitoring preferences alone.

With Ardour 8 closed, copy the template into its scripts directory.
Use the versioned directory for your installation.

```sh
scripts="${XDG_CONFIG_HOME:-$HOME/.config}/ardour8/scripts"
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
that the LINE 1-2 strip shows **Disk** and that both channels are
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
binutils to check the library's dependencies. It needs Ardour 8 with
its Lua command-line host (`ardour8-lua` or set `ARDOUR_LUA`). It records
a known stereo signal on simulated PCMs, reopens the project in another
process and matches the saved audio and the ten-channel playback stream.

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

The graph uses 2,048-frame blocks at 48 kHz. Three silent periods give
playback a head start while capture supplies the fourth period and then
clocks the graph. This buffering adds latency. A full-scale app signal is
attenuated by a factor of 64 before MON playback. All eight other playback
lanes remain zero. This limit applies only to samples sent from the host.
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
