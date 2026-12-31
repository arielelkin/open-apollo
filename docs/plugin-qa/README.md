# Plug-in acceptance

Use the [three-suite protocol](protocol.md) for fast regression, actual application workflows and attended DSP acceptance. Record each result against the [edition and layout matrix](coverage.md).

Every substantive plug-in change requires fresh evidence for the affected behavior after the last relevant edit. During development, run the affected checks and layouts only, including the affected callers of shared code. Reserve full application QA for release candidates, overnight runs and changes with genuinely broad impact. The reference is the **official UA manual for the exact DSP edition**, including UA's linked developer manuals. Use the same licensed version in a supported host to resolve ambiguities. A similar product, a UADx edition or a model of the original hardware can behave differently.

## What qualifies

A change is ready for its stated scope when all affected checks pass, deviations are recorded and an independent reviewer can reproduce the result. A software-only fix can pass software QA with hardware checks open. Keep affected DSP behavior unverified until measured. Hold a new hardware path if its routing, ownership, authorization or release is uncertain.

**Manual parity requires every applicable case to pass** for the named edition, revision, layout, host path, rate and hardware. Missing functionality, unresolved differences, missing reference results and skipped tests all block that claim. A passing build, successful load, matching readback, moving needle or audible difference alone is insufficient. Neither the [existing pipeline results](../status/PLUGINS.md) nor a test of another device or layout grants parity.

