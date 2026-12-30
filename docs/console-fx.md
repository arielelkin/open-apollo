# Console input effects from the terminal

Run the installed `oa-daemon-client` as the same desktop user while Console is open with physical input effects available. The command uses Console’s current session. It cannot start audio, change monitoring, or control DAW plug-ins.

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

The following values are integer control positions. The editor must be available for `set`.

| Effect | Parameter | Values |
| --- | --- | --- |
| 1176 | `input`, `output`, `attack`, `release` | 0 through 32768 by 64. Use 21823 in place of 21824 for release. |
| 1176 | `ratio` | 0 through 4 select 4, 8, 12, 20 and ALL respectively. |
| 88RS and 88RS Legacy | `lf`, `lmf`, `hmf`, `hf` | 0 through 32768 by 256. The center is 16384. |
| 88RS and 88RS Legacy | `eq` | 0 selects OUT and 1 selects IN. |

Results `status`, `confirmed`, `updated` and `unchanged` exit successfully. `updated` covers a local change such as clearing a bypassed slot. A nonzero exit means stop and inspect the result.

* `partial` means a release or load succeeded but a later step failed. A failed reload leaves the prior effect bypassed. If a setting failed to restore, the new effect is live with only the confirmed positions shown. Check levels before recording.
* `unknown` means the operation may have taken effect. Check Console and do not retry automatically.
