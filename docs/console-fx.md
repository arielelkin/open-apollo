# Console input effects from the terminal

Console and `oa-daemon-client` share one desktop session, including plug-in settings, meter samples and hardware confirmations. Run the commands as the desktop user. The optional [Twin input profiles](../driver/twin-service/README.md#console-input-inserts) determine which titles are available. These commands affect the **physical inputs**. Ardour owns its track inserts.

## Starting audio

If Console is already running, go straight to the commands below. Changes in either client appear in the other, even with the plug-in editor closed.

For a session without any windows, install Console with `--desktop-audio` and run the following in a terminal in your PipeWire desktop session.

```sh
oa-daemon-client session --check
oa-daemon-client session
```

The check opens no device. The second command runs in the foreground and prints JSON Lines on connection and routing changes. Wait for `"phase":"ready"` before sending commands from another terminal or process. To end audio, stop recording and playback, turn off powered speakers, then send Ctrl+C or SIGTERM to the foreground process. Let it exit before disconnecting cables.

You can open or reopen Console from the applications menu while the CLI reports `ready`. The **CLI session** label means that closing the window leaves the foreground process and audio running. If the interface is unplugged, reconnect it and wait for `ready` before reopening the window.

When Console starts audio first, quitting Console ends audio as usual. Use CLI commands directly. Starting a second `session` reports `observer` and exits.

## Observing a running session

The following commands work whether Console or the CLI started audio. Neither command starts a driver, opens a window or takes ownership.

```sh
oa-daemon-client session --status
oa-daemon-client session --watch --for 30
```

Both print JSON. The first object reports the current `ready` state, including `rate`, `output_selected`, `input_selected`, OS volume and mute, and the DAW status when available. OS levels describe PipeWire. For the physical knobs use `panel --json`. Without a ready owner, the command reports `unavailable` and exits unsuccessfully.

`--watch` streams changes as JSON Lines. Omit `--for` to follow the whole session. A normal shutdown ends in `closed`. A lost session exits unsuccessfully. After a disconnect, wait for the next ready owner and subscribe again. The owner disconnects a blocked reader to keep audio running.

### DAW preference

`oa-daemon-client session --daw` lists the saved selection and installed choices for the next connection. On a dynamic installation `live` lets the DAW request inserts. For diagnostics, `off` disables both DAW hosting and the physical input FX slots on the next connection. Older fixed installations list their own choices. With the interface disconnected, use `oa-daemon-client session --daw live` to restore dynamic hosting if listed.

## Reading the mixer

```sh
oa-daemon-client panel --json --meters
oa-daemon-client panel --json --meters --watch
oa-daemon-client watch --json --for 10 /devices/0/inputs/0/preamps/0/Gain/value
oa-daemon-client input 1 --help
oa-daemon-client fx status
oa-daemon-client fx --json list
```

Panel snapshots group input, output and meter values from the same update. `watch --json` emits individual events on the native paths listed in a snapshot. Paths use zero-based indices. The `input` and `fx` commands number inputs from 1.

## Confirming input and monitor changes

```sh
oa-daemon-client input --json 1 hpf on
oa-daemon-client monitor --json mute on
```

Each command prints one JSON object with `result`, `control`, `operation`, `requested` and, for an input command, the one-based `input` number. The requested value is a number for dB settings and a string for switches and source settings. Diagnostics go to stderr. Argument errors use the usual CLI usage output.

| Result | Meaning |
| --- | --- |
| `confirmed` | The session verified the requested setting. Desktop edits also passed the tagged observer readback. Exit status 0. |
| `declined` | The request was refused before dispatch. |
| `unavailable` | The client could not reach a matching local session before sending an edit. |
| `changed` | The session verified the edit and observed another change afterward. Check the current setting. |
| `unknown` | A receipt or matching readback was missing. The edit may have taken effect. |

Every result other than `confirmed` exits with a nonzero status. Check the panel before continuing after `changed` or `unknown`. Do not retry automatically.

## Loading and editing an effect

Use the complete effect ID in every edit. **MON records dry. REC prints the effect into the recording.** For example, on an empty input 1 with the Legacy 1176 installed, these commands load a monitor-only effect, set its output position and remove it.

```sh
oa-daemon-client fx load 1 1176-mon
oa-daemon-client fx set 1 1176-mon output 16384
oa-daemon-client fx clear 1 1176-mon
```

Check each result before continuing. For scripts, use `fx --json --expect "$revision" set 1 1176-mon output 16384` with the `revision` from the last successful JSON response. A changed strip or reconnected session invalidates the revision, even when the same title was loaded again. Without `--expect`, a command uses a new snapshot when it connects.

## Ordering and recalling a strip

A chain-capable service exposes up to four slots per physical input. Each active effect consumes one of the shared DSP units. Some combinations also exceed the command, delay or DSP memory budget. Loading a DAW plug-in uses the same budget. Creating a slot does not turn on input monitoring.

Click an empty Audio FX slot to search by name. Click the title of a loaded effect to edit it. Use the slot menu to insert, replace, move or remove. The strip's MON or REC selection applies to **all** its active effects. Input monitoring controls whether you hear them directly.

Supported editors open on the imported face when their matching
[local artwork](../console-rs/crates/plugin-ui/README.md) is usable. The built-in
editor opens otherwise. Drag or scroll a dial, or use Tab and the arrow keys
to edit. Hold Shift for finer changes and click switches to select them. With
a complete 88RS profile, the editor exposes the gate, compressor, filters, EQ
and routing. Earlier profiles expose only the five EQ controls.

**Options** at the bottom left opens a drawer below the face. Under
**Appearance**, choose **Original** or **Open Apollo**. Changing the appearance
keeps the active insert, parameter values and recording mode. Use **Show
controls** for supplemental controls where available. Use **Bypass** or
**Enable** to change the slot's processing. A supported switch on
the imported face can also bypass or enable the slot when the owner allows it.
The editor header shows the strip's recording mode. Wait for any pending
confirmation before making another edit.

The following example assumes an empty first strip with the 1176 and Neve profiles available. The current live edit profile allows monitoring to stay on. Run each command separately and check its result.

```sh
oa-daemon-client fx load 1 1176-mon
oa-daemon-client fx load 1 neve88legacy-mon --slot 2
oa-daemon-client fx set 1 neve88legacy-mon eq 1 --slot 2
oa-daemon-client fx move 1 neve88legacy-mon 1 --slot 2
oa-daemon-client fx bypass 1 1176-mon --slot 2
oa-daemon-client fx save 1
```

Slot numbers start at 1 in signal order. Omitting `--slot` selects the first effect. Use `insert` instead of `load` to push an occupied slot and the following effects down one place. `clear` closes the gap. A bypassed effect keeps its settings and place in the chain, freeing its DSP unit.

`save 1` replaces that input's personal snapshot. Nothing is reactivated on startup. `recall 1` loads it in MON even if it was saved in REC. Use `recall 1 --print` to allow a saved REC chain to print again. `restore 1` finishes the remaining parameter changes of an interrupted recall or edit, using the confirmed state. Check any partial result before recording.

A capacity refusal before replacement leaves the current effects active. If the DSP allocation changes during replacement, you can get a partial result with the previous settings bypassed. Check the returned state before recording.

These are desktop settings. DAW insert order, bypass and parameters are stored by the DAW in its own project.

## Following both inputs

```sh
oa-daemon-client fx --json watch
oa-daemon-client fx --json watch --meters --for 10
```

Each `status` line is a complete JSON snapshot. The first gives the current state. Later lines follow changes from either client. A slow reader receives the latest state when it catches up, so use the command’s own response to confirm an edit. A quiet session can produce just one line. An optional positive `--for` duration starts with the first snapshot. Expiration and Ctrl-C stop normally. Discard previous state before subscribing again.

Use `inputs[0]` for input 1 and `inputs[1]` for input 2. `capabilities` is keyed by title, for example `1176` for `1176-mon`. Each entry lists modes, meters and parameters. Position controls give inclusive bounds, step size and any substitutions. Index controls give labels in zero-based order. An empty parameter map means live controls are unavailable. Check the current slot and editor reasons before editing.

The `slots` list within each input follows signal order. Use the effect ID and slot number together, particularly for repeated titles. The top-level effect fields on each input describe its first slot for older clients. `slot_meters` follows the same input and slot order.

With `--meters`, the matching `meters` array reports the 1176 gain-reduction needle. A reading includes `sample`, the broker sequence, and `gain_reduction` in normalized `needle_travel` units from 0 to 1. This is the calibrated display position. There is no dB conversion. A missing, bypassed, unsupported or expired reading is `null`. Readings expire after 750 ms at `expires_monotonic` in local monotonic seconds. Meter-only updates preserve the edit revision.

When the matching Neve profiles and meter specifications are installed, `neve_frames` carries a packed display word. Use `frames.compressor` and `frames.gate` on both 88RS versions. The newer strip also reports `frames.output` and `frames.lamp`. The first three are artwork frame indices from 0 to 27. The lamp is 0 or 1. These values have no dB conversion. Missing samples are `null`. A [Twin signal check](../driver/twin-service/README.md#console-input-inserts) verified movement and return of the newer strip's output frame. Quiet signals can produce fresh readings of zero. Compressor, gate and lamp responses remain unverified on hardware.

Subscribers share the Console editor’s reads. With the editor closed, the session requests a reading up to five times per second per supported live effect while a meter subscriber is listening. Edits take priority. Plain `watch` and `status` do not request meters. For panel levels use `oa-daemon-client panel --json --meters --watch`.

On an orderly stop, `fx --json watch` ends with `{"result":"closed"}`. This means the owner withdrew the FX controls. Follow `session --watch` for the end of audio. If the owner disappears or a change is unresolved, an FX subscriber reports `unknown` and fails. No subscription event substitutes for the editing client's own receipt.

## Changing a loaded effect

**Rearrange effects between takes.** The current profile accepts parameter edits while monitoring. Bypass releases the live effect. Resume, replacement and MON/REC changes involve a fresh load. The owner temporarily silences the affected send, checks the new route and restores the send on success. A partial failure can leave monitoring silent. Check `reason`, `signal` and the input monitoring controls before continuing. A recorder in REC can briefly receive dry audio or factory settings during a rebuild. MON keeps the recording dry. Older owners can require turning the send off first.

| Command after `oa-daemon-client fx` | Action |
| --- | --- |
| `bypass 1 1176-mon` | Release the effect and retain its settings in this session. |
| `resume 1 1176-mon` | Reload the retained effect and restore its settings. |
| `mode 1 1176-mon rec` | Change to REC. A bypassed effect stays bypassed. |
| `mode 1 empty rec` | Set the empty strip’s menu to REC. A CLI load always includes an explicit mode. |
| `replace 1 1176-mon neve88-mon` | Select a different effect in the same mode with factory settings. A bypassed slot stays dry until explicit resume. |
| `clear 1 1176-mon` | Remove the effect, including retained settings, and reset the empty strip to MON. |

The JSON field `active` identifies the retained title and mode even when `bypassed` is true. While the slot state is `pending`, wait for the final result. Edits are unavailable on a bypassed effect.

Read `signal` as the route for the **whole input**. For example, bypassing one of two inserts can still leave the second processing the monitored and recorded signal in REC. In that case the bypassed editor shows “Plug-in deactivated” and the strip has no `alert`. “Direct silent” applies only to the direct monitor send.

If activating an insert fails for lack of DSP capacity, Console keeps the unchanged bypassed editor open with its settings and the refusal. Free resources and activate it again when ready. The owner never retries a refused edit automatically. If a previous restore also left `incomplete` set, check the confirmed values before recording, even when the more recent refusal takes priority in `alert`.

## Confirmed positions

The following values are integer control positions. For `set`, the slot must expose an `editor` with no blocking reason.

| Effect | Parameter | Values |
| --- | --- | --- |
| 1176 | `input`, `output`, `attack`, `release` | 0 through 32768 by 64. Use 21823 in place of 21824 for release. |
| 1176 | `ratio` | 0 through 4 select 4, 8, 12, 20 and ALL respectively. |
| 88RS and 88RS Legacy | `lf`, `lmf`, `hmf`, `hf` | 0 through 32768 by 256. The center is 16384. |
| 88RS and 88RS Legacy | `eq` | 0 selects OUT and 1 selects IN. |

For the full set of available parameters, read `fx --json status` and use the exact IDs and positions under `capabilities`. Newer 88RS profiles include the gate, compressor, filters and routing. Earlier profiles expose only the five EQ controls. Both editions produced [EQ and high-pass changes on the Twin](../driver/twin-service/README.md#console-input-inserts). The gate, compressor and routing changes have only been checked against recorded setter sequences offline.

Results `status`, `confirmed`, `updated` and `unchanged` exit successfully, as does `closed` for a subscription. `updated` covers a local change such as clearing a bypassed slot. A nonzero exit means stop and inspect the result.

* `busy` means another operation held the slot or the request expired before dispatch. `stale` means the revision changed. Neither sent an edit. Read `fx --json status` again before deciding what to do.
* `declined` means the slot or DSP refused the change. Check the current effect ID and the slot and editor reasons. `invalid` means the command was malformed. `unavailable` means the client could not reach a session.
* `partial` means a release or load succeeded but a later step failed. A refused replacement after release leaves the prior chain bypassed. Another DAW insert can take capacity between the initial check and placement. If a setting failed to restore, the new effect is live with only the confirmed positions shown. Check levels before recording.
* `unknown` means the operation may have taken effect. Read the current state from the active owner and do not retry automatically.
