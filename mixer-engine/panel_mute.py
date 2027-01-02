# SPDX-License-Identifier: GPL-2.0-only
"""Opt-in local MON mute. Engine clients still only observe the panel."""
import asyncio
import logging
import os
import re
import secrets
import signal
import time

from panel_readback import PANEL_TIMEOUT_NS
from panel_socket import LocalMonitor, _peer_uid
from panel_twin_mkii import TwinMkII


def _now():
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


async def _line(reader):
    line = await reader.readuntil(b"\n")
    if not re.fullmatch(rb"[0-9a-f]{32} mute 1\n", line) or await reader.read(1):
        return None
    return line


class PanelMute(LocalMonitor):
    property_path = "/devices/0/PanelControls"
    profile_type = TwinMkII

    def __init__(self, observer, path, write):
        super().__init__(observer, path)
        self.write = write
        self.offer = ""
        self.pending = None
        self.dispatched = None

    def _offer(self, value):
        self.offer = value
        self.observer._publish(self.property_path, value)

    def withdraw(self):
        if self.offer:
            self._offer("")

    def sample(self, values):
        """Only called on an advancing, timed panel sample, after publishing it."""
        if self.invalid:
            return
        source = self.observer.source
        if self.busy:
            if self.pending and not self.pending.done() and source.sample_ns >= self.completed:
                # The driver checks two post-acknowledgement samples. Wait until
                # the shared tree also reflects the result before replying.
                self.pending.set_result(values == self.expected)
            return
        if not source.mute_since or not self.observer.profile.can_mute(values):
            self.withdraw()
        elif not self.offer or self.generation < source.mute_since or self.baseline != values:
            # Never refresh the generation underneath an existing gesture.
            self.generation = source.generation
            self.baseline = values.copy()
            self._offer(secrets.token_hex(16) + " mute")

    async def _apply(self, line):
        observer = self.observer
        now = _now()
        if self.dispatched == line:
            # A second client could have raced with the first. Don't report
            # an unused grant when this exact token reached the driver.
            return None
        if (self.busy or self.invalid or observer._closing or not observer.server
                or not observer.server.is_serving() or not self.offer
                or not 0 < observer.source.mute_since <= self.generation
                or (self.offer + " 1\n").encode() != line
                or not 0 <= now - observer.source.sample_ns < PANEL_TIMEOUT_NS):
            return b"declined "

        self.busy = True
        self.idle.clear()
        try:
            self.dispatched = line
            self._offer("")
            wrote = await asyncio.to_thread(self.write, self.generation,
                                            now + 2_000_000_000)
            if wrote is False:
                self.dispatched = None
                return b"declined "   # No command reached the mailbox.
            if wrote is not True:
                raise OSError("no driver receipt")
            self.completed = _now()
            self.expected = dict(self.baseline, monitor_mute=True)
            self.pending = asyncio.get_running_loop().create_future()
            matched = await asyncio.wait_for(self.pending, PANEL_TIMEOUT_NS / 1e9)
            if (not matched or self.invalid or observer._closing
                    or _now() - self.completed >= PANEL_TIMEOUT_NS):
                raise OSError("panel changed during MON mute")
            return b"applied "
        except BaseException:
            # Do not advertise a new grant after an ambiguous write. Passive
            # metering and panel readback remain available.
            self.invalid = True
            logging.exception("MON mute unconfirmed. Further writes disabled.")
            raise
        finally:
            self.pending = None
            self.busy = False
            self.idle.set()

    async def _accept(self, reader, writer):
        self.peers.add(writer)
        try:
            if self.invalid or _peer_uid(writer) != os.getuid():
                return
            line = await asyncio.wait_for(_line(reader), .5)
            if line is None:
                return
            reply = await self._apply(line)
            if reply is None:
                return
            writer.write(reply + line)
            await writer.drain()
        except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError,
                asyncio.TimeoutError):
            pass  # An empty receipt never constitutes a confirmation.
        finally:
            self.peers.discard(writer)
            writer.close()


async def run_with_mute(observer, path, write):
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
        async with PanelMute(observer, path, write):
            await observer.start()
    except asyncio.CancelledError:
        if not stopped:
            raise
    finally:
        loop.remove_signal_handler(signal.SIGTERM)
