# Supervised monitor control

The existing mixer daemon serves the same front-panel readback to Console
and `tools/oa-daemon-client.py`. A normal `--observe-panel` session is
read-only. A local test supervisor can also give those clients one
verified MON operation at a time. This interface is for the isolated
Twin MkII DUO duplex check. Keep speakers and headphones disconnected.

## Client commands

Use the port and private socket printed by the supervisor. For example,
when it offers a change from −22 to −28 dB, the CLI command is

```sh
python3 tools/oa-daemon-client.py --port "$PORT" monitor --socket "$SOCKET" level -28
```

For the next operation, use `mute on` in place of `level -28`. The client
rejects a request that differs from the current offer. Each offer expires
and can be accepted only once across all clients.

The client prints **Verified** after the supervisor confirms both the
device response and the independent recording, and the daemon observes
two further matching panel samples. A missing reply leaves the result
unknown. Stop and inspect the physical state. Do not retry.

## Supervisor integration

Run as the desktop user. The ordinary network listener rejects writes,
even if a network client knows the current offer. The local control socket
must be in a new private directory with mode 0700. Both peers verify the
other process's UID. The daemon never needs a device handle or root.

1. Use `asyncio.run(run_supervised(main))` on the main thread with
   an async function `main` that owns the session and its teardown.
   This installs one SIGINT cancellation request and defers further
   interrupts until cleanup finishes. Construct `PanelObserver` with the isolated probe's readback source.
   Enter `async with MonitorSession(observer, socket_path) as control`
   before starting `observer.observe()` in the same event loop.
2. Establish independent audio and transport checks. Wait for live
   readback. Call `await control.step(verify)` for each step, waiting for
   the client to confirm the previous result before offering another.
3. The async callback `verify(index, authorize)` must independently check
   the rig and then call `authorize()` in its own task immediately before
   dispatch. It chooses the fixed operation for that index and supplies
   a short device deadline. It returns `True` only after driver counters,
   fresh readbacks and independent digital and analog measurements agree.
4. Cancel and drain helper work on failure. The ten-second proof timeout
   starts cancellation. The callback owns any helper outside the event
   loop and must finish cleanup before propagating cancellation. Finish
   the step and stop the observer before removing the driver. Join any
   worker threads even if their asyncio futures have been cancelled.

The socket carries the exact offer and a newline followed by a write
half-close. The offer contains a fresh 128-bit identifier in lowercase hex,
then the old level, old mute, new level and new mute as decimal integers.
Fields are separated by single spaces. A successful response is
`verified`, a space, the exact offer, a newline and EOF. The identifier
prevents an old click or delayed client from accepting a different
transition. Access control comes from the socket permissions and peer UID.

