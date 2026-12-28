# Reading a Twin MkII DUO panel

This mode requires the Twin MkII DUO driver running in its isolated 48 kHz
duplex mode with `mkii_duplex_bdf` set and advancing readback generations.
The observer reads cached data from the selected card's ALSA `mixer_state`.
It opens no PCM, mixer control or driver device and makes no routing changes.

From the repository root, replace `4` with that card's ALSA number.

```sh
python3 mixer-engine/ua_mixer_daemon.py --observe-panel 4 --port 4710
```

In another terminal, read the focus and inspect input 1's gain and meter.

```sh
python3 tools/oa-daemon-client.py --host 127.0.0.1 --port 4710 get /devices/0/FrontPanelFocus/value
python3 tools/oa-daemon-client.py --host 127.0.0.1 --port 4710 get /devices/0/inputs/0/preamps/0/Gain
python3 tools/oa-daemon-client.py --host 127.0.0.1 --port 4710 watch --for 5 /devices/0/inputs/0/meters/0/MeterLevel/value /MeterPulse/value
```

Only loopback clients can connect. Local clients can see the same readings.
The server starts after the generation advances. It exits if the binding
changes, the data becomes invalid or the generation stalls for over a second.
Use Ctrl+C to stop it.

`PanelReadOnly` under `/devices/0` identifies this mode. A property with
`panel_readback: true` and a non-null `value` carries a reading from the
live panel. Peaks and clips use the normal mixer hold times.
Map labels describe the layout. The two input meters and
the MON pair use packed words 8 and 18. These are digital readings and
do not establish analog output levels. HP has a level but no meter.
`DirectMonitor` reports the send state independently of MON mute. Missing
route information is `unknown`.

## Optional local mixer

The same read-only server supports a foreground controller for one Twin
MkII DUO. It requires the five-operation driver with `mkii_controls=3`,
an already running isolated 48 kHz duplex session and permission to lock
the card's ALSA control. Leave both streams running until the controller
exits. It opens no PCM, starts no service and makes no edit on startup.
Run as the same unprivileged user in both terminals. Use a private
directory with mode 0700 and an unused absolute socket path.

```sh
python3 mixer-engine/ua_mixer_daemon.py --observe-panel 4 --port 4710 \
    --panel-controls "$XDG_RUNTIME_DIR/twin.sock"
```

In the second terminal, inspect the readings first. The client still
defaults to port 4711, so pass the observer's port explicitly.

```sh
twin() { python3 tools/oa-daemon-client.py --port 4710 "$@"; }
twin panel
twin monitor --socket "$XDG_RUNTIME_DIR/twin.sock" mute on
twin monitor --socket "$XDG_RUNTIME_DIR/twin.sock" level -60
twin monitor --socket "$XDG_RUNTIME_DIR/twin.sock" hp -96
twin input --socket "$XDG_RUNTIME_DIR/twin.sock" 1 direct on
twin input --socket "$XDG_RUNTIME_DIR/twin.sock" 1 direct off
```

MON and HP accept absolute levels from −96 to 0 dB in half-dB steps.
Mute and direct accept `on` or `off`. **MON mute leaves HP live.**
Lower the physical listening levels before enabling a send or unmuting.
Input 1 and 2 sends start off on a fresh duplex run and change the
monitor mix independently. Recording stays dry. Enabling either send
requires both link and both phantom flags clear and Hi-Z inactive.
An active send can still be cleared after a physical switch.
`DirectMonitor` now also reports `input1`, `input2`, `on` (both) or
`changing`. Each input has its own `DirectMonitor` reading.

The read-only TCP property `PanelControls` publishes a generation-bound offer.
Only the private Unix socket accepts it. The owner checks the card and
generation again before dispatch and waits for matching driver receipts
and fresh hardware samples. The CLI checks a second tagged snapshot.
Expired, redundant and conflicting changes fail without an automatic retry.
Set the levels before enabling a send. Moving the same encoder while a
software change is pending can make the result ambiguous. Loss of the
original duplex run, a clock transition or an ambiguous write ends control
access. An enabled send may remain audible even after playback stops.

Ctrl+C or SIGTERM requests shutdown. The owner drains the current request
and requests both sends off before releasing the control. The receipt
verifies that both DSP queues consumed the commands and the cached send
weights are zero. Checking the analog result requires a recorder.
Other settings remain in place. If the owner exits abnormally or confirmation fails,
direct monitoring may still be audible. Mute MON, lower HP and check the
physical panel and route before stopping the streams. An interrupted
process can leave a stale socket. Check that the owner has exited before
removing it.
