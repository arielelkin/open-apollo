# Observe the Twin MkII DUO front panel

Use the shared mixer daemon in read-only mode when the existing ALSA session
already supplies the Twin MkII DUO `mkii_duplex_bdf` profile. Leave that audio
session running. Use one mixer daemon for this device. If a mixer already
serves it, connect to that endpoint.

From the repository root, start the observer with the ALSA card number.
This example uses card 4. The mixer's tree always uses device index 0.

```sh
python3 mixer-engine/ua_mixer_daemon.py --observe-panel 4
```

Connect clients to the same loopback endpoint. The Python client needs
the explicit port because its default differs from the mixer's.

```sh
uaconsole --layout panel --engine 127.0.0.1:4710
uaconsole --layout console --engine 127.0.0.1:4710
python3 tools/oa-daemon-client.py --host 127.0.0.1 --port 4710 panel --meters --watch
```

The observer reads cached `mixer_state` samples. It opens no PCM or raw
device, restores no session and serves no helper, WebSocket or Bonjour
endpoint. It rejects edits, including session commands. Any local process
can read the loopback endpoint. An occupied port stops startup.

The listener waits for the readback generation to advance. The driver
must expose `panel sample_ns` from the preceding readback request. This
uses the boot clock, including time spent suspended. A newly drained
sample from an old request cannot establish a live connection. Each new
sample advances `/MeterPulse`. `PanelReadOnly` and `DeviceOnline` are booleans.
Only properties marked `panel_readback` describe physical observations or
their direct conversions. A null meter means unavailable. For example,
the packed words `0xf0000000` and `0xffffffff` can indicate unavailable
data. They also overlap possible high signal levels. Until that ambiguity
is resolved, the observer clears both lanes and their peak holds for those
words. A live panel doesn't establish whether audio is flowing.

For drivers with separate send revisions, the device's `DirectMonitor`
can report `off`, `input1`, `input2`, `both` or `unknown`. Each input reports
only `on`, `off` or `unknown`. Losing a confirmed route never implies a dry
or silent monitor path. A send change between panel samples updates those
properties without advancing `/MeterPulse` or extending control authority.

The local owner with `--engine-socket` can also report the desktop's
default input and output on its normal read-only tree. Both layouts and
the CLI read the same two properties. The loopback listener can read them
too. A passive observer without the local owner does not inspect PipeWire.
The owner queries its own desktop while clients subscribe. It never sets
the default or changes volume.

In the CLI's panel JSON, `desktop` contains `DefaultSink` and
`DefaultSource` paths under `/openapollo/pipewire`. A name confirms that
a named Apollo loopback is the current default and links to this card.
An empty string means unrelated or unavailable. A null value means a
poll is pending. These readings cannot verify individual channel order,
an application's choice of device, or whether samples reach the output.

If the card changes, a sample is invalid or its age reaches one second,
the daemon goes offline and exits. Check the original session and card
identity before starting another observation.

## Optional local MON mute

