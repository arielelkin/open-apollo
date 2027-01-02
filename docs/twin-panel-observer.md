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
