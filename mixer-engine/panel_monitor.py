# SPDX-License-Identifier: GPL-2.0-only
"""Supervised MON changes for PanelObserver. No device or privileged access.

The local supervisor provides the operation and verifies the external
recorder. Clients can accept one advertised transition, never supply a
device, path, value or command to the supervisor. The TCP tree stays
read-only. A nonce binds each local request to the exact offer it saw.
"""
import asyncio
import errno
import os
import secrets
import signal
import socket
import stat
import struct
import sys
import time

OFFER = "/devices/0/PanelMonitorOffer"
PROOF_TIME = 10
# (encoder position, mute). A run may stop at any point.
STATES = ((148, False), (136, False), (136, True), (136, False), (148, False))
# Exercise each independent send through the same one-use offer as MON.
# Each tuple identifies the physical input, requested state and resulting mix.
DIRECT_STEPS = ((1, "on", "input1"), (2, "on", "on"),
                (1, "off", "input2"), (2, "off", "off"))
DIRECT = ((0, True, "off"),) + tuple((0, True, state) for _, _, state in DIRECT_STEPS)


def _now():
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def _require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def _other(sample):
    return {k: v for k, v in sample.items() if k not in (
        "monitor_level_raw", "monitor_level_tapered", "monitor_mute")}


def _peer_uid(writer):
    peer = writer.get_extra_info("socket")
    _, uid, _ = struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    return uid


async def run_supervised(main):
    """Run an async supervisor on the main thread under asyncio.run().

    Ctrl-C requests cancellation once. Keep the handler installed until
    the supervisor and any external helpers it owns have finished cleanup.
    """
    loop = asyncio.get_running_loop()
    owner = asyncio.current_task()
    previous = signal.getsignal(signal.SIGINT)
    requested = False

    def interrupt():
        nonlocal requested
        if not requested:
            requested = True
            owner.cancel()

    loop.add_signal_handler(signal.SIGINT, interrupt)
    try:
        return await main()
    finally:
        loop.remove_signal_handler(signal.SIGINT)
        signal.signal(signal.SIGINT, previous)


class LocalMonitor:
    """One same-UID listener, installed before the read-only observer starts."""

    def __init__(self, observer, path):
        self.observer = observer
        self.path = path
        self.server = None
        self.armed = None
        self.peers = set()
        self.invalid = False
        self.busy = False
        self.idle = asyncio.Event()
        self.idle.set()

    async def __aenter__(self):
        st = self.path.parent.lstat()
        _require(os.getuid() == os.geteuid() != 0 and stat.S_ISDIR(st.st_mode)
                 and st.st_uid == os.getuid() and stat.S_IMODE(st.st_mode) == 0o700
                 and self.path.is_absolute() and self.path.parent.resolve() == self.path.parent,
                 "expected a private, owned runtime directory")
        o = self.observer
        _require(not self.invalid and o.monitor is None and not o.closing
                 and not o.server and o.source.model == "apollo-twin-mkii",
                 "attach once before starting the Twin observer")
        # Bind ourselves. asyncio must never unlink a pre-existing endpoint.
        sock = socket.socket(socket.AF_UNIX)
        self.inode = None
        try:
            try:
                sock.bind(str(self.path))
            except OSError as error:
                if error.errno != errno.EADDRINUSE:
                    raise
                raise OSError(error.errno, "Panel path in use. Remove a stale socket only "
                              "after confirming no session is running", str(self.path)) from error
            self.inode = self.path.lstat().st_ino
            os.chmod(self.path, 0o600)
            # We own cleanup even on 3.13+, after any active proof drains.
            cleanup = {"cleanup_socket": False} if sys.version_info >= (3, 13) else {}
            self.server = await asyncio.start_unix_server(
                self._accept, sock=sock, limit=96, backlog=4, start_serving=False, **cleanup)
            await self.server.start_serving()
            o.state.add_runtime_property(self.property_path, {"type": "string", "value": "", "readonly": True})
            o.state.get_prop_dict(self.property_path)["panel_control"] = True
            o.monitor = self
        except BaseException:
            self.close()
            if self.server:
                await self.server.wait_closed()
            else:
                sock.close()
            self._unlink()
            raise
        return self

    def close(self):
        self.invalid = True
        if self.server:
            self.server.close()
        if self.armed and not self.armed.done():
            self.armed.cancel()
        for writer in self.peers:
            writer.transport.abort()

    async def __aexit__(self, *exc):
        self.close()
        interrupted = None
        try:
            while not self.idle.is_set():
                try:
                    await self.idle.wait()
                except asyncio.CancelledError as err:
                    interrupted = err
            await self.server.wait_closed()
            if interrupted:
                raise interrupted
        finally:
            self.observer.monitor = None
            self._unlink()

    def _unlink(self):
        try:
            if self.path.lstat().st_ino == self.inode:
                self.path.unlink()
        except FileNotFoundError:
            pass


