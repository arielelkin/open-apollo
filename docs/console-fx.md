# Console input effects from the terminal

Run the installed `oa-daemon-client` as the same user as the local Console session with physical input effects enabled. The command uses the session’s existing owner over a private Unix socket. No editor window or GUI action is required. It cannot start audio, change monitoring, or control DAW plug-ins.

```sh
oa-daemon-client fx status
oa-daemon-client fx --json list
```

Both commands report the two physical inputs and installed IDs. Use the complete ID in every edit. **MON records dry. REC prints the effect into the recording.** For example, on an empty input 1 with the Legacy 1176 installed, these commands load a monitor-only effect, set its output position and remove it.

```sh
oa-daemon-client fx load 1 1176-mon
oa-daemon-client fx set 1 1176-mon output 16384
oa-daemon-client fx clear 1 1176-mon
```

Check each result before continuing. For scripts, use `fx --json --expect "$revision" set 1 1176-mon output 16384` with the `revision` from the last successful JSON response. A changed strip or reconnected session invalidates the revision, even when the same title was loaded again. Without `--expect`, a command uses a new snapshot when it connects.

## Following both inputs

```sh
oa-daemon-client fx --json watch
oa-daemon-client fx --json watch --meters --for 10
```

Each line is a complete JSON snapshot. The first line gives the current state. Later lines follow changes from either client. A slow reader receives the latest state when it catches up, so use the command’s own response to confirm an edit. A quiet session can produce just one line. An optional positive `--for` duration starts with the first snapshot. Expiration and Ctrl-C stop normally. Loss of the session ends the stream with `result` set to `unknown` and a nonzero exit. Discard previous state before subscribing again.

Use `inputs[0]` for input 1 and `inputs[1]` for input 2. `capabilities` is keyed by title, for example `1176` for `1176-mon`. Each entry lists modes, meters and parameters. Position controls give inclusive bounds, step size and any substitutions. Index controls give labels in zero-based order. An empty parameter map means live controls are unavailable. Check the current slot and editor reasons before editing.

With `--meters`, the matching `meters` array reports the 1176 gain-reduction needle. A reading includes `sample`, the broker sequence, and `gain_reduction` in normalized `needle_travel` units from 0 to 1. This is the calibrated display position. There is no dB conversion. A missing, bypassed, unsupported or expired reading is `null`. Readings expire after 750 ms at `expires_monotonic` in local monotonic seconds. Meter-only updates preserve the edit revision.

Subscribers share the Console editor’s reads. With the editor closed, the session requests a reading up to five times per second per live 1176 while a meter subscriber is listening. Edits take priority. Plain `watch` and `status` do not request meters. For panel levels use `oa-daemon-client panel --json --meters --watch`.

## Changing a loaded effect

**Make changes between takes with input monitoring off.** Bypass releases the live effect. Resume, replacement and live MON/REC changes involve a fresh load. Audio may briefly pass dry or at factory settings before the saved settings return.

| Command after `oa-daemon-client fx` | Action |
| --- | --- |
| `bypass 1 1176-mon` | Release the effect and retain its settings in this session. |
| `resume 1 1176-mon` | Reload the retained effect and restore its settings. |
| `mode 1 1176-mon rec` | Change to REC. A bypassed effect stays bypassed. |
| `mode 1 empty rec` | Set the empty strip’s menu to REC. A CLI load always includes an explicit mode. |
| `replace 1 1176-mon neve88-mon` | Select a different effect in the same mode with factory settings. A bypassed slot stays dry until explicit resume. |
| `clear 1 1176-mon` | Remove the effect, including retained settings, and reset the empty strip to MON. |

The JSON field `active` identifies the retained title and mode even when `bypassed` is true. While the slot state is `pending`, wait for the final result. Edits are unavailable on a bypassed effect.

## Confirmed positions

The following values are integer control positions. For `set`, the slot must expose an `editor` with no blocking reason.

| Effect | Parameter | Values |
| --- | --- | --- |
| 1176 | `input`, `output`, `attack`, `release` | 0 through 32768 by 64. Use 21823 in place of 21824 for release. |
| 1176 | `ratio` | 0 through 4 select 4, 8, 12, 20 and ALL respectively. |
| 88RS and 88RS Legacy | `lf`, `lmf`, `hmf`, `hf` | 0 through 32768 by 256. The center is 16384. |
| 88RS and 88RS Legacy | `eq` | 0 selects OUT and 1 selects IN. |

Results `status`, `confirmed`, `updated` and `unchanged` exit successfully. `updated` covers a local change such as clearing a bypassed slot. A nonzero exit means stop and inspect the result.

* `partial` means a release or load succeeded but a later step failed. A failed reload leaves the prior effect bypassed. If a setting failed to restore, the new effect is live with only the confirmed positions shown. Check levels before recording.
* `unknown` means the operation may have taken effect. Check Console and do not retry automatically.
