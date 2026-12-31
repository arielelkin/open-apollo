# Console and plug-in test protocol

During development, select only the suites, cases and plug-in layouts affected by each substantive change. Use focused application checks when a fix affects an installed Console or DAW workflow. Repeat the affected hardware checks when the audio path, controls, DSP recipe, routing or resource ownership changes. A change to editor drawing alone can reuse earlier DSP evidence when the DSP and its control path are unchanged.

Run full application QA on release candidates before release. Reserve other full application runs for overnight QA and changes whose impact genuinely spans application workflows. Record the reason when a development change needs a full run. For an isolated failure, preserve its evidence, fix the cause and resume with the failing case and the other checks affected by the fix.

The [acceptance criteria](README.md) and [edition matrix](coverage.md) define the required behavior. Passing a regression screen establishes only the checks actually run. **No suite here grants automatic manual parity.**

| Suite | Execute | Evidence |
| --- | --- | --- |
| Fast regression | Affected [source and SDK checks](README.md#running-the-checks) with desktop sessions and hardware inaccessible. Select mixer, CLI and Console monitor-session tests by the paths affected. | Control mapping, parameter ranges, state serialization, editor fallback, routing, artificial audio and failure handling |
| Full application | Installed Console on a private display with a simulated observer. Ardour 9 with the installed VST3 classes, isolated user folders, a private audio graph and the production transport connected to a synthetic peer. | Application and host behavior, including the recorded samples from a known return |
| Hardware acceptance | One attended session with the Apollo alone. Print the [deterministic source and digital returns](digital.md) through the licensed DSP. | Board admission, confirmed edits, signal response, channel separation, timing, bypass, recall and resource recovery |

## Common rules

- Derive the inventory from the desktop capabilities and the VST3 catalog, including the separate mono 1176LN Legacy class. Report each **edition × host path × channel layout** individually. A held class may have software results. Keep it out of ordinary live enumeration.
- Record hashes of the tested binaries, the revision and local modifications, host version, rate, block size, signal definition, parameter values, declared delay, route, measurements and logs. Keep private captures, licensed resources and art out of the repository.
- Carry forward a result only when the change leaves the tested behavior, its dependencies, the test and its acceptance criteria valid and the relevant conditions match. Check the exact edition, host path and layout, as well as the relevant host version, rate, buffer, route and DSP or device identity. Cite the original date, revision, binary hashes and scope and record why the evidence applies. Rerun cases whose evidence the change invalidates. Carried-forward results retain their original scope, status and evidence type.
- Select the exact manual and expected response before running. Include a relevant negative case, such as a channel swap, late block, stale readback, duplicate channel, dropped automation event or unreleased allocation. Apply the same acceptance criteria to each case in a focused run. Track the remaining required cases in the coverage record.
- Keep the first failure, including the command, logs and measurements needed to reproduce it. Record the fix and rerun alongside that failure using the original criteria. Report omissions, interrupted runs and intentionally blocked cases separately. A focused rerun can pass its own scope only. Keep software, digital DSP and analog evidence distinct.

## Fast regression

1. Check the [coverage table](coverage.md) against both host widths. Verify parameter IDs, default cells, bounds, detents and normalization in both directions. Check the automation and saved-state mapping independently of the face.
2. Exercise Console and CLI with the same test observer. Cover changes during delayed confirmation, contradictory and stale observations, unavailable controls, authorization failure and loss of the owner.
3. Exercise host bypass, parameter state, compensation, calibration and simulated leases through the [VST3 tests](../../vst3/tests). Include multiple slots, cancellation and tails. A missing required target fails the run.
4. Use synthetic recordings with known corruptions to test the measurement logic. Keep this evidence separate from processor tests.

## Full application

**Console.** Launch the real executable with a private observer. Use real pointer and keyboard events. Check continuous input, monitor and headphone adjustments against writes, confirmed readback and ring movement. Sample the untouched strip and header for flicker during motion. Exercise meter rise and decay, independent input monitoring, monitor switches, routing and disconnect/reconnect. Measure idle CPU and stable frames on a specified renderer. Keep the measurements alongside the limits. A finite sample window cannot exclude every dropped frame.

Search for a title in the empty slot, insert and remove it, exercise MON/REC and bypass, and open every available input editor. Drag a mapped control, confirm the emitted bank position and compare its image before and after acknowledgment. Restore the value from the observer. Check Original and Open Apollo, including unavailable artwork, alternative scales and the absence of writes on appearance changes. Record which interactions were exercised in the app and which in component tests.

**Ardour.** Use a fresh project for each layout. Verify the scanner class ID, I/O width, live processor and actual port links. Disable automatic routing. Use the same input file through host bypass, setting A, setting B and a fresh process reopening saved B. Check the saved automation lane, its playback and the control receipts. Exercise an audible effect automation lane on a representative insert in addition to moving a host trim during leading silence.

Check the delay reported by the plug-in and the printed samples at the original session positions. Never slide a recording into alignment or normalize it to fit. A real-time internal print and a file export are distinct tests. Only record export success after examining the exported file from the host's real-time export path.

## Reproducible audio

For the 48 kHz reference session, use split float channels. Put a 300 ms solo at 0.5 s on the left and 0.9 s on the right, followed by 500 ms dual-channel steps at 1.4 and 2.1 s. Use distinct frequencies and opposite polarities. For example, a dynamics test uses 1000 and 1070 Hz cosines with amplitudes 1/256 and 1/8. Time effects use impulses at 0.5, 1.5 and 2.5 s followed by silence through the tail. Keep both the source and expected output reproducible.

In the simulated transport, scale the two returns independently by 1/2 and 1/4 at A and halve each at B. Require maximum absolute error below 0.000001 over the entire print, including silence. Bypass must reproduce the input within the same bound. These gains test the connection and control propagation. They do not model UAD processing.

On hardware apply the edition-specific [dynamics](dynamics.md), [strip and EQ](strips.md), [amp](amps.md) and [time effect](time-and-filters.md) cases. Measure the effect of the edit, channel separation, timing, clipping, continuity, bypass and recall. Preserve intentional phase shift, stereo crossfeed and natural delay. Use a matched licensed reference where exact behavior is unspecified.

## Hardware acceptance

The default test needs only the target Apollo, its licensed software and the DAW. Start from idle. Confirm the attached device, routing, clock, input sends, levels, host identity and available resources. Leave physical audio ports disconnected for first loads. Route a fresh test track to the insert and record the digital return on the DAW timeline. Use the same [signals, control positions and numerical limits](digital.md) for each edition on every machine. Do not select an analog input, listening output or other audio interface as part of this path.

For DAW trials, require a real board admission, active DSP readback and recorded signal for each layout. Confirm that retiring the instance restores the original memory pools, modules and other running work. Allow for normal tail drain and status publication. Stop on lost ownership, a transport fault, an unresolved command or uncertain release. A failed numerical comparison can be preserved and followed by another independent case only after verified clean retirement and idle.

**Analog verification is separate and optional.** Reserve it for consequential changes to physical output, routing, initialization or teardown and for suspected analog defects. Where relevant, compare dry input and processed monitor return independently, verify the unaffected channel and check dry restoration. Print a new REC take only with explicit consent. A digital pass leaves these analog claims open. The routine suites have no dependency on external measurement equipment, recordings from earlier runs or a particular host configuration.

Finish with a [change record](README.md#minimum-change-record) that separates simulations, measured digital DSP results, analog measurements, failures, blocked cases and untested behavior.
