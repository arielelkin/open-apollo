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
`DirectMonitor` reports `off` or `unknown` independently of MON mute.
