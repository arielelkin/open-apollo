# Twin MkII DUO playback and recording · Beta

The opt-in `mkii_duplex=1` mode supports simultaneous 48 kHz ALSA
playback and LINE recording over native Thunderbolt 2. It requires a
cold start and DSP setup. The [desktop service](twin-service/README.md)
can manage this sequence. See [duplex mode](#duplex-mode)
for channel counts and hardware results.

## Direct monitoring

After successful strip setup, the Twin MkII DUO defaults to **direct
monitoring off**. The driver sends zero control-room weights for both sides
of each analog input. It leaves the host recording channels and DAW
playback route in place. During duplex the existing `mkii_monitor_test`
gate accepts one analog input at a time before any MON level step.
The separate [runtime controls](#runtime-controls) interface can change
the same two sends throughout a session.
Each input has its own centered send. The attended test changes sends
at muted minimum with a padded recorder as the only load. Disable both sends
before stopping either stream during a normal session.
If a change fails, a send may still be active. Keep MON muted, close
both streams, and check driver state before teardown. Never retry
an unconfirmed command or force removal.
Keep the analog outputs muted and speakers off during startup and
teardown. A strip may start passing audio before both weights are set.

The driver's `direct monitor` field identifies the complete setting in one
snapshot. `off` means neither input, `input1` or `input2` means only that
input, and `on` means both. It becomes known only after both DSP command rings
drain and the complete strip pass goes live. Older drivers and stale
or incomplete sessions cannot confirm it. This status does not measure
the analog outputs or include software monitoring in a DAW.

In an [attended 48 kHz test](../mixer-engine/PANEL-AUDIO.md#what-ran-on-hardware),
Console enabled inputs 1 then 2 and the CLI disabled them in the same
order. Driver readback confirmed `off` → `input1` → `on` → `input2` → `off`.
A Zoom H5 measured quiet MON outputs during LINE recording with both
sends off and the combined mix with both on. MON stayed muted in the
two single-input states during that test. A later H5 recording matched
each LINE input alone and the combined mix on MON L/R.

## Single-capture test

On a MacBookPro11,3 running Ubuntu 24.04.5, kernel 7.0.0-56-generic,
firmware 0x090f8d84, the DUO accepted five locally supplied Mic Input
Strip modules on DSP 1. The cold boot words were 0x00001c03 and
0x00000003. The first run verified start and manual teardown with all
analog cables removed. In a separate cold run with two rear LINE inputs,
ALSA captured 288000 frames at 48 kHz, S32_LE, 16 channels in S/PDIF
mode. Each Mac headphone channel supplied a different sine wave.

| ALSA channel (zero-based) | Input gain | 997 Hz | 1499 Hz |
| --- | ---: | ---: | ---: |
| 0, LINE 1 | 40 dB | -25.3 dBFS | -106.7 dBFS |
| 1, LINE 2 | 42 dB | -118.6 dBFS | -23.1 dBFS |

Levels are single-frequency estimates over the middle second. DMA slots
0, 1, 26 and 27 carried nonzero samples. Both internal monitor returns
contained both input tones. Avoid analog output-to-input loops because of
the feedback risk. The same source reached the front-panel meters in an
earlier warm run without strips, but only the internal playback reference
appeared in DMA then. The cold and warm runs differ in more than one
setting, so the comparison does not isolate a single causal change.

The capture test recorded no xrun, AX fault, PCIe error or timer fallback.
Both runs verified consumption of two stops and five releases before
unloading. No proprietary modules, captures or machine-specific launcher
are included. The test requires an explicit PCI address, a privileged
manual gate with five matching digests and a separate stop request.
The optional `mkii_capture_once` parameter allows one privileged recording
in this mode. Playback clients, mixer controls and general device ioctls
remain blocked. Testing covered one firmware revision and sample rate on a
direct Thunderbolt 2 connection.

## Interface and limits

The diagnostic was run with the endpoint isolated from desktop clients.
The administrator selected its complete PCI address with
`mkii_test_bdf`. The driver checks the device type, public type,
subsystem, DSP count, FPGA revision and firmware release. After a cold
start, the host must own both DSPs. Do not force ownership or reuse warm
boot words. A DSP or PCIe fault can hang the computer. Do not use this
experiment as a boot-time service.

The validated recipe uses DSP 1, two analog inputs, mask 3, no virtual
strips, SDK form 1, parameter layout 1, steps 0 and route 0x1ffff.
Phantom resync, the legacy mixer firmware stage, additional plug-ins and
warm DMA reset were disabled. The test used the real 48 kHz rate
acknowledgment and descriptor mapping. It did not change firmware in
flash.

The root-only PCI device attribute `mkii_strips_start` accepts exactly
320 lowercase ASCII hex characters, with no separators or newline. These
are five independently verified SHA-256 digests in recipe order, module
IDs 0eb, 0da, 0a5, 0c2 and 12b. The kernel compares those digests with
the actual modules in the catalog. Matching digests confirm byte identity
with the administrator's reference. They do not authenticate the source.
A successful write schedules one pass. Check both `plugin_host` and
`dsp_state` for ownership, five successful replies, two live strips and
no errors before opening capture.

The single-capture gate checks LINE on both channels, 48V off, front Hi-Z
disconnected and a gain readback of 28–47 dB per channel. This range
describes the test setup only. ALSA requires a privileged client, 16
channels of S32_LE at 48 kHz, and an 8192-frame buffer. Only channels 0
and 1 are the unmixed LINE inputs. Keep speakers and headphones
disconnected during the experiment. The shared transport enables both
hardware directions even with only a capture client.

After all PCM handles close cleanly, the root-only `mkii_strips_stop`
attribute takes the four bytes `stop` without a newline. Verify the DSP
consumed two stops and five releases, the command and response rings
drained and no transactions or memory allocations remain before unloading.
A failed health check is a reason to stop the experiment. Do not retry
automatically, force a driver unload or reset a stalled PCIe link.

If the Twin loses power while connected, PCI removal blocks register
access and discards the live strips, direct sends and pending teardown
acknowledgments. The session ends without a clean stop receipt. Open
ALSA clients must release their handles before removal completes. A
targeted module that already claimed a probe rejects a returning
device before enabling PCI or reading registers. A fresh load still
checks both cold boot words. This path has simulated coverage.

## Duplex mode

The separate `mkii_duplex=1` option lets ALSA applications open both
directions once the administrator has started the two input strips.
Leave `mkii_capture_once` off. The options are mutually exclusive.
The cold ownership, explicit device selection, firmware checks and
manual strip lifecycle above still apply. Device-node permissions
determine which clients can open the PCM. No general control ioctl or
mixer write access is enabled by this option.

| ALSA hw PCM | Format | Channels | First stereo pair |
| --- | --- | ---: | --- |
| Playback | 48000 Hz S32_LE | 10 | MON L/R |
| Capture | 48000 Hz S32_LE | 16 | LINE 1/2 |

Both use the same 8192-frame ring length. LINE selection, phantom off,
and the front Hi-Z jack disconnected are required. The gain window
used by the single-capture diagnostic does not constrain duplex clients.
Only the first prepare starts the transport. Joining a running stream
checks the clock, descriptors, DSPs, DMA enables and AX control state.
Playback release clears the output ring. The last close stops the
transport and both PCM handles must close before strip teardown.
A failed prepare, including an unreadable FPGA revision, blocks both
directions from preparing or starting again on this probe. This keeps
staged audio from a previous prepare off the device. A busy return
during resume or an exclusive DMA test is transient.

On a prepared DUO, the [private stereo session](../mixer-engine/PANEL-AUDIO.md)
lets the existing daemon and CLI share one duplex transport across
selected PipeWire, PulseAudio and JACK clients. Its software tests run
without an Apollo. The hardware results below used separate test tools.

### Native Thunderbolt 2 duplex results

On the Twin MkII DUO, two 20-second ALSA runs shared one cold strip
setup. Capture opened first in one run and playback opened first in
the other. Each second stream ran for 16 seconds and closed before
the first. Both runs completed with fatal xrun handling enabled.
AX_CONTROL read 0x1f on join with DMA_CTRL at 7. The transport
generation advanced once per run.

The Mac headphone output fed 997 and 1499 Hz into the two LINE inputs.
Separate 613 and 863 Hz playback tones returned on the internal MON
pair at -36 dBFS. In seven one-second windows per run, each wanted
tone exceeded the opposite tone by over 30 dB and varied by less than
1 dB. The playback tones fell below -75 dBFS in the final capture
second after playback closed. Physical outputs were disconnected.
The DSP consumed two stops and five releases before driver removal.

A second cold start repeated both orders with 120-second runs and
116 seconds of overlap per run. Both ALSA clients completed with
fatal xrun handling enabled. The two recordings contained 11,328,000
frames total. Both period counters advanced at all 37 three-second
checks per run, with zero timer fallbacks. Each run included 12 seconds
of external LINE tones. The internal playback returns measured -36.0
to -35.9 dBFS across 111 one-second windows per run. The same separation,
clipping, playback tail and DSP teardown checks passed.

### Extended playback and physical outputs

A later build with staged playback (driver revision `dbfec68`) ran on the
same DUO and MacBookPro11,3, Ubuntu 24.04.5, kernel `7.0.0-56-generic`,
firmware `0x090f8d84`. The two strips used locally extracted UAD 12.0.0
modules. Capture opened first and ran for 1,210 seconds. Playback sent
a four-second stereo phrase 300 times between two one-second pads of
silence. Both ALSA clients completed with fatal xrun handling enabled.
The transport generation stayed at one, with 28,360 capture and 28,173
playback timer callbacks and no fallbacks. DSP stop, release and normal
driver removal completed. The long run checked the monitor return.
LINE content was checked separately in shorter recordings.

| Measurement | Result |
| --- | --- |
| Internal MON return, ALSA capture channels 2 and 3 | L minus R matched the source difference exactly over 57,600,000 frames at one fixed offset. An identical error on both channels would cancel. |
| Physical MONITOR L/R into a Zoom H5 | Both channels matched all 300 stereo envelopes. The highest recorded sample was −51.66 dBFS. |
| H5 timing against the source | All 9,600 selected 100 ms windows matched the designated reference channel. The check excluded 2,400 quiet windows. Relative drift was about 50 ppm. |
| H5 idle peaks | Below −68 dBFS on both channels during the measured startup and shutdown windows. |

The H5 recorded before driver insertion through three seconds after
removal. The idle windows ran from the beginning of that recording to
just before playback opened, and from after playback closed to the end.
The H5 pads and gain settings were the same for the long run and mute
test. These checks exclude power cycling and injected faults.

A shorter attempt ended when the H5 timing estimate shifted by about 32
samples over 0.4 seconds. The internal difference still matched through
the event. The cause remains unknown. In the complete run, 65 successive
timing estimates differed by more than four samples, with a maximum
change of six. The H5 and interface ran on separate clocks.

Separate physical tests measured about 11 dB of attenuation on both
outputs when turning down MON. With the knob held at raw 148, pressing
MUTE changed the decoded mute flag from 0 to 1 and reduced H5 peaks
below −82 dBFS. On unmute the flag returned to 0. Both pilot levels returned
within 0.01 dB of their original values on unmute. The H5 inputs had
their 20 dB pads engaged. These are recorder measurements only. They
establish neither absolute connector voltage nor protection against
fault transients.

The [supervised monitor check](#attended-monitor-check-during-duplex)
also passed on this Twin MkII DUO at 48 kHz. This check and the application
test below used driver revision `9f46a50`, Ubuntu kernel `7.0.0-56-generic`
and device firmware 9.15.36228. During a continuous stereo pilot, the
existing CLI lowered MON by 6 dB and muted it. Console in `--panel` mode
with its test driver (`--drive`) unmuted MON and restored the level. Both
clients used the shared mixer daemon. The driver reported four attempts,
four publications and four verified readbacks.

The H5 input gains were set to 4 for input 1 and about 3.7 for input 2.
Both 20 dB pads were engaged. The gain settings differ between channels.
Pilot levels are median amplitudes at each channel's test frequency.
The mute column gives the highest sample peak during the stable mute
interval. All levels are in dBFS and changes in dB.

| Padded H5 input | Initial | Change | Mute peak | After unmute | Restored |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1, MON L | −51.14 | −5.89 | −85.03 | −57.03 | −51.13 |
| 2, MON R | −52.93 | −5.92 | −82.04 | −58.85 | −52.93 |

This covers the four transitions between −22 dB, −28 dB and mute in
the order tested. The temperature guard stopped the subsequent browser
startup before its first PCM stream. The operator muted MON and turned it
down, and the driver unloaded cleanly.

An earlier warm test used a temporary PipeWire bridge with 30 dB of
digital attenuation. A Zoom H5 received browser audio on MONITOR L/R.
A listener heard quiet audio through headphones on a separate pass with
MON muted. Firefox followed the temporary stereo sink selected in Ubuntu
Sound settings. These were 30-second trials. A longer desktop attempt
stopped at the laptop's temperature limit. In a later desktop session
a listener identified left, right and both on headphones and heard
simultaneous playback while a recorder showed the stereo pattern on MON.
Headphone crosstalk and LINE OUT 3/4 were not measured.

A separate 20-second analog take sent music from the Mac headphone
output to both rear LINE inputs. After driver removal, Ardour 8 recorded
the captured pair via a private PipeWire graph. All 960,000 stereo frames
matched at 24-bit precision on replay and again after reopening the saved
session.

### Firefox and Ardour on native Thunderbolt 2

This earlier relay test on the MacBookPro11,3 predates the
[shared mixer and direct monitoring run](../mixer-engine/PANEL-AUDIO.md#what-ran-on-hardware).
It used the same Twin MkII DUO at 48 kHz. A test relay connected each application's private PipeWire graph
to ALSA. It sent audio only on MON L/R with a peak limit of 1/64 of full
scale. The H5 recorded both analog outputs with the same 20 dB pads and
gain settings as the software monitor check. Software control of MON was
disabled for this run. The operator selected MON and set the level to
−22 dB. The H5 recording restarted after the initial driver probe and
covered DSP activation through normal driver removal. There was a gap
before activation. The higher of the two H5 peaks was −68.93 dBFS in the
new recording before browser startup and −82.42 dBFS from final mute
at minimum through the end of the recording.

* Headless Firefox played a generated stereo phrase with two pauses.
  At the relay input before attenuation, both pauses were digitally silent
  and all three playing intervals matched the original at 16-bit precision.
  The browser repeated 128 frames on the first resume and skipped 128 on
  the second, about 2.67 ms each.
* Ardour 8, driven by its command-line Lua interface, recorded a stereo
  track live from rear LINE 1/2. The Mac headphone output supplied a
  musical phrase to both inputs. Ardour saved
  the session and exited. A new process opened the saved session and
  replayed the take through the Twin. All 960,000 stereo frames from the
  20-second capture matched the saved channels and replay at 24-bit
  precision before output attenuation.
* For each application the internal MON left-minus-right signal matched
  the attenuated send exactly over 24 seconds, including silence. This
  comparison would miss an identical error on both channels. After
  tracking clock drift, each H5 channel correlated with its own reference
  in windows with sufficient signal. Quiet windows were excluded from
  that correlation. The driver reported no transport fallbacks, dead
  interrupts or XRUN stops.

The private supervisor and relay for these hardware tests are outside
this repository. These tests did not exercise the Ardour GUI, desktop
device switching, interactive low-latency monitoring or suspend and
resume. Keep speakers and headphones disconnected for these tests.
The [installed desktop results](../mixer-engine/PANEL-AUDIO.md#installed-desktop)
cover a later build with the ordinary Ardour GUI and OS audio devices.

## Software qualification

Run these commands from the repository root with the Twin disconnected or
off. The first two need a C compiler and Python 3, with pytest for the first.
They compile the PCM callbacks in userspace and never load a module.

```sh
python3 -m pytest -q driver/tests
python3 driver/tests/test_twin_mkii_pcm.py
```

The direct invocation runs 180 simulated ten-second duplex cycles with
different start and stop orders. The fixture checks every slot of each
playback frame and compares LINE and monitor returns against distinct
known patterns across wraps. CPU and device ring images are separate.
The test supplies the measured descriptor map and models the return
signals. It uses the real copy, trigger, prepare wrapper, silence, DMA
range split and release code. The inner hardware prepare, timers, work
dispatch, ALSA and PCI access are stand-ins. Simulated time measures
frames processed, not real-time scheduling or analog latency.

For a real DAW round trip, use Ardour 8 with its Lua session executable,
PipeWire, its JACK implementation, the PipeWire command-line tools and
`readelf` from binutils to check the JACK library's dependencies.
Set `JACK_DIR` to the directory containing PipeWire's `libjack.so.0`.
The default Lua executable is `ardour8-lua`. Set `ARDOUR_LUA` to the
absolute path if your installation uses a different name or directory.
Run as an ordinary user on a little-endian host.

```sh
python3 driver/tests/ardour_roundtrip.py "$JACK_DIR"
```

A temporary, private PipeWire server has a dummy clock and no hardware
discovery. The test renders 20 seconds through the simulated driver and
feeds its first two captured channels to a stereo track. Ardour saves the
session and exits. After checking both recorded files, the test starts
a new Ardour process, reopens the session and captures the track output
on replay. Every sample must agree at the same stereo offset. Unexpected
audio before or after the take fails the test. The session and audio
are temporary. This exercises the application path without measuring
physical DMA timing or clock drift between devices.

### Firefox pause and resume

This Linux test needs a standalone Firefox executable, a C compiler,
Python 3, PipeWire with its Pulse protocol module, and the PipeWire CLI
tools. Use an ordinary user account. Replace the last argument with the
absolute path to Firefox.

```sh
systemd-run --user --pipe --collect --wait --working-directory="$PWD" \
  -p 'RestrictAddressFamilies=AF_UNIX AF_NETLINK' -p NoNewPrivileges=yes \
  -p SystemCallArchitectures=native \
  python3 -B driver/tests/firefox_roundtrip.py /opt/firefox/firefox
```

Firefox runs headless with a new profile and a generated stereo WAV.
The test refuses to start with internet sockets available. A private
PipeWire server links both browser channels to a virtual sink. The
page pauses the media element twice for two seconds and checks that
playback time stays still while the output clock keeps running.

The test checks every playing interval at the original 16-bit precision.
It requires digital silence in both pauses and reports any skipped or
repeated source frames at resume. The maximum accepted change is 128
frames at each resume, about 2.7 ms at 48 kHz. A mismatch within a
playing interval fails the test. The complete browser recording,
including silence, is attenuated and mapped to channels 1 and 2 of
the ten-channel PCM stream. The host fixture checks all 46 device slots
and verifies that STOP clears the ring. This test opens no Apollo device.

### Playback lifecycle

On the Twin MkII, STOP and SUSPEND block new playback writes and schedule
ring clearing outside the PCM spinlock. Capture can keep running. A
subsequent playback prepare waits for any running clear, cancels pending
work and clears again, including an abandoned prefill before START.
Only a successful prepare reopens writes. A failed copy clears its whole
requested playback span, including hidden channels, and preserves the
original error. Both prepare and playback release drain the worker before
clearing the ring.

The additional DMA clear on release is limited to the MkII. Other models
keep the upstream behavior of releasing the rate constraint without writing
to the ring. An earlier build also cleared their rings. No
other model was available to verify that change or to rule out repeating
audio there when capture continues after playback closes.

The checks establish silence after cleanup. A live device may consume
samples before a copy fault or while the worker waits for in-flight I/O.
The test does not guarantee immediate hardware mute. Before using a new
build, repeat the two open orders with independent recording of MON L/R
through startup, playback, idle and shutdown. Keep speakers disconnected
and inspect channel identity, peaks, dropouts, repeated tails and the
teardown receipt. The 20- and 120-second duplex results predate these changes.

### Inspecting the front panel from Linux

An already isolated DUO probe with the extended mixer readback can feed
the standard daemon in **read-only** mode. Replace 4 with the card index.
Keep the normal daemon stopped during a Twin MkII probe. Choose a free
loopback port, and run as a desktop user from the repository root.

```sh
python3 mixer-engine/ua_mixer_daemon.py --observe-panel 4 --port 14710
```

Connect from other terminals using the existing clients.

```sh
python3 tools/oa-daemon-client.py --port 14710 panel --observer --meters --watch
uaconsole --engine 127.0.0.1:14710 --live-meters
```

The observer requires two advancing snapshots for the same card and PCI
binding. It exits if the binding changes or updates stall. It never opens a
PCM stream or the driver control node, restores a mix or writes hardware.
The console needs its usual [resources](../console-rs/README.md).

The CLI meter view shows one lane per analog input and two for MON.
An asterisk marks the selected control. The bars span −60 to 0 dBFS.
The numerical level and peak use the daemon's meter scale. A missing
reading clears the bar, peak and clip display. Add `--json` to capture
the meter properties by path. Omit `--meters` for the full control list.

The observer publishes the headphone encoder position as a read-only
`CRMonitorLevel` on the headphone output. Console displays its converted
value beside the read-only notice. This is a knob setting, independent
of the MON signal meters. The probe has no headphone signal meter.

Both clients wait for an advancing heartbeat. After two seconds without
progress, Console marks the observer offline and clears the preamps and
meters. The CLI watch exits with an error. If a normal engine replaces
the observer, Console keeps writes disabled until explicitly enabled in
Settings. Verify which device is connected before enabling writes.

The panel view reports the two preamps, stored MIC phantom flags and raw
readback converted using the model taper. The CLI exposes the supported
paths with `--json`. A dark button in LINE mode does not establish that the
stored flag is off. Neither flag measures voltage at a connector.

An attended run on the MacBookPro11,3 tracked the physical CH1 encoder
from 39 to 38 and back to 39 dB through the shared daemon and CLI. CH2
stayed at 40 dB. The probe reported no control attempts or publications.
The monitor level read −96 dB with mute off. Minimum and mute are
separate states. No signal was played during this check.

The CLI marks the selected control with `SelectedOnFront`. It shows
headphone focus on the HP output and hides the duplicate CUE 1 alias.
Each input reports its own `Stereo` bit. When the front Hi-Z jack is
active it takes precedence over the stored MIC or LINE source in the
meter view. The panel view also includes talkback and ALT selection.
These last two mappings still need physical checks.

The four candidate digital lanes cover the analog inputs and MON pair.
The CLI marks missing data unavailable. A blank Console meter can also mean
no data. Other mixer controls may show template defaults. Meters and raw
levels cannot qualify a physical output. Close clients and stop the observer
before removal. A separate observer run does not qualify audio.

The MON fields expose the driver's raw word 2 interpretation. The physical
tests above corroborate mute at two levels and one 6 dB level change.
The complete level taper remains uncalibrated. An older build reports MON
unavailable. These values cannot establish speaker level or provide a
safety interlock. Twin MkII mode skips the general ALSA mixer. Phantom
is read-only in the observer. The [runtime controls](#runtime-controls)
and [attended sequence](#attended-monitor-check-during-duplex) are separate,
mutually exclusive options.

The binary can exercise both analog strips with a synthetic layout and
a mock daemon on loopback. Run from `console-rs` after building the debug
binary. This checks text, controls and write suppression without a GPU
or the installed artwork. It does not check the finished window.

```sh
python3 tools/drive/run.py tools/drive/scripts/twin-panel.txt --panel-fixture --uaconsole "$PWD/target/debug/uaconsole"
```

### Current limits on studio use

An early validation missed the LINE pilots. The temperature guard also
interrupted a playback-first round after the 54-second check. After
correcting the input wiring, both orders on the staged build (`dbfec68`)
passed 24-second runs with 20 seconds of overlap. One-second windows
confirmed the distinct 997 and 1499 Hz LINE inputs, internal MON pilots
and the external H5 signals in both orders. Only capture-first ran for
20 minutes. The [earlier timing shift](#extended-playback-and-physical-outputs)
remains unexplained. Keep powered monitors disconnected.

The host prefill test models an already running capture stream. In the
earlier build a prefilled frame reached the simulated device on three
successive laps before START. The duplex driver now stages prefill in
a separate host buffer. START schedules a worker to publish the buffer
under the DMA write lock. Until then further writes update the staged
copy. Reprepare discards old data. STOP cancels pending publication or
queues cleanup if publication already began. An already running transport
may advance during worker scheduling and the copy. The long run used
silent padding. Start latency, first-sample behavior without padding
and stop timing still need physical verification.

If a silence fill cannot acquire the DMA lock during Twin MkII
playback, the driver blocks new playback writes and schedules a full
clear. While playback is running the next playback pointer update
reports an XRUN to ALSA. A write can return EPIPE before that update.
An independent capture stream retains its normal pointer. ALSA can stop
linked streams as a group. End the test and inspect the failure.
The worker can finish a copy already in progress before clearing the ring.

### Runtime controls

The `mkii_controls` parameter defaults to zero. On an isolated DUO duplex
probe, modes 1–3 register one volatile ALSA CARD element named
`Twin MkII Panel Request`. The [daemon](../mixer-engine/PANEL-MONITOR.md#local-panel-controls)
locks it and submits one absolute target at a time. The driver validates
the operation, target, panel generation and deadline. It requires the
original 48 kHz transport and checks the panel again before publication.
An uncertain result after publication invalidates further writes.

#### Desktop session

Mode 3 uses the same element and acknowledgment path. MON and headphone
levels each accept 0–192 in half-dB steps. Volume, mute, DIM, MONO and
the two direct sends operate independently, including while MON is muted.
The panel selector determines which control the physical encoder changes.
For an unlinked LINE input the software can set gain from 10 to 65 dB,
low cut and polarity, unless a plug-in owns the preamp. Talkback, ALT
and headphone routing remain physical controls. [Manual phantom
power](#manual-mic-phantom-power) requires a separate opt-in.

The optional `mkii_preamp_edits` flag enables MIC gain, low cut and polarity
without granting PAD or source switching. It also enables LINK (operation 20)
for two unowned rear LINE inputs at matching gains from 10 to 65 dB. PAD,
low cut and polarity must match, both stored phantom flags must be clear,
and Hi-Z must be absent. The driver uses the shared preamp encoder for
both link bits. A linked pair offers unlink in place of separate preamp
edits. The two monitor sends remain independent.

One Twin MkII DUO confirmed LINE link and unlink at 37 dB on the bench and
22 dB in desktop mode. Linking can also move the physical input selector
to input 1. See the [service option](twin-service/README.md#optional-preamp-edits).

Stale requests rejected before publication require a new gesture.
For independent controls, verification follows the commanded field. Turning
an unrelated knob does not invalidate a matching write. The guarded relay
operations below require the whole panel to settle. Direct monitoring
still starts disabled and must be cleared before normal shutdown.
The desktop playback path uses unity gain. The attended levels below
describe earlier profiles and do not establish acoustic levels in mode 3.

#### MIC preamp controls

The optional `mkii_mic_gain` setting enables just gain on inputs already
set to MIC. It defaults to false. It uses operations 8 and 9 in mode 3,
with the same source, ownership, range, phantom and link checks as full
MIC control. The [desktop service](twin-service/README.md#optional-mic-gain)
can enable it independently of the cold clock option. This narrower
permission adds no source or relay operations.

On one Twin MkII DUO at 48 kHz over native Thunderbolt 2, the installed
Console changed MIC 1 from 38 to 37 dB with MON selected on the hardware.
The driver confirmed the gain code change, the second input and both
output levels stayed fixed, and the CLI showed 37 dB. Both monitor sends
were off. This checks control readback on MIC 1. MIC 2 and the gain change
in recorded audio remain unverified.

The standalone module option `mkii_mic_controls` defaults to false. It
extends gain, low cut and polarity to MIC and enables MIC PAD in mode 3.
It cannot change the source or switch phantom power. The addressed input
must remain on MIC at 10–65 dB with phantom off and no plug-in ownership.
Both link bits must be clear. A front jack overrides input 1 only.
Neither the encoder selector nor the other input's source affects these
edits. The combined profile below adds further conditions for PAD.

With all audio jacks empty, the CLI confirmed MIC 1 gain changes from
21 to 20 dB and back, low cut and polarity on and off. These tests checked
the panel state. They did not measure the effect on recorded audio.

Raising gain or releasing PAD can increase the level reaching headphones
even when MON is muted. Isolate the outputs and disable input monitoring
during validation. An unconfirmed write can block further software
controls, including mute.

#### Manual MIC phantom power

The default is read-only. The [service opt-in](twin-service/README.md#optional-manual-48v)
selects `mkii_manual_phantom=Y` only with the native 48 kHz desktop relay
and live input profiles. Operations 21 and 22 address MIC 1 and 2. They
use the shared `UA_PREAMP_PARAM_48V` encoder with a single absolute value
of 0 or 1. Neither the marker nor session startup requests a transition.
The Twin skips the automatic off/on sequence used on other models.

For either direction, require healthy duplex, muted MON at minimum, both
direct sends off, empty input chains, valid gains of 10–65 dB and two
unlinked rear inputs with no Hi-Z, custom or Unison ownership. Clear DIM,
MONO, ALT and talkback. The addressed input must be MIC. The peer may
already be powered. Valid HP levels and knob selection are independent.
While duplex stays healthy, a changed 48V flag alone does not disqualify
unrelated Virtual processing. The startup check still requires both flags off.

The command reserves the input routes through confirmation. Only the
addressed bit of status word 0 may change (bit 3 or 9). As with PAD, an
optional switching indication on that channel must clear before two
newer samples can confirm the requested state. A published but unconfirmed
change blocks further commands, **including software OFF**. Do not retry.
Assume power may be present and check the front panel. This path has
simulated command, race and readback coverage. Electrical output and relay
timing require separate hardware evidence.

#### MIC/LINE selection

The optional `mkii_source_switch` enables operations 16 and 17 in mode 3,
using the same single-bit source change as mode 2. The
[guarded service profile](twin-service/README.md#optional-guarded-preamp-relays)
combines it with `mkii_preamp_edits` and `mkii_mic_controls`, leaving
`mkii_mic_gain` off. With these settings both MIC/LINE and MIC PAD
(operations 18 and 19) require a native 48 kHz start and the checks below.
A successful idle clock conversion leaves these four operations disabled
for that session. The remaining preamp and output controls still work.

On an earlier driver a LINE to MIC request changed the panel without a
confirmed receipt. The first failing sample was unavailable. The driver
now tracks the relay transition and waits for settled readback.

On one DUO at native 48 kHz with all jacks empty, the CLI switched each
input from LINE to MIC, turned PAD on and off and returned to LINE.
Both gains were 22 dB. This used the existing driver with all three
permissions and a temporary owner.

On the same DUO, the installed guarded profile and Console repeated the
sequence on both inputs at 22 dB and linked and unlinked the LINE pair
four times. The CLI followed the panel changes. The driver verified all
16 commands with no invalid latch or stream error. The two monitor
outputs were connected to powered-off speakers, input jacks were empty,
both sends were off and both output levels stayed at minimum. This checks
control state. Rejection of unsafe states and the converted-session
exclusion have software coverage only.

The hardware checks above used MON selection. In the earlier combined desktop
profile, a single `relay_focus monitor input1 input2` row in `mixer_state`
indicates support for either PREAMP selection. The row describes the
profile. The clock and panel checks still determine availability.
The operation addresses the input named by the client. Leave the knob
and buttons untouched until confirmation.
Older drivers and the source-only and bench profiles require MON selection.
The `relay_focus` profile excludes HP selection.

On the same DUO at native 48 kHz, with all audio jacks empty and both
gains at 22 dB, the operator selected PREAMP 2 and used Console to
switch input 1 to MIC, engage PAD, disengage PAD and restore LINE.
With PREAMP 1 selected, the operator repeated the sequence on input 2.
All eight requests were published and verified. The CLI followed each
change. The selector and the other input stayed unchanged during each
edit. Both gains stayed at 22 dB. The driver reported no errors and
released the device on normal quit. This measured relay readback only.

The combined desktop profile now advertises `relay_mode parked_pair`.
After startup the selected encoder and HP level are independent of
MIC/LINE and MIC PAD. A MIC peer may stay on MIC. Select the input
strip directly in Console. The hardware selector follows the device
and has no verified software write. Only the earlier profiles require
HP at minimum and the other input on LINE for relay edits.

Mute MON at minimum. Both sends,
DIM, MONO, ALT, talkback, Hi-Z, link and both stored 48V flags must be
off. Both preamps must be free of custom or Unison ownership, with
gains from 10 to 47 dB. In mode 3 the driver rechecks these conditions on
every serviced sample and each time the request wakes, even if the
panel generation is unchanged. Ownership and direct routing are checked
from cached state. An unchanged original sample may lag DSP consumption. Two
newer samples must show the requested source or PAD with all other panel fields
unchanged except for valid HP level and encoder selection changes under
`parked_pair`. A missing confirmation after publication blocks further writes,
including an attempted return to the original source.

An active MON or REC chain stays loaded on a source edit when the
physical strip, tap receipts, epoch and old source binding agree. The
driver excludes conflicting physical insert edits through the relay
wait, leaving unrelated Virtual traffic free to run. After readback
it updates the binding without loading a new processor or changing
the recording tap. The desktop invalidates old editor gestures. No
physical panel change can silently rebind an old owner.

On one Twin MkII DUO at native 48 kHz, the installed CLI addressed both
inputs with PREAMP 1 selected. With both inputs on MIC, it switched
input 1 to LINE, then input 2. At matched LINE gains of 37 dB it linked
and unlinked the pair with empty slots. In a separate check, it loaded
one 1176LN Legacy in MON on input 1, set HP one step above minimum
(−95.5 dB) and kept it there through LINE → MIC, PAD on/off and MIC →
LINE. Both sends were off. The source binding followed both changes,
the MON tap and settings remained intact and there was no second DSP
admission. CLI relay writes with PREAMP 2 selected have software coverage
only. Audio continuity during relay movement, concurrent HP changes and
the equivalent REC sequence remain unverified.

The [analog measurements](twin-service/README.md#console-input-inserts)
cover preamp gain and PAD on MIC 1, low cut and polarity on LINE 1
and a separate monitored effects sequence.

On one DUO, physical MIC/LINE changes raised bit 12 (input 1) or 13
(input 2) of readback word 3 two samples before the source changed.
The bit cleared six samples after the change. Physical PAD changes on
MIC 1 showed the same sequence with four samples after the change.
The driver does not depend on these sample counts.

The driver refuses to begin a MIC/LINE or PAD edit with either input
still switching. After publication it can follow one such transition
across the change. No sample with the bit set counts as confirmation.
The normal deadline and two clear target samples still apply. The
standalone PAD permission retains its independent strip checks. In the
combined profile, PAD and MIC/LINE both require the complete panel to
match. The original state may lag consumption before either operation.
A pulse on the other input cannot extend that wait.

After a published mode 3 source or PAD change fails, `mixer_state` retains one
`source failure` or `pad failure` row until removal. It records the first
rejection, its generation, the host write sequence, input number, requested
LINE or PAD bit
and whether a sample had already matched the full target (`moved`).
`xor0`, `xor2`, `xor3` and `xor6` show which bits differed from the
pre-write panel words. A bad status has no new sample, so the row
describes the last cached page. `eligibility` also covers conditions
outside those words, including preamp ownership and the direct sends.
A nonzero `error` is the waiter's errno before the driver reports EIO.
The reason identifies the first observed rejection. For example,
`rate_ready` means the shared rate gate failed. `rate_info` means the
subsequent MkII comparison against `0x201` failed. `ax_unreadable`
denotes an all-ones AX read and `ax_control` a rejected AX state.
`transition` means the indication cleared before the source changed or
appeared after the target was already clear.
`fence` means the final post-snapshot check failed. It covers both
transport changes and stale samples. `waiter` can still cover other
failures, including a mailbox timeout. Recording the reason uses the
existing checks and cached panel words without another device read.

For a physical switch, mode 3 also reports `panel sample_ns` in
`mixer_state` after streaming starts. The timestamp uses CLOCK_BOOTTIME
in nanoseconds. Zero means the sample cannot authorize an edit. The
four hexadecimal words are the cached panel fields at indices 0, 2, 3
and 6 from that readback generation. Compare consecutive generations
to see which bits change with the source. Gaps can hide transient
states. Reading this row does not access the device or enable writes.
The separate `synch_in 2 meter` row reports the high half of cached
word 9. The Twin descriptor assigns this input to talkback. An active
meter alone cannot verify talkback routing or release.

#### Bounded and attended sessions

Mode 1 addresses controls directly with MON, HP or either preamp selected
on the panel. When output focus is unset, only input indices 0 and 1 are
recognized. Changing selection expires old requests. Wait for a software
change to be confirmed before switching the physical selector. If the
driver cannot verify a published change, it stops accepting writes.
An idle selection change alone preserves learned limits.

- MON level and mute start at muted minimum. Mode 1 allows unmuting at
  zero, then raising by up to 12 encoder steps per request through 148.
  While muted it can only restore a previously observed level or lower.
- DIM and MONO each use one masked bit. With both sends off and a
  stereo unmute observed at zero, either effect can be engaged alone at
  an unmuted level of 1–136. Clearing it requires a level at or below
  the last observed unaltered stereo level and at most 136. Lowering MON
  lowers this limit. At muted zero either bit can be cleared separately.
  Mute and attenuation remain available with either bit set.
- Turning either input send on or off requires muted minimum with DIM
  and MONO clear. In mode 1, enabling a send also requires HP at zero.
  Disabling one works at any valid HP level. Both sends default off.
  Neither changes LINE capture.
- Mode 1 can adjust HP1 with sends, DIM and MONO off.
  MON can be muted at zero, or playing at 1–136 within its restore
  limit after an observed stereo unmute at zero. Software can lower HP
  immediately. Once the driver observes HP at zero, turn the physical
  knob with HP selected to set an upper bound. Software can restore up
  to that bound, at most 148 and 12 steps up per request. A physical
  reduction lowers the bound even if a different control is now selected.
  Software attenuation to zero preserves the bound. MON level and mute
  changes through 136 also preserve it while HP stays fixed. At muted
  nonzero MON and unmuted zero the driver withholds the limit and
  refuses HP changes. Moving HP and MON in the same sample, setting
  MON above 136, enabling a send or effect, or losing eligibility or
  fresh readback clears the bound. The driver never changes focus or
  HP routing.
  Independent adjustment during playback has software coverage. First
  run the matching bench check with an independent recorder on MON.
  Then check both analog outputs with speakers disconnected and headphones
  off your ears before relying on the control.
- Mode 1 also permits LINE gain, low cut and polarity with MON muted
  at zero, HP at zero, both sends and effects off, and two unlinked
  LINE inputs at 10–47 dB without plug-in ownership. Each gain moves by
  1 dB at a time up to its observed physical setting. The two limits
  appear in `monitor line_ceiling` only when both outputs are parked.
  Software reductions and ordinary MON and HP volume changes preserve
  those limits. A physical gain change replaces just that channel's limit
  at the next parked reading. Active sends, effects, MON above 148, a
  failed transaction, lost input eligibility or stale readback clear
  both limits.
- Mode 2 adds recorder-only checks with MON focus. At muted minimum with
  both sends off it permits both effect bits, LINE gain, low cut and
  polarity. The recorder can prepare a level while muted. HP changes
  require no effects or sends and either parked MON or unmuted MON at
  exactly 136. Only HP at zero can be raised, to at most 12.
- Mode 2 operations 16–20 require MON muted at zero, HP at zero,
  no effects, sends, phantom, Hi-Z or plug-in ownership, and gains of
  10–47 dB. With one input on MIC and the other on LINE, only the MIC
  channel's pad, gain or return to LINE is available. The same conditions
  apply to MIC gain. Operations 8 and 9 use the existing 1 dB steps
  and the same 10–47 dB range. This bench mode's MIC gain has host tests only.
  LINK changes both bits together on a matched LINE pair. Only
  unlink is available while linked. Open, prepare and join always
  require unlinked LINE on both channels. A failed acknowledgement
  after publication can require manual restoration and driver recovery.

The [Twin MkII hardware manual, page 23](https://media.uaudio.com/support/manuals/hardware/Apollo%20Twin%20MkII%20Hardware%20Manual.pdf#page=23)
limits PAD to microphone inputs. The panel reports stored MIC settings
even on LINE. The driver rejects retired PAD operation numbers 10 and 11
and keeps subsequent operation numbers unchanged.

The hardware results under each mode apply to that mode and command path.

### Isolated one-shot monitor experiment

A separate engineering test can request a MON mute on
an isolated panel-only probe. The default driver never exposes this
attribute. The read-only module option `mkii_panel_test` requires the
existing cold DUO identity checks, `mkii_test_bdf`, mailbox mode and the
strip catalog configuration. It rejects both capture and duplex options.
In this mode there are no strip start/stop files and no general device
ioctls. The normal cold probe still initializes the device.

A single admin-only `mkii_panel_mute` request masks bit 16 of setting 2.
The supervised interface requires an absolute CLOCK_BOOTTIME deadline
no more than 15 seconds ahead, in nanoseconds. The old bare request is
rejected. The driver checks the deadline again under the mixer lock just
before flushing the request. Expiry cannot undo a published command.

The driver requires two advancing, stable snapshots with MON selected,
level at minimum and mute clear. DIM, MONO, ALT and talkback must be off.
Both inputs must be unlinked LINE at 28–47 dB with stored phantom flags
clear and Hi-Z disconnected. The mailbox must be idle. After publication,
the driver checks consumption of the request and its clearing pass before
comparing two newer readbacks. Hardware validation is pending.
No level write, phantom command or unmute is provided. A failed
verification after publication can leave mute engaged. Keep speakers
and headphones disconnected. A control readback at minimum cannot
establish analog attenuation. The shared observer cannot issue requests.

### Attended monitor check during duplex

The separate `mkii_monitor_test` option defaults to off. It requires the
isolated DUO duplex probe and mailbox mode. It rejects the panel-only
and single-capture options. This mode blocks general device ioctls and
leaves the normal ALSA mixer disabled. See the [H5 results](#extended-playback-and-physical-outputs)
and [daemon protocol](../mixer-engine/PANEL-MONITOR.md).
Keep speakers and headphones disconnected. Use independent measurement
on both MON outputs, with no route back into the Apollo.

The operator first establishes a working upper level with the physical
knob. The admin-only `mkii_monitor_step` file accepts four transitions in
order, once per probe. Its status counts attempts, publications and
verified readbacks separately.

| Action | Required MON state | Target MON state | Setting 2 mask |
| --- | --- | --- | --- |
| Lower level | 148, unmuted | 136, unmuted | 0xff |
| Mute | 136, unmuted | 136, muted | bit 16 |
| Unmute | 136, muted | 136, unmuted | bit 16 |
| Restore level | 136, unmuted | 148, unmuted | 0xff |

These are encoder positions. The panel displays −22 and −28 dB.
Measure attenuation and mute on the external recorder after each step.
The driver cannot see the analog outputs. It requires both PCM directions
running on one transport at 48 kHz, the LINE and front-panel checks above,
a fresh advancing readback and an idle mailbox. It checks for a stop or
clock change even when streaming has resumed. Each request carries an
absolute CLOCK_BOOTTIME deadline at most four seconds ahead. The driver
checks it after the last PCI read before publishing.

After publication, both the request and its clearing pass must drain.
Two further readbacks must agree on the new state. An interrupted or
failed transaction can leave the hardware changed. Stop the test on
any uncertainty. Do not retry or automatically restore a previous level.

## Optional DSP host on a cold DUO

These two independent profiles are under development. The normal desktop
service enables neither. Both require the pinned cold DUO above at 48 kHz,
a single privileged owner and no other device manager. See the
[hardware results](../mixer-engine/NATIVE-HOSTING.md#twin-mkii-duo-at-48-khz)
for the insert profile. The separate inventory-only profile has software
coverage. Leave speakers disconnected for validation.

* `mkii_inventory=1` permits one read of the board's license table before
  strip startup, with PCM and plug-in hosting disabled. The standard
  board query and catalog supply the names and states. Keep the answer in
  memory. Missing data means unknown.
* `mkii_insert_render_id` selects one licensed effect for the first mono
  input. This requires duplex, manual strip startup and `plugin_host=1`.
  Leave the preset plug-in chain, panel writes and monitor tests disabled.
  The caller stages a single complete chain on DSP 1, reads both record
  taps and requests START. CREATE asks the board for fresh authorization
  and rejects demo states. The default records the dry input. Only an
  explicit `mkii_insert_record=1` selects recording through the effect.
  Input sends remain off in this profile.

### Desktop Virtual 1 with dry inputs

The [optional desktop service](twin-service/README.md#optional-1176-for-daws)
adds `mkii_desktop_insert=1` to a Virtual 1 session with both analog
strips (`input_strips_mask=3`) and guarded hardware controls. The
driver checks native internal 48 kHz, the mixed strip placement and one
authorized insert on DSP 1. The [desktop trial](../vst3/README.md)
at `627c157` used 1176LN Legacy. With Console open, graphical Ardour 8.4
recorded a dry vocal. The trial checked bypass and compared wet real-time
exports before and after reopening the project. This evidence covers only
the 1176LN Legacy desktop profile.

The developer profile for mono Pultec EQP-1A Legacy requires both
`mkii_classic=10` and `mkii_insert_render_id=2067`. CREATE checks the
pinned mono recipe before asking the board for authorization. A refusal
consumes the cold probe. Only the four live read spans described below
and complete 28-word EQ updates are allowed during duplex streaming.
LF Boost, Low Freq and HF Boost share a sequence starting at 14 and
advancing by three per completed edit. Power stays on. Stopped edits
are rejected. This profile has only been checked offline.

One process holds both PCMs throughout calibration and playback. ALSA
playback channels 1 and 2 go to MON L/R. Channel 5 sends to Virtual 1
(DMA slot 20). Capture 5 carries the processed return (slot 18). The
record tap applies only to Virtual 1. Capture 1 and 2 remain dry and
both direct input sends stay disabled. The initial calibration is silent
on the stereo path. The insert owner stops after this PCM generation.

### Isolated Virtual 1 variant

The opt-in `mkii_insert_virtual=1` variant for the
[Linux VST3 transport](../vst3/README.md) requires
`mkii_insert_render_id=2054`, `mkii_insert_record=1`,
`input_strips_mask=0` and `input_strips_virtual=1`. All other insert
requirements still apply. The unit must already be on its internal
clock at 48 kHz at cold startup. Do not use `mkii_clock_48k` for this
profile. Even a verified clock change prevents Virtual strip startup.
The driver also accepts an explicit `mkii_insert_render_id=2067` for a
single mono Pultec EQP-1A Legacy. This path has only been checked offline.
Its wet response on Virtual 1 remains unverified.

The [48 kHz hardware results](../vst3/README.md#measured-on-one-twin-mkii-duo)
cover one authorized mono 1176LN Legacy per run across two fixed-preset
and two [live control sessions](../vst3/README.md#live-controls-in-ardour).

Keep MON muted at zero, headphones at zero,
talkback and ALT off, and physical outputs disconnected. The driver
checks cached panel settings at strip start, on PCM open and at insert
admission. Leave the panel untouched and stop streaming if it changes.
The driver cannot measure analog output levels.

The same five pinned modules back one plain Input Strip on DSP 1.
Only ALSA playback index 4 reaches DMA (Virtual 1, slot 20). Capture
retains all 16 mapped channels, including Virtual 1 at index 4 (slot 18)
and both monitor returns for leakage checks. Plain duplex is available
before CREATE and after confirmed DESTROY. Close both streams for the
entire authorization, staging and activation sequence.

GET_VERSION adds `UA_FEAT2_PLUGIN_VIRTUAL_INPUTS`. Stage a mono chain on
DSP input 24, read row 0 words 7 and 9 (Input Strip 0x83e and the selected
render ID), then verify the record taps at row 1 word 4 and row 6
word 4. START requires all four readbacks. DESTROY restores the retained
plain strip. Manual stop then retires one strip and five modules.

Read GET_PLUGIN_CAPS for currently available operations. Close both PCM
handles before loading, starting or destroying an insert. With both
streams running, the same owner may use SERVICE on this confirmed
1176LN Legacy instance. Send one complete 178-word native update with
32 unmasked commands, or issue one of the 13 coefficient reads or the
gain-reduction meter read (row 6, word 45, length 1). The driver checks
the exact private layout, command order, destinations and finite data.
It rejects partial updates and combined reads and writes. The owner
remains responsible for mapping controls to valid coefficient values.

For Pultec, the four live read spans are row 10 words 7–10, then row
13 words 7–22, 23–24 and 32. It has no meter. Power takes four unmasked
single-word writes to row 10 words 7–10, enclosing a complementary dry
and wet pair. EQ takes three unmasked writes to row 13 words 7, 8–24
and 32. Both use matching sequence words at the ends. Following factory
sequences 12 (EQ) and 13 (Power), the next update uses 14 and each
subsequent update advances by three across both banks. These write
rules also apply with both streams closed. Check all four spans before
editing and verify the updated bank afterwards.

The first admitted live SERVICE, including a read, binds the lease to
that transport even if publication then fails. Before that admission,
stopped edits remain available. Read the effect’s coefficient spans live and
confirm SERVICE alone (mask 8) before submitting an update.

If either PCM closes or the transport changes after live admission,
GET_PLUGIN_CAPS reports no operations while PCM is active and only
DESTROY (mask 4) once both handles close and the transport stops. A
late valid SERVICE on that lease returns `-EBUSY` without submitting a
DSP command, even for an otherwise valid stopped edit. Reopening PCM
returns `-EBUSY` and preparing again returns `-EIO`. DESTROY checks the
stopped hardware and restores the plain strip. A new CREATE in the same
epoch starts unbound. The fixed probe uses no live SERVICE and retains
both DESTROY and SERVICE (mask 12) after close.

The driver checks both PCM STARTs and rejects a STOP, transport change
or clock-lock transition between admission and publication of each live
request. Keep SERVICE off the audio callback because it waits
for DSP completion. On one Twin, both live sessions checked all five
settings with duplex PCM running before playback. During playback
the host automated only Output and read the meter. Transport rejection
paths have software coverage.
On any uncertain transaction, stop streaming and inspect the driver
state before further action.