1. Identify affected titles, editions, controls, host paths, layouts and routes. For shared code, trace its callers and run the relevant checks across the affected catalog. Name any untested combination.
2. Before testing, link each manual section to an expected result and choose tolerances from its specification, measurement resolution or observed repeatability of a trusted reference. Keep original failures. Do not widen a threshold to accommodate a failed run.
3. Add a reproducible regression for a defect whenever practical. Show the failing behavior and that the fix catches it. If a proprietary asset or physical return is indispensable, include a repeatable local recipe and a synthetic test of the public boundary where possible.
4. Run the affected tests after the last relevant edit. After an isolated failure, preserve the failure and rerun the failing case and checks affected by the fix. Record the results and any regression or limitation in the change description and [coverage record](coverage.md). Follow the [protocol's evidence rules](protocol.md#common-rules) when carrying forward earlier results.
5. For each case record **pass**, **fail**, **blocked**, **untested**, or **not applicable** with a reason. Keep simulated results, [digital DSP measurements](digital.md) and analog verification in separate fields. Missing implementations count as deviations. A failed result cannot be replaced by an unmeasured success.

## Required cases

| Area | Acceptance test |
|---|---|
| Controls and ranges | Inventory every manual control, display, reset and shortcut, including hidden and alternate modes. Compare names, units, defaults, endpoints, midpoint, intermediate detents, taper, fine adjustment, value text, recall and out-of-range behavior. Compare imported and built-in editors, generic host automation, Console and CLI wherever offered. Check an in-flight edit against delayed readback. A disabled control must send nothing. |
| Editor appearance | Start with Options closed. Open it below the face and switch between Original and Open Apollo while keeping the same parameter values and bypass state. Confirm Original is disabled when its resources are unavailable. At compact sizes and multiple scales, verify the disclosure, Appearance choices and host actions leave face controls reachable. Check that overlays and unavailable functions receive no edits. |
| Interactions | Exercise both transition orders for linked channels, switches, sidechains, mutually exclusive banks, tempo sync, mode-dependent ranges and disabled controls. Check the actual target and rule out edits to neighboring controls or another instance. Verify automation playback, gesture boundaries and changes during transport. |
| Meters | Compare input, output, gain reduction and status indicators where specified. Use silence, known steady levels, overload, pulses and release. Measure scale, units, calibration, channel assignment, ballistics, peak hold, clearing and bypass. Check stale or missing data. Compare against an independent audio measurement. |
| Bypass and power | Test native power, section bypasses, host bypass, wet blend and DSP release separately. Compare the correct dry or partially processed signal at non-unity trim. Check timing, residual audio, tails, dropouts, transitions and return to the saved settings. Verify reported allocation before and after release. |
| Processing | Keep the original stimulus. Compare low-level tones, sweeps, impulses, level steps and representative audio to a matched UA reference. Include mono, left only, right only and stereo, level and polarity, crosstalk, clipping, frequency, nonlinear response, timing and decay as applicable. Separate reported delay from the actual response. Align by the declared delay before comparing and report any residual offsets. Measure variable effects over repeated runs. |
| Recording and routing | For input FX compare a dry peer, MON capture, wet monitor and explicit REC print. Verify removal restores dry capture. For DAW inserts the source must stay unchanged. Compare aligned playback, bypass, internal sends and real-time export with tails. Test simultaneous instances and an unrelated running track at supported capacity. |
| Recall and lifecycle | Save changed values, automation, order and bypass, close the host and reopen without reapplying edits. Compare parameter state, audio, meters and latency. Verify insert, replace, reorder, release, resource exhaustion, graceful refusal and teardown. A missing license, missing device or failed load must never be shown as active DSP. |

Apply the [dynamics](dynamics.md), [channel strip and EQ](strips.md), [amp and distortion](amps.md) and [time effect and filter](time-and-filters.md) cases in addition to this table. New titles require their own manual references, acceptance cases and explicit gaps.

## Running the checks

Run from the repository root in an isolated test environment. Keep the current user profile and audio session separate. Select the commands, cases and plug-in layouts that cover the change. The command groups below list available checks.

```sh
python3 tools/test-plugin-qualify.py
python3 tools/test-plugin-audio.py
python3 tools/test-gen-status-graph.py
python3 tools/gen-status-graph.py --check
cmake -P vst3/tests/catalog.cmake
python3 -m pytest mixer-engine/tests/test_oa_console_fx.py mixer-engine/tests/test_oa_console_twin.py
(cd console-rs && cargo test --locked -p plugin-ui -p legacy-panel-ffi -p engine-model -p uaconsole)
```

For host changes use the [SDK prerequisites](../../vst3/README.md#build-and-test-offline) and build all affected classes. Include all classes when a shared view or transport change reaches the whole catalog. Keep installation links off. Set an explicit isolated session for every class under test so that the SDK validator skips the running desktop's session locators.

The SDK example below covers the whole catalog. For a focused run, set `OPEN_APOLLO_CLASSICS` to the affected class keys and select the affected CTest cases with `-R`. For example, `-R '^processor-eqpst$'` selects the stereo EQP processor case.

```sh
(
set -eu
export OPEN_APOLLO_1176_SESSION="validator-$$"
keys=$(python3 -c 'import json; print(*map(str.upper, json.load(open("vst3/classics.json"))))')
for key in $keys; do
    export "OPEN_APOLLO_${key}_SESSION=$OPEN_APOLLO_1176_SESSION"
done
cmake -S vst3 -B build-vst3 -DCMAKE_BUILD_TYPE=Release \
  -DVST3_SDK_ROOT="$PWD/../vst3sdk" -DOPEN_APOLLO_CLASSICS=ON \
  -DBUILD_TESTING=ON -DSMTG_CREATE_PLUGIN_LINK=OFF -DSMTG_RUN_VST_VALIDATOR=ON
cmake --build build-vst3
ctest --test-dir build-vst3 --output-on-failure --no-tests=error
)
```

For artwork changes run the [local resource tests](../../console-rs/crates/plugin-ui/README.md) with the matching private assets and repeat without assets. Verify both switch frames, hit geometry at multiple scales and a partial repaint against a full redraw. For a driver, recipe or ownership change also run the [driver regressions](../../CONTRIBUTING.md#before-you-open-a-pr). CTest, the SDK validator, the synthetic daemon and locally imported panel tests are **software** evidence, including tests named `live` that use a simulated peer.

For Moog XL, Oxford Envolution, Oxford Inflator and RealVerb-Pro, point `OA_PLUGIN_SPECS` at the matching local specs and `OA_PLUGIN_ART` at a fresh private output directory. With those variables and `UA_ROOT` set in the isolated environment, verify the import and exercise the panel adapters independently of a desktop audio owner.

```sh
oa-assets plugins --from "$UA_ROOT" --out "$OA_PLUGIN_ART" --verify \
  --spec moog_multimode_filter_xl --spec oxford_envolution \
  --spec oxford_inflator --spec realverb_pro
(
cd console-rs
cargo test --locked -p oa-assets
cargo test --locked -p plugin-ui --lib catalog_panel::moog_xl::tests::installed_ -- --ignored
cargo test --locked -p plugin-ui --lib catalog_panel::oxford::tests::oxford_ -- --ignored
cargo test --locked -p plugin-ui --lib catalog_panel::realverb::tests::installed_ -- --ignored
cargo test --locked -p legacy-panel-ffi installed_native_artwork_host_round_trip -- --ignored
cargo test --locked -p uaconsole --bin uaconsole installed_filter_oxford_and_reverb_faces -- --ignored
cargo test --locked -p uaconsole --bin uaconsole installed_compact_xl -- --ignored
cargo test --locked -p uaconsole --bin uaconsole appearance_without_artwork
cargo test --locked -p uaconsole --bin uaconsole options_use_only_the_current_slots_power_hit
)
OA_TEST_APPEARANCE=original ctest --test-dir build-vst3 --output-on-failure --no-tests=error \
  -R '^(classic-identities|processor-(moogxl|envolution|inflator|realverb)(st)?)$'
```

The importer tests cover selective dependencies, fallback DLL provenance and RealVerb-Pro's diffusion sprite geometry. The ignored cases require the private import. The Console tests use synthetic slot state, including both RealVerb-Pro layouts. For affected VST3 processors, repeat the selection using `OA_TEST_APPEARANCE=open-apollo` in an isolated environment with neither imported images nor installed panel resources available, then confirm Open Apollo exposes the same bank. For a shared Options change, select the appearance and control checks across its affected hosts and layouts.

Only use [attended mapping checks](../plugin-mapping.md) on the supported device and path. Live writes can change audio. Preserve authorization and stop on an unresolved operation. Never use a real user's session as an unattended test fixture.

## Minimum change record

```text
Revision / change / reviewer
Title and edition / manual URL and section / version
Host, path and layout / device, rate and buffer if used
Stimulus, preconditions, exact steps and test command
Expected result, tolerance and source
Affected checks and layouts / scope rationale
Software result and evidence
Hardware result and evidence
Carried-forward evidence / original identity and reason it still applies
Initial failure evidence / fix / rerun result
Observed deviation / impact / next check
```

Include the date, layout and enough numerical detail for a second person to evaluate the claim. Keep raw takes, licenses, serials, host session data, extracted or derived artwork, binaries and proprietary resources private. Commit only synthetic fixtures, reproducible procedures and sanitized observations.