The [native one-way control](../driver/TWIN-MKII.md#optional-one-way-mon-mute)
is off by default. It requires a matching opt-in driver and an already
running cold duplex session. It has only been exercised in software.
Keep ordinary observation passive. Do not start a second owner.

Run the observer as an ordinary non-root user with access to the card's
ALSA control node. For the shared mixer connection use
`--observe-panel CARD --engine-socket PATH`. Give the socket an absolute
path in a private directory owned by the account running the observer
(mode 0700). The same account can use any combination of these clients.
Build Console on Linux with `--features uaconsole/local-socket`. The
artwork-independent layout requires no extracted files.

```sh
uaconsole --layout panel --engine-socket "$path" --writes
uaconsole --layout console --engine-socket "$path" --writes
python3 tools/oa-daemon-client.py --engine-socket "$path" panel --mute --json
```

Omit `--writes` for a passive GUI or `--mute` for a CLI snapshot. Each
client observes the same mixer and binds commands to its own connection.
Only a current offer can mute MON. Nothing on this profile can unmute it.
A request never updates the measurement. The owner checks the card and
freshness, then waits for hardware readback before acknowledging the
change. A receipt and a fresh observation are distinct. If a command is
unconfirmed, check the panel before further action. The service keeps
readback available after disabling writes. A local connection failure
doesn't switch clients to another device or TCP.

A successful result means MON mute was read back. Headphones are unaffected.
A physical unmute can lead to another offer. No client should replay a
previous action. Treat an unknown outcome as a reason to check the panel
and end the session. Quit the observer before checking driver ownership and
removing the module. A previous socket is never removed automatically on
startup.

## Optional full output control

The [MON and HP1 profile](../driver/TWIN-MKII.md#optional-mon-and-hp1-outputs)
is a separate choice for a disconnected bench. It has passed simulated
checks only. Both levels can reach 0 dB. Unmute and DIM removal can raise
the signal immediately. Keep speakers and headphones disconnected until
the physical outputs have been checked.

Before starting the staged duplex session, load the module with
`mkii_outputs=1` instead of `mkii_mute_on=1`. The two options are mutually
exclusive. Start the observer with
`--observe-panel CARD --engine-socket PATH --panel-outputs` in the same private
directory described above. The owner locks the ALSA output control. This
lock does not reserve the PCM streams.

Use either Console command from the mute section. Both bind physical
MON, HP1, mute, DIM and MONO to measurements from the same owner. The
built-in panel and the Console monitor column each have an independent
HP1 knob. Both views start MON and HP1 gestures at the exact measured
encoder step. The knob artwork follows the display taper. A drag can
preview a target while confirmation is pending. Actual device state
comes from the readback. The observer remains read-only over TCP.

To request one absolute change to HP1, use

```sh
python3 tools/oa-daemon-client.py --engine-socket "$path" panel --set-output hp -72.5 --json
```

`level` and `hp` take half-dB steps from −96 through 0. `mute`, `dim` and
`mono` take `on` or `off`. Each request binds the current offer, starting
value, target and expiry. It must reach dispatch within 500 ms, and a
matching receipt must arrive within two seconds. A held drag continues
only on the exact next offer after fresh readback. A physical panel change
cancels the remaining turn.

A declined action made no change. A changed result means the setting was
applied and then superseded. Read the current settings before a new action.
If the outcome is unknown, stop editing and inspect the physical panel.
Never replay the request. Before stopping either stream, physically mute
MON and lower both levels. The readback reports device settings, it cannot
establish analog silence.

## Optional physical preamp controls

The [preamp extension](../driver/TWIN-MKII.md#optional-preamp-controls)
uses the same observer, lease and connection as output control. This path
has software coverage only. Keep the outputs isolated for initial validation.

Enable the matching `mkii_outputs=1 mkii_preamps=1` driver profile and add
`--panel-preamps` to the observer's `--panel-outputs` invocation. This selects
the single `Twin MkII Preamps` control. An older or mismatched installation
cannot fall back to another control. Both layouts bind each available knob
to its physical input and current source. Changing the hardware focus is
unnecessary. The hardware highlight and the keyboard target are separate.

Both layouts can also change low cut and polarity on inputs that offer
them. The CLI takes an explicit state. For example, these requests set
input 1 to 37 dB, enable low cut on input 2 and restore normal polarity
on input 1.

```sh
python3 tools/oa-daemon-client.py --engine-socket "$path" panel --set-gain 1 37 --json
python3 tools/oa-daemon-client.py --engine-socket "$path" panel --set-preamp 2 lowcut on --json
python3 tools/oa-daemon-client.py --engine-socket "$path" panel --set-preamp 1 phase off --json
```

Channels start at 1. Gain changes use whole dB from 10 through 65. A LINE
reading of zero can be a starting point. Turning down there sends nothing.
The first upward step requests 10 dB. The controller checks the reported
source, available preamps and readback again before continuing a gesture.
A gain response confirms the device's GainC field. It cannot verify the
analog level, the other gain fields or channel isolation.

### Input source and PAD

The self-contained panel uses the MIC and LINE segments. In the artwork
layout click the input source to open its picker, or use the preamp
context menu. A change targets one physical input. If another client or
the front panel changes the current selection, choose the new target
again. PAD can be changed on MIC only. Returning to LINE preserves the
stored MIC pad setting.

The corresponding absolute requests for input 1 are shown below.

```sh
python3 tools/oa-daemon-client.py --engine-socket "$path" panel --set-preamp 1 source mic --json
python3 tools/oa-daemon-client.py --engine-socket "$path" panel --set-preamp 1 pad on --json
```

Use the matching driver, observer and clients. The [relay profile](../driver/TWIN-MKII.md#source-and-mic-pad-relays)
requires both rear inputs unlinked at 10–47 dB, 48V off, no direct
monitoring, MON muted at minimum and DIM, MONO, ALT and talkback off.
Neither HP level nor the selected encoder determines availability. The
observer never changes another setting to satisfy those conditions.
Without the driver's relay mask, neither relay action is offered. A
source change needs new measured readback. A missing confirmation can
mean that the relay already switched. Inspect the panel before proceeding.

### Stereo LINK

The self-contained panel shows LINK on both physical strips. In the
artwork layout use the strip name's context menu. Both controls address
the same pair. In the CLI, address input 1, the leader. A confirmed JSON
reply includes both physical Stereo values.

```sh
python3 tools/oa-daemon-client.py --engine-socket "$path" panel --set-preamp 1 link on --json
python3 tools/oa-daemon-client.py --engine-socket "$path" panel --set-preamp 1 link off --json
```

The [driver's LINK permission](../driver/TWIN-MKII.md#stereo-link)
requires matched LINE inputs, including gain, stored PAD, low cut and
polarity. The grant can change as you adjust either input. Independent
preamp edits are unavailable while linked. MON and headphone levels
remain independent. Physical movement cancels any queued continuation.

Confirm unlink before stopping either stream. If streaming stops while
linked, unlink on the Twin itself before reopening PCM. Neither closing
Console nor stopping the daemon changes the hardware link. This opt-in
path still needs hardware validation.

### Input monitoring and mute

The optional [direct send profile](../driver/TWIN-MKII.md#native-input-monitoring-under-development)
requires the matching `mkii_direct=1` driver and the additional
`--panel-direct` flag alongside `--panel-outputs --panel-preamps`. It
locks the `Twin MkII Mixer` element for the observer's lifetime. Keep
the default profile for everyday use until this path has been validated
on hardware.

Use the input strip's monitoring and mute buttons in the self-contained
panel. The artwork layout offers monitoring in the strip name menu and
mute on M. The CLI uses the same absolute settings.

```sh
python3 tools/oa-daemon-client.py --engine-socket "$path" panel --set-preamp 1 monitoring on --json
python3 tools/oa-daemon-client.py --engine-socket "$path" panel --set-preamp 1 mute on --json
python3 tools/oa-daemon-client.py --engine-socket "$path" panel --set-preamp 1 monitoring off --json
python3 tools/oa-daemon-client.py --engine-socket "$path" panel --set-preamp 1 mute off --json
python3 tools/oa-daemon-client.py --engine-socket "$path" panel --watch --json
```

Both settings start false on each input and belong to this session.
Monitoring sends audio to the control room only when that input is
unmuted. Muting does not change the recorded stream. The observer never
replays these settings from disk. JSON watch events separate the
`InputMonitoring` and `MonitorMute` choices under `session` from the
driver's measured `DirectMonitor`. Check the measured value for each
input. An unknown value gives no assurance of silence.

Only the process which enabled a send can maintain its short lease.
Closing a graphical client leaves the observer running. Disable sends
before stopping the streams. An orderly observer exit attempts to clear
only the routes it has confirmed. Unexpected exit relies on the driver's
bounded withdrawal and can require a fresh connection. This profile
does not enable independent headphone cue mixes or DSP inserts.
