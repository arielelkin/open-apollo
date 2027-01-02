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

If the card changes, a sample is invalid or its age reaches one second,
the daemon goes offline and exits. Check the original session and card
identity before starting another observation.

## Optional local MON mute

The [native one-way control](../driver/TWIN-MKII.md#optional-one-way-mon-mute)
is off by default. It requires a matching opt-in driver and an already
running cold duplex session. It has only been exercised in software.
Keep ordinary observation passive. Do not start a second owner.

For the shared mixer connection, use one observer with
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

### Earlier single-command interface

For a separately authorized check, the ordinary user who has access to
that card's ALSA control node starts the observer with both
`--observe-panel CARD` and `--panel-mute-socket PATH`. Use a new absolute
socket path inside an owned, private directory of mode 0700. The owner
locks the one volatile ALSA element. Engine and helper writes stay closed.

The same user can explicitly request mute with
`python3 tools/oa-daemon-client.py --port 4710 panel --mute-on PATH --json`.
The Linux Console built with `panel-compat` accepts
`--panel --engine 127.0.0.1:4710 --monitor-socket PATH` for the same action.
Neither `--writes` nor connecting to TCP grants access. The two ordinary
layouts continue to show observed state without this socket.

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
MON, mute, DIM and MONO to measurements from the same owner. The built-in
panel also has an independent HP1 knob. Artwork positions are for display.
Both views adjust MON from the exact measured encoder position. A drag
can preview a target while confirmation is pending. Actual device state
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
