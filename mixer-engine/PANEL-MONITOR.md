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
The driver independently restricts [which transitions are possible](../driver/TWIN-MKII-EXPERIMENTAL.md#attended-monitor-check-during-duplex).
