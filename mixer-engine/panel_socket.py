# SPDX-License-Identifier: GPL-2.0-only
"""Private, same-UID socket lifetime shared by local panel controllers."""
import asyncio
import errno
import os
import re
import signal
import socket
import stat
import struct
import sys

from panel_alsa import OUTPUT_TIMEOUT_NS


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _peer_uid(writer):
    peer = writer.get_extra_info("socket")
    _, uid, _ = struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    return uid


class LocalMonitor:
    """One same-UID listener, installed before the read-only observer starts."""

    property_path = "/devices/0/PanelControls"

    def __init__(self, observer, path, write, *, engine=False):
        self.engine = engine
        if engine:
            self.metadata = dict(self.metadata, panel_backend="engine-v1")
        self.task = None
        self.offer = ""
        self.write = write
        self.observer = observer
        self.path = path
        self.server = None
        self.peers = set()
        self.invalid = False
        self.busy = False
        self.idle = asyncio.Event()
        self.idle.set()

    def _offer(self, value):
        self.offer = value
        self.observer._publish(self.property_path, value)

    def withdraw(self):
        if self.offer:
            self._offer("")

    def submit(self, client, cmd):
        """Reserve synchronously on the peer-checked engine, then keep reading."""
        params = cmd.raw_params
        sent = False

        def receipt(outcome, successor=None):
            nonlocal sent
            sent = True
            if client.closed:
                return
            if outcome == "applied":
                reply = dict(params, next_panel=successor) if successor else params
                self.observer._send_response(client, cmd.path, cmd.value, reply)
            else:
                self.observer._send_engine_error(client, cmd.path, "openapollo.panel_" + outcome, params)

        if (params.keys() != {"func_id", "if_panel", "expected", "until_ns"}
                or any(not isinstance(value, str) for value in params.values())
                or not re.fullmatch("[0-9a-f]{32}", params["if_panel"])
                or not re.fullmatch("[1-9][0-9]{0,18}", params["until_ns"])
                or not re.fullmatch("[1-9][0-9]{0,18}", params["func_id"])):
            receipt("declined")
            return
        deadline = int(params["until_ns"])
        if deadline - OUTPUT_TIMEOUT_NS < client.panel_since:
            # A consumed grant could have run on a previous connection or
            # even under a previous owner. Only a live grant proves refusal.
            receipt("declined" if self.offer.startswith(params["if_panel"] + " ") else "unknown")
            return
        refused = self._reserve_engine(cmd, deadline)
        if refused:
            receipt(refused)
            return

        async def drain():
            await client.writer.drain()
            if client.closed:
                raise OSError("panel peer disconnected")

        async def finish():
            try:
                await self._finish(deadline, receipt, drain)
            except Exception:
                # A failed drain must never queue a second receipt.
                if not sent:
                    receipt("unknown")

        self.task = asyncio.create_task(finish())

    async def _accept(self, reader, writer):
        self.peers.add(writer)
        try:
            # A failed command retires write authority. The shared engine
            # must still accept new read-only observers until shutdown.
            if ((self.invalid and not self.engine) or self.observer._closing
                    or not self.server or not self.server.is_serving()
                    or _peer_uid(writer) != os.getuid()):
                return
            if self.engine:
                await self.observer._handle_text_client(reader, writer, local=True)
                return
            accepted = self.offer

            async def read_request():
                match = self.pattern.fullmatch(await reader.readuntil(b"\n"))
                if match and not await reader.read(1):
                    return match

            match = await asyncio.wait_for(read_request(), .5)
            if match and not self.invalid:
                await self._request(writer, match, accepted)
        except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError,
                asyncio.TimeoutError):
            pass  # An empty receipt never constitutes a confirmation.
        finally:
            self.peers.discard(writer)
            writer.close()

    async def __aenter__(self):
        st = self.path.parent.lstat()
        _require(os.getuid() == os.geteuid() != 0 and stat.S_ISDIR(st.st_mode)
                 and st.st_uid == os.getuid() and stat.S_IMODE(st.st_mode) == 0o700
                 and self.path.is_absolute() and self.path.parent.resolve() == self.path.parent,
                 "expected a private, owned runtime directory")
        o = self.observer
        _require(not self.invalid and o.monitor is None and not o._closing
                 and not o.server and type(o.profile) is self.profile_type
                 and o.source.model == self.profile_type.model,
                 "attach once before starting the matching panel observer")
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
            # We own cleanup even on 3.13+, after any active operation drains.
            cleanup = {"cleanup_socket": False} if sys.version_info >= (3, 13) else {}
            self.server = await asyncio.start_unix_server(
                self._accept, sock=sock, limit=65536 if self.engine else 96,
                backlog=4, start_serving=False, **cleanup)
            # Persistent clients must not receive the initial, incomplete
            # tree. The observer starts this listener after the TCP bind.
            if not self.engine:
                await self.server.start_serving()
            o.state.add_runtime_property(self.property_path, {"type": "string", "value": "", "readonly": True})
            o.state.get_prop_dict(self.property_path).update(
                panel_control=True, **self.metadata)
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
        self.withdraw()
        if self.server:
            self.server.close()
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


async def run_with_monitor(monitor):
    observer = monitor.observer
    loop = asyncio.get_running_loop()
    stopped = False
    task = asyncio.current_task()

    def stop():
        nonlocal stopped
        # If observer.start() is already unwinding, leave the original
        # failure intact through the socket and ioctl drain.
        if not stopped and not observer._closing:
            stopped = True
            task.cancel()

    loop.add_signal_handler(signal.SIGTERM, stop)
    try:
        async with monitor:
            await observer.start()
    except asyncio.CancelledError:
        if not stopped:
            raise
    finally:
        loop.remove_signal_handler(signal.SIGTERM)