The in-process interface supplies no hardware callback by default.
The driver independently restricts [which transitions are possible](../driver/TWIN-MKII.md#attended-monitor-check-during-duplex).

## Local panel controls

The separate opt-in ALSA path supports repeated, absolute changes in a
[prepared stereo session](PANEL-AUDIO.md). The [hardware results](PANEL-AUDIO.md#what-ran-on-hardware)
cover specific builds and settings. The desktop profile passes playback at
unity. MON mute leaves the headphone output active.

The daemon checks the driver mode before opening audio. All active modes
require the isolated Twin MkII DUO, `mkii_duplex=1`, `mixer_mailbox=1`,
`mkii_monitor_test=0` and an explicit `--monitor-socket PATH` for writes.
Omitting the socket keeps mode 1 read-only and prevents modes 2 and 3 from
starting. The usual `--observe-panel` command always stays read-only.

| Driver parameter | Stereo session owner | Available operations |
|---|---|---|
| `mkii_controls=0` (default) | Any existing owner, no runtime socket | No ALSA panel writes. The separate attended test requires its original gate. |
| `mkii_controls=1` | Foreground terminal or desktop supervisor | MON level, mute, DIM, MONO, HP level and both input monitor sends. The desktop supervisor can also grant LINE gain, low cut and polarity. |
| `mkii_controls=2` | H5 supervisor with lifetime pipe | The same controls plus the parked bench checks below |
| `mkii_controls=3` | Installed desktop owner with `--desktop-controls --desktop-unity` | Independent MON and HP levels, mute, DIM, MONO, both input sends and unlinked LINE controls |

Mode 3 uses the same socket, operation codes and readback as mode 1.
The offer carries a `desktop3` tag after the identifier. The levels are
independent from −96 to 0 dB. The desktop can set MON while muted.
Each eligible LINE input accepts gain from 10 to 65 dB, low cut and
polarity, independent of the other input or the physical knob selection.
The optional [preamp edits](../driver/twin-service/README.md#optional-preamp-edits)
also allow MIC gain, low cut, polarity and matched LINE link and unlink.
ALT and talkback remain hardware operations. Software 48V requires
[separate permission](#manual-48v).

With [guarded preamp relays](../driver/twin-service/README.md#optional-guarded-preamp-relays),
Console and the CLI share `input 1 source mic`, `input 1 pad on`,
`input 1 pad off` and `input 1 source line`. Substitute `2` for input 2.
Install matching versions of both clients, the owner and the driver.
The `desktop3 parked_pair` offer allows either input regardless of
selection or HP volume. MON must be muted at minimum, both direct
sends off and phantom off on both inputs. Earlier owners required both
outputs at minimum and MON or a supported PREAMP selection. See the
[complete conditions](../driver/TWIN-MKII.md#micline-selection).
The owner requires exact confirmation, including the other input.
Never repeat an unconfirmed change. The driver's `mixer_state` can retain
the first rejection in a `source failure` or `pad failure` row until removal.

On MIC the combined profile advertises `micgainN hpfN phaseN`. A physical
insert with a confirmed `input_fx_source` matching the rear source can
keep `miclineN` alongside `micpadN` under `parked_pair`. A pending
or stale binding suppresses the source change. LINK requires empty
strips and a matched LINE pair. PAD applies only to MIC.
Gain and filter edits remain available when either output is raised.
The standalone `mkii_mic_controls` profile retains the original
`gainN hpfN phaseN micpadN` set. A source change expires the previous offer.

Use a private directory owned by the desktop user, mode 0700. The socket
is mode 0600. A pre-existing socket blocks startup. After preparing the
card for mode 1, an attended foreground session can use

```sh
SOCKET="$XDG_RUNTIME_DIR/open-apollo/monitor.sock"
python3 mixer-engine/ua_mixer_daemon.py --stereo-session "$CARD" --monitor-socket "$SOCKET"
```

Open Console with `uaconsole --panel --monitor-socket "$SOCKET"` or use
the CLI. Both clients read the same live control list. The CLI uses the
desktop session's advertised socket name inside the private directory,
or `monitor.sock` with the foreground supervisor above. An explicit
`--socket PATH` after `monitor` or `input` takes precedence.
The default TCP port for all CLI commands is 4710. Specify `--port 4711`
for a daemon on the former alternate client port.

With the optional [MIC gain permission](../driver/twin-service/README.md#optional-mic-gain),
`input 1 gain DB` uses the existing gain operation on MIC 1. The same
applies to input 2. Selecting MON or HP on the front panel does not change
which preamp the CLI addresses. The owner advertises `micgain1` or
`micgain2` for gain only. Update Console and the CLI together with the
owner before enabling the permission. Older clients reject unknown keys.

```sh
python3 tools/oa-daemon-client.py panel --observer --meters
python3 tools/oa-daemon-client.py monitor mute off
python3 tools/oa-daemon-client.py monitor level -90
python3 tools/oa-daemon-client.py monitor dim on
python3 tools/oa-daemon-client.py monitor dim off
python3 tools/oa-daemon-client.py monitor mono on
python3 tools/oa-daemon-client.py monitor mono off
python3 tools/oa-daemon-client.py monitor mute on
python3 tools/oa-daemon-client.py monitor level -96
python3 tools/oa-daemon-client.py input 1 direct on
python3 tools/oa-daemon-client.py direct --input 1 status
python3 tools/oa-daemon-client.py input 1 direct off
```

### Manual 48V

The [optional service permission](../driver/twin-service/README.md#optional-manual-48v)
is disabled by default and has software coverage only. On a matching
Twin, the owner's `desktop3 parked_pair` grant can include `phantom1`
or `phantom2` for an eligible MIC. Console shows the stored flag on
each strip. Click **48V** once on the intended MIC or request an explicit
state with `oa-daemon-client input 1 48v off` or
`oa-daemon-client input 1 48v on`. Substitute `2` for the other MIC.
The owner requires a fresh grant and checks the peer's setting too.
Neither restoring a project nor starting Console switches phantom power.

For either direction, mute MON at minimum, turn off both input sends and
clear both input chains. See [all driver conditions](../driver/TWIN-MKII.md#manual-mic-phantom-power).
The powered preamp loses software gain, filter, polarity and PAD edits.
MIC/LINE and LINK require both stored flags off. Use the physical panel
if software OFF is unavailable. Check 48V is off before changing any XLR
connection or closing the session. A confirmed flag cannot measure voltage.

If a change is unconfirmed, assume 48V may be on. Check the physical
panel and do not retry. The driver's `phantom failure` row records the
first failed transition. Closing the app does not switch power off.

### Input monitoring and mute

The desktop owner enables two independent mix settings per input with
`--desktop-controls`. **Input monitoring** sends that input to the monitor
mix. **MUTE** silences its contribution while preserving the monitoring
choice. Both choices start off each session and neither affects recorded
audio. On the [tested Twin MkII DUO](PANEL-AUDIO.md#installed-desktop)
the mix reaches headphones even when MON is muted. Turn off live mic sends
before unmuting MON.

With the desktop session active, these commands set up
a muted input. The first two commands make no hardware write.

```sh
oa-daemon-client input 1 mute on
oa-daemon-client input 1 monitor on
oa-daemon-client panel --meters
```

`input 1 mute off` now enables the send. In mode 3 the same switch works
at any output level. In mode 1 the bounded conditions below apply.
Neither client queues a change for later.

The daemon reports `InputMonitoring` and `MonitorMute` as session choices.
`DirectMonitor` reports the effective hardware send. A direct command cannot
bypass a strip mute. The ordinary observer and the supervised bench keep
their original controls.

### Bounded and attended profiles (modes 1 and 2)

In mode 1 you can use any available control with MON, HP or either
preamp selected on the hardware. Changing that selection invalidates
pending gestures. The hardware knob still operates the selected control.
Mode 2 requires MON selected.

Start with MON muted at minimum, both inputs on LINE
with gains at or below 47 dB, both stored phantom flags off and no Hi-Z,
LINK, ALT, DIM, MONO or talkback. The physical knob can exceed the
software ceiling and stop audio. Do not rely on the app to limit it.

- MON accepts half-dB steps from −96 to −22 dB. A single change can raise
  it by at most 6 dB. Mode 1 requires the first unmute at minimum, prevents
  raising MON while muted and allows restoring a previously observed
  unmuted level or a quieter setting.
- Engage DIM or MONO individually after unmuting at minimum and raising
  MON to at most −28 dB, with both sends off. While either is active,
  mute and attenuation remain available. Clearing the effect can restore
  full stereo output. The driver requires a level at or below both
  −28 dB and the last observed unaltered stereo level. Lowering MON
  lowers the allowed restore level too. With both sends off, muted
  minimum also allows clearing either effect. In mode 1 a physical switch
  change updates both clients. With a send active, clear effects on the
  panel before changing that send. Clear both effects before closing.
- Change one input monitor at a time with MON muted at minimum and both
  effects off. In mode 1, set HP to minimum to enable either send.
  You can disable an active send at any valid HP level. Both sends
  start off and leave the LINE capture route intact. Return both to
  off before shutdown.
- For mode 1 headphones, turn off both sends, DIM and MONO. MON can be
  muted at minimum or playing at −28 dB or below after unmuting at
  minimum. To establish a restore limit, select HP on the front panel
  and turn the knob to minimum and then to the desired upper limit.
  You may then select a different control. Use `monitor hp -80`
  for an absolute target. Restores are limited to that physical setting,
  6 dB per move and −22 dB overall. Software attenuation to minimum
  and ordinary MON volume or mute changes through −28 dB preserve the
  limit. Turning HP down physically lowers it. Raising MON above −28 dB,
  enabling a send or effect, or losing fresh readback clears the limit.
  The optional `hpmaxN` tag alongside `hp` gives the highest permitted
  upward raw target for one move. Without that tag only decreases are
  available. The only command name is `hp`.
- In mode 1 an active desktop owner can enable LINE gain, low cut and
  polarity by keeping a `line-controls` file in the private graph
  directory while ready. Mute MON at minimum, set HP to
  minimum and turn off sends, DIM and MONO. Both unlinked LINE gains
  must be in the 10–47 dB range. Use e.g. `input 1 gain 38` for one
  1 dB step, `input 2 hpf on` or `input 2 phase off`. Each gain can
  return to its physically observed setting. The `line1maxN` and
  `line2maxN` tags report those limits in dB. They are read-only.
  They disappear when adjusting output levels and return at muted MON
  minimum with HP at minimum. Turning a gain on the device replaces that
  input's limit. Sends, effects and a loss of input eligibility or fresh
  readings reset both limits.
- Mode 2 adds recorder checks at muted minimum with both sends off.
  These include DIM and MONO at zero, `input 1 gain 38`, `input 2 hpf on`
  and `input 2 phase off`. Gain moves by 1 dB per change within 10–47 dB.
  Clear both effects for HP changes. Keep MON selected. The recorder
  can check HP at parked MON or in clean stereo at −28 dB. Only an HP
  setting of minimum can be raised, to at most −90 dB.
- With no headphones, XLR or Hi-Z connections, mode 2 can opt into
  `--bench-inputs`. Park MON muted at minimum and HP at minimum. Check
  both stored 48V flags, sends and effects are off. With both gains
  at 10–47 dB, `input 1 source mic` allows `input 1 pad on` and
  1 dB gain steps on input 1 only. Keep the other input on LINE
  and both unlinked. Restore the gain and pad settings before
  `input 1 source line`. Use `input 1 link on`
  and `input 1 link off` only with matching LINE gains and switches.
  These operations affect capture. Keep playback and input sources
  silent. Return to unlinked LINE before closing.
- Physical focus, stored MIC 48V, ALT and talkback have readback only.
  A routing change can end the stereo session. The input and MON meters
  report digital lanes. There is no HP meter.

### Confirmation and failure

The daemon locks one volatile ALSA CARD element, `Twin MkII Panel Request`,
during the temporary device grant. It holds that handle until all work
drains. Each request supplies four signed 64-bit integers in order,
the operation from `driver/ua_mkii_controls.h`, absolute target, observed
panel generation and a short CLOCK_BOOTTIME deadline in nanoseconds.
The kernel compares the observed generation with the last panel change
and fences each publication against PCM stop and clock changes. Gain
uses the existing A/B/C batch. The device reports only GainC.

TCP stays read-only. The `PanelControls` property contains a single-use
identifier followed by the available operations. Its identifier stays
stable during an unchanged live sample stream. A change, gap or competing
request invalidates the old identifier. The daemon also checks the driver's
last panel change generation. This catches a physical setting that changes
and returns between polls, even when the displayed values stay the same.
A request tied to the old identifier never transfers to its replacement.
The same-UID socket accepts
one line containing the identifier, operation and integer target separated
by spaces, then a write half-close. Levels use `192 + 2 × dB`, gain uses
whole dB and switches use 0 or 1.

An exact `applied` reply followed by the original line and EOF confirms
driver acknowledgement and matching readbacks. The CLI also checks the
native value. This does not measure the analog output. An exact
`declined` reply means no command was dispatched. Check the current
state before issuing a new request. The daemon logs the refusal stage and
readback generations without logging the identifier. Mode 3 can also return `changed` if
the target was observed and then moved again. The new physical position
takes precedence. An ambiguous write ends control
access. Stop, keep speakers and headphones disconnected and inspect the
panel and driver before teardown. Do not retry an unconfirmed change.
