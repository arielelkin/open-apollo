# Open Apollo 1176LN transport (optional Linux alpha)

This standalone VST3 target routes one mono track through a separately
authorized 1176LN on the Twin MkII Virtual 1 path. The external supervisor
owns device setup, licensing, isolation and cleanup. The plug-in contains
no compressor, vendor binaries or DSP settings. The normal project build
does not install or activate it.

## Build and test offline

Use Git, CMake 3.25+, a C++17 toolchain, pkg-config and ALSA development
headers. From the repository root, with the SDK outside the source tree,
run the following commands.

```sh
git clone --branch v3.8.1_build_84 --depth 1 https://github.com/steinbergmedia/vst3sdk.git ../vst3sdk
git -C ../vst3sdk submodule update --init base cmake pluginterfaces public.sdk
export OPEN_APOLLO_1176_SESSION="validator-$$"
cmake -S vst3 -B build-vst3 -DCMAKE_BUILD_TYPE=Release -DVST3_SDK_ROOT="$PWD/../vst3sdk"
cmake --build build-vst3 --target OpenApollo1176 oa-insert-test oa-1176-owner
build-vst3/bin/Release/oa-insert-test
build-vst3/bin/Release/validator build-vst3/VST3/Release/OpenApollo1176.vst3
```

CMake checks the SDK and four required Git revisions at configuration.
Use a clean checkout. The insert sources are GPL-2.0-only. The pinned
Steinberg SDK components use MIT. Keep [the SDK notice](VST3-SDK-LICENSE.txt)
in the bundle's `Contents/Resources` when distributing builds.

For a **synthetic test only**, launch a real-time host and
`oa-insert-test --serve 60` with the same unique
`OPEN_APOLLO_1176_SESSION` beginning with `test-`. Wait for `TEST READY`
before activating the insert. This test server simulates a 3,019-frame
delay and 0.375 gain for 60 seconds without opening ALSA. It cannot
demonstrate compression or hardware timing.

## Host limits

Use one 48 kHz mono instance, 32-bit float, real-time playback and a
small host block (e.g. 512 frames). The plug-in reports 12,288 frames
(256 ms) of latency including buffering. Bypass and dry mix follow the
same delay. Bypass still sends audio. Missing or late wet audio silences
the wet contribution and interrupts the run. Reactivate the instance
after restarting the worker. Use matching builds at both ends.

The worker holds both Apollo PCMs. A separately clocked DAW can drain
the 3,072-frame send prebuffer or run ahead of replies. There is no
drift correction. At 100 ppm the clocks diverge by 4.8 frames per second.
Limit initial trials to **2–3 minutes**. Watch `QUEUE periods=N send_blocks=N`
on stderr every 938 active periods (about five seconds). Each queued
block is 256 frames. A sustained trend toward empty or rising occupancy
can precede a failure. Scheduling stalls can also end a run. Longer use
needs clock synchronization or drift compensation.

## Supervised hardware protocol

Only use the unprivileged Release worker under a supervisor with an
isolated Virtual 1 lease, muted monitoring and verified teardown.
Set a matching `OPEN_APOLLO_1176_SESSION` in worker and host. Each side
expects its own UID unless `OPEN_APOLLO_1176_PEER_UID` names the other
side's numeric UID. Keep stdin open as a control pipe, continuously
drain stderr, and redirect stdout to a private binary file. It can contain
all 16 capture lanes (interleaved S32_LE), including unrelated inputs.

1. Run `oa-1176-owner --probe CARD_NUMBER` before serving. Require exit
   zero, `monitor_peak` below 0.001 and matching positive pilots at
   1,536–6,144 frames. The 0.64 squared correlation threshold may reject
   fractional delays or filtered returns. Inverted pilots also fail.
   Stop on `LAG 0` and inspect the capture. A valid lag alone can indicate
   dry loopback. Check lane 4 (zero-based) for decreasing gain across the
   approximately −48, −30 and −18 dBFS tones. Constant gain is inconclusive.
2. After verified cleanup, `oa-1176-owner --serve CARD_NUMBER` measures
   its own lag. Wait for `LAG N` and `READY` before activating the host
   instance. Record at 100% Mix and check that DSP stays Connected after
   buffering. Serve saves only the initial 24,576 calibration frames.
3. Deactivate the instance and send a single `S` byte on stdin. Require
   exit zero, `STOP 0`, a nonzero connection and period count, and both
   `faults=0` and `plugin_failures=0` in the summary. Verify a non-silent,
   aligned recording with gain reduction. Confirm device closure and
   restoration through the supervisor. On any failure stop, preserve
   diagnostics and verify cleanup before another attempt.