class MonitorSession(LocalMonitor):
    """One local session. Call step() from the observer's event loop.

    Each invocation waits for a CLI or Console request. The supervisor's
    async callback verify(index, authorize) rechecks the rig, calls
    authorize() once immediately before dispatch, supplies its own short
    device deadline, and returns True only after independent proof.
    A failed or cancelled step ends the session even if no reply arrived.
    Cancellation is requested after ten seconds. The callback must drain
    work outside the event loop before propagating cancellation. A late
    result cannot authorize success even if cleanup outlasts the timeout.
    """

    property_path = OFFER

    def __init__(self, observer, path, *, direct=False):
        super().__init__(observer, path)
        self.states = DIRECT if direct else STATES
        self.index = 0
        self.offer = ""
        self.stamp = 0
        self.count = 0
        self.reference = None
        self.actual = None
        self.dispatched = False
        self.moved = False

    def sample(self, values):
        """One advancing driver readback. Latch even transient changes."""
        now = _now()
        self.count += 1
        self.actual = (values["monitor_level_raw"], values["monitor_mute"])
        if self.states is DIRECT:
            self.actual += (values["direct_monitor"],)
        if self.reference is not None and self.index < len(self.states) - 1:
            sample = _other(values)
            if self.states is DIRECT:
                sample.pop("direct_monitor")
            if now - self.stamp > .5 or self.reference != sample:
                self.invalid = True
            if self.dispatched and self.actual == self.states[self.index + 1]:
                self.moved = True
            elif self.moved or (self.actual != self.states[self.index] and not (
                    self.dispatched and self.actual == (0, True, "changing"))):
                self.invalid = True
        self.stamp = now

    def _check(self):
        _require(not self.invalid and not self.observer.closing and
                 self.server.is_serving() and _now() - self.stamp < .5,
                 "monitor observer lost freshness or changed state")

    async def _accept(self, reader, writer):
        self.peers.add(writer)
        sent = None
        acknowledged = False
        try:
            if _peer_uid(writer) != os.getuid() or not self.offer or len(self.peers) > 4:
                return
            offered = self.offer
            # One frame and a client half-close. No suffix or second request.
            request = await asyncio.wait_for(reader.readexactly(len(offered)+1), 1)
            if (request != (offered + "\n").encode() or
                    await asyncio.wait_for(reader.read(1), 1) or
                    self.invalid or offered != self.offer or self.armed.done()):
                return
            receipt = asyncio.get_running_loop().create_future()
            sent = asyncio.get_running_loop().create_future()
            self.armed.set_result((receipt, sent))
            if await receipt:
                writer.write(f"verified {offered}\n".encode())
                await asyncio.wait_for(writer.drain(), 1)
                acknowledged = True
        except (OSError, EOFError, asyncio.TimeoutError):
            pass
        finally:
            self.peers.discard(writer)
            writer.close()
            if sent is not None and not sent.done():
                sent.set_result(acknowledged)

    async def step(self, verify, *, timeout=15):
        _require(not self.busy and not self.invalid and self.index < len(self.states)-1
                 and 0 < timeout <= 30, "monitor session unavailable")
        self.busy = True
        self.idle.clear()
        success = False
        self.armed = asyncio.get_running_loop().create_future()
        try:
            before, after = self.states[self.index:self.index+2]
            self._check()
            if self.reference is None:
                self.reference = _other(self.observer.last_panel)
                if self.states is DIRECT:
                    self.reference.pop("direct_monitor")
            r = self.reference
            _require(self.actual == before and r["front_panel_focus"] == "monitor"
                     and not any(r[k] for k in ("monitor_dim", "monitor_mono", "altmon_selection",
                                                 "talkback_active", "preamp_0_hiz")),
                     "unexpected initial MON state")
            for i in range(2):
                p = f"preamp_{i}_"
                _require(r[p+"micline"] and not r[p+"48v"] and not r[p+"link"] and
                         28 <= r[p+"gain"] <= 47, "unexpected LINE state")
            await self._settle(before)
            nonce = secrets.token_hex(16)
            if self.states is DIRECT:
                channel, setting, _ = DIRECT_STEPS[self.index]
                self.offer = f"{nonce} direct {channel} {setting}"
            else:
                self.offer = f"{nonce} {before[0]} {int(before[1])} {after[0]} {int(after[1])}"
            deadline = _now() + timeout
            self.observer._push_to_clients(OFFER, self.offer)
            while not self.armed.done():
                self._check()
                _require(_now() < deadline, "monitor offer expired")
                await asyncio.wait([self.armed], timeout=.05)
            self._check()
            receipt, sent = self.armed.result()
            self._withdraw()
            self._check()
            _require(_now() < deadline and self.actual == before, "stale monitor request")
            await self._proof(verify, before)
            # A fast proof can finish before the observer's next poll.
            settle_by = _now() + .5
            while not self.moved:
                self._check()
                _require(_now() < settle_by, "monitor never reached its target")
                await asyncio.sleep(.02)
            await self._settle(after)
            self.index += 1
            self.moved = self.dispatched = False
            if self.states is DIRECT:
                # The recorder check between switches uses the physical
                # knob. Each new switch must start muted at minimum.
                self.reference = None
            receipt.set_result(True)
            _require(await asyncio.wait_for(sent, 1), "monitor reply failed")
            success = True
        finally:
            self.invalid |= not success
            try:
                self._withdraw()
            except BaseException:
                self.invalid = True
                raise
            finally:
                if self.armed.done() and not self.armed.cancelled():
                    receipt, _ = self.armed.result()
                    if not receipt.done():
                        receipt.set_result(False)
                self.busy = False
                self.idle.set()

    async def _proof(self, verify, before):
        deadline = _now() + PROOF_TIME

        def authorize():
            self._check()
            _require(asyncio.current_task() is task and not self.dispatched and
                     _now() < deadline and self.actual == before, "stale monitor dispatch")
            self.dispatched = True

        async def run():
            return await verify(self.index, authorize)

        task = asyncio.create_task(run())
        try:
            while not task.done():
                self._check()
                _require(_now() < deadline, "monitor proof expired")
                await asyncio.wait([task], timeout=.05)
            self._check()
            _require(_now() < deadline and self.dispatched and
                     not task.cancelled() and task.result() is True,
                     "missing independent monitor verification")
        except BaseException:
            # Revoke the grant before issuing cancellation. A verifier
            # draining its helper must not be able to dispatch late.
            self.invalid = True
            raise
        finally:
            # Only cancel the verifier once. A nested asyncio.timeout()
            # may be unwinding its own cancellation before it continues.
            interrupted = None
            owed = True
            while not task.done():
                if owed and not getattr(task, "cancelling", lambda: 0)():
                    task.cancel()
                    owed = False
                try:
                    await asyncio.wait([task], timeout=.05 if owed else None)
                except asyncio.CancelledError as err:
                    interrupted = err
            if not task.cancelled():
                task.exception()
            if interrupted:
                raise interrupted

    def _withdraw(self):
        if self.offer:
            self.offer = ""
            self.observer._push_to_clients(OFFER, "")

    async def _settle(self, expected):
        end = self.count + 2
        while self.count < end:
            self._check()
            _require(self.actual == expected, "MON readback mismatch")
            await asyncio.sleep(.02)
        self._check()
        _require(self.actual == expected, "MON readback mismatch")
