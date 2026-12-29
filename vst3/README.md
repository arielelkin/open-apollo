# Open Apollo 1176LN for Linux

This standalone VST3 target routes one mono track through a separately
authorized 1176LN on the Twin MkII Virtual 1 path. The external supervisor
owns device setup, licensing, isolation and cleanup. The plug-in contains
no compressor, vendor binaries or DSP settings. The normal project build
does not install or activate it.

**Status.** Ardour 8.4 played a saved mono track through a licensed
1176LN Legacy on a physical Twin MkII DUO at 48 kHz. The
[isolated Twin profile](../driver/TWIN-MKII.md#isolated-virtual-1-variant)
requires a separate supervisor. The desktop service does not provide
this endpoint. Without a worker a fully wet instance will be silent.

## Measured on one Twin MkII DUO

The board authorized the effect on DSP 1 for two runs with all analog
jacks empty. Each began with direct 1 kHz probes before Ardour connected.
The table gives gain in the last 200 ms of each successive 500 ms tone.

| Direct probe at 4:1 | −48.16 dBFS | −30.10 dBFS | −18.06 dBFS |
|---|---:|---:|---:|
| Factory Input and Output | +1.26 dB | +1.26 dB | +1.26 dB |
| Higher drive | +1.19 dB | −3.75 dB | −13.44 dB |
| Higher drive, Output lowered again | −7.10 dB | −11.57 dB | −21.06 dB |

For higher drive the owner lowered Output from 0.625 to 0.25 before
raising Input from 0.5 to 0.875. The underlying gain changes of −22.5 and
+22.5 dB would cancel without compression. Reducing Output again to 0.125
changed the return by 7.62–8.29 dB. Gain was still evolving during the
tones. Power off restored unity within 0.001 dB in both runs.

Ardour 8.4 ran through its Lua session executable with PipeWire JACK at
512 frames, 100% Mix and −3 dB Return. The second run (higher drive) gave the
following RMS gains after removing the Return trim.

| Successive 300 ms sections | First | Second | Third | Fourth |
|---|---:|---:|---:|---:|
| Peak input (dBFS) | −30.10 | −18.06 | −36.12 | −24.08 |
| First playback (dB) | −3.16 | −12.57 | −7.44 | −8.85 |
| Reopened project (dB) | −3.21 | −12.59 | −7.48 | −8.86 |

Gain recovered from −11.87 to −5.08 dB across the first and last 50 ms
of the third section. These readings include attack and release. Ardour
recalled its saved controls and reconnected to the same configured DSP
instance. Reloading the hardware preset after a cold start was not tested.

Measured send-to-capture lag across ten PCM starts was 3,817–3,830
frames (79.5–79.8 ms). The worker recalibrated each time. Ardour reported
12,288 frames including queues. Dry, wet, reopened and bypass audio all
began at frame 12,001. In both runs the source file checksum stayed
unchanged and all 72,000 compared bypass samples matched the source.

Both runs released the effect and the strip cleanly. The digital monitor
return stayed silent. These short tests did not exercise analog listening,
long sessions, or simultaneous operation with Console.
The GUI picker and the Steinberg validator were tested separately in software.

## In Ardour

1. Make the built `OpenApollo1176.vst3` bundle visible in the test
   profile's VST3 search path and scan it. Start the matching worker
   before adding the effect or opening a saved project.
2. In the mixer, double-click the empty processor area on a mono track.
   Search for `1176`, double-click **Open Apollo 1176LN** (VST3, 1/1),
   then choose **Insert Plugin(s)**.
3. Double-click the inserted processor. **Send** adjusts the signal sent
   to the hardware in dB. **Return** trims the wet signal in dB. **Mix**
   sets the wet percentage. **Bypass** plays the time-aligned original.
   The host saves these settings with the project. Changing them does
   not rewrite the recorded audio. The hardware preset is fixed during
   playback.

For a separate processed take, route the source track's output to a
second mono track and record that track in real time. Leave the source
disarmed. In the Ardour tests, the second track's own outputs were
disconnected. Do not route it back to the source. Avoid fast export.
If the host requests offline processing at startup, the plug-in reports
state 4 and produces no wet signal.

Ardour 8.4 shows the **DSP** connection state as a number. A connection
alone does not demonstrate hardware processing.

| DSP | Meaning |
|---|---|
| 0 | Disconnected |
| 1 | Buffering |
| 2 | Connected |
| 3 | Interrupted |
| 4 | Requires real-time playback |
| 5 | Requires a 48 kHz session |
| 6 | Simulation, connected to a test fixture |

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
python3 mixer-engine/tests/audio/virtual_pcm.py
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
the wet contribution and interrupts the run. To reconnect, save and
close the project, restore the worker, then reopen the project. Changing
Bypass or stopping the transport alone does not reopen the connection.
Use matching builds at both ends.

The worker holds both Apollo PCMs. A separately clocked DAW can drain
the 3,072-frame send prebuffer or run ahead of replies. There is no
drift correction. At 100 ppm the clocks diverge by 4.8 frames per second.
Count the initial **2–3 minutes** from plug-in activation. Ardour can
keep processing with transport stopped. Watch `QUEUE periods=N send_blocks=N`
on stderr every 938 active periods (about five seconds). Each queued
block is 256 frames. A sustained trend toward empty or rising occupancy
can precede a failure. Scheduling stalls can also end a run. Longer use
needs clock synchronization or drift compensation.

## Supervised hardware protocol

Only use the unprivileged Release worker under a supervisor with an
isolated Virtual 1 lease, muted monitoring and verified teardown.
For ordinary DAW launches, the supervisor can publish
`$XDG_RUNTIME_DIR/open-apollo/1176.active` once the worker is ready.
Use a regular file owned by the desktop user with permissions `0600`.
Write the worker UID, one space, `insert-` followed by 24 lowercase
hex digits matching the worker's session name, and a newline. Publish
by atomic replacement and remove the same file on shutdown. A stale
or malformed locator blocks connection. Test fixtures use `test-`.
The plug-in consults the file on activation only.

Alternatively, set a matching `OPEN_APOLLO_1176_SESSION` in worker and
host. Explicit session or peer settings skip the locator. Each side
expects its own UID unless `OPEN_APOLLO_1176_PEER_UID` names the other
side's numeric UID. Keep stdin open as a control pipe, continuously
drain stderr, and redirect stdout to a private binary file. It can contain
all 16 capture lanes (interleaved S32_LE), including unrelated inputs.

1. Run `oa-1176-owner --probe CARD_NUMBER` on the plain Virtual strip
   before loading the effect. Establish unity gain, alignment and
   isolation, then close both PCMs. Repeat with the authorized insert
   and compare Output and Power changes, closing the PCMs for each edit.
   Restore and verify the preset before serving. Require exit
   zero, `monitor_peak` below 0.001 and matching positive pilots at
   1,536–6,144 frames. The 0.64 squared correlation threshold may reject
   fractional delays or filtered returns. Inverted pilots also fail.
   Stop on `LAG 0` and inspect the capture. A valid lag alone can indicate
   dry loopback. Check lane 4 (zero-based) for decreasing gain across the
   approximately −48, −30 and −18 dBFS tones. Constant gain is inconclusive.
2. After verified cleanup, `oa-1176-owner --serve CARD_NUMBER` measures
   its own lag. Wait for `LAG N` and `READY` before activating the host
   instance. Record the source output on a separate track at 100% Mix.
   Check that DSP stays Connected after buffering. Serve saves only the
   initial 24,576 calibration frames.
3. Close the Ardour project and send a single `S` byte on stdin. Require
   exit zero, `STOP 0`, a nonzero connection and period count, and both
   `faults=0` and `plugin_failures=0` in the summary. Verify a non-silent,
   aligned recording with gain reduction. Confirm device closure and
   restoration through the supervisor. On any failure stop, preserve
   diagnostics and verify cleanup before another attempt.
