# Twin MkII DUO native audio helper

This is a supervised component for a pre-admitted 48 kHz S/PDIF session.
There is no standalone launcher or installer here. The panel observer and
control commands do not start audio. Do not start these workers by hand.

Build with a C11 compiler on little-endian Linux, pkg-config, ALSA and
PipeWire development headers (PipeWire 0.3.68 or newer).

    make -C mixer-engine/audio check

The test uses synthetic samples, local sockets and a local event loop.
It deliberately rejects a repeated heartbeat. It opens no PCM, connects
to no server and does not measure timing, routing or physical sound.

## Contract for a foreground owner

* Hold the exclusive session lock. Check the bound device, fresh panel,
  exact channel map, idle transport and exclusion from automatic desktop
  discovery. Require both direct sends off at admission. Use private ALSA
  aliases `oa_input` and `oa_output` for the same verified card and PCM 0.
* Spawn the unprivileged bridge with arguments
  `SUPERVISOR_FD --unity --desktop GATE_FD`. Both descriptors and the
  playback channel are separate Unix sequenced-packet socket pairs.
  Create pipes and sockets with close-on-exec. Pass each child only its
  own ends. Close the parent's copies of child ends immediately after
  spawn. Leaked peers can prevent gate shutdown or worker EOF.
  After `OAU1`, send increasing absolute CLOCK_BOOTTIME deadlines in
  nanoseconds (uint64, less than one second ahead). Check the returned
  uint64 pairs of timestamp and completed playback periods for freshness
  and progress. Stop on any worker exit, stalled transport, lost lease,
  changed identity, link failure or stale panel.
* Wait for the first zero-period report before starting the
  `--desktop-capture` and `--desktop-playback` workers. Capture stdout is
  the bridge stdin pipe. Playback stdin is the peer of bridge stdout.
  Both use 256-frame periods in an 8192-frame S32_LE ring. Only the first
  two of 16 inputs leave capture. Only MON L/R of ten outputs may be
  nonzero. Playback starts with a silent ring. No XRUN recovery occurs.
* Own two persistent stereo adapters on the user's graph. Preserve other
  routes and defaults. Verify the bridge PID, adapter identities and four
  active links (MON FL/FR to `oa_monitor_PID`, `oa_line_PID` to LINE FL/FR).
  Verify PCM owners, negotiated parameters and advancing duplex counters.
  Check the effective graph rate is 48 kHz and the quantum is at most
  1024 frames before activation and throughout playback. Requested node
  latency cannot enforce this. Stop if the graph leaves that range.
  Only then send `A` on the gate and require the same reply. Playback is
  unity gain. The helper does not set physical output levels.
* Shut down the gate's write side and wait for EOF. This stops new MON
  data. Allow queued audio to drain (nominally 1536 frames or 32 ms in
  ALSA plus any block in flight) before assuming silence. EOF alone
  cannot confirm physical silence. Leave public adapters in
  place so clients keep their selected devices. Confirm direct sends off,
  stop heartbeats, reap all children and verify PCM closure before
  releasing the driver lease. The helper cannot enforce these owner steps
  or silence hardware direct monitoring on its own.
