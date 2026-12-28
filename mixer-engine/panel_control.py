# SPDX-License-Identifier: GPL-2.0-only
"""Typed local Twin operations. Never route general-purpose mixer SETs here."""
import asyncio
from dataclasses import dataclass, replace
import errno
import os
import re
import secrets
import signal
import time

import hardware
from panel_socket import LocalMonitor, _now, _peer_uid, _require
from panel_twin_mkii import TwinMkII

OPERATIONS = {"level": 1, "mute": 2, "direct1": 3, "direct2": 4, "hp": 5}
ROUTES = ("off", "input1", "input2", "on")
FIELDS = {"level": "monitor_level_raw", "mute": "monitor_mute", "hp": "hp1_level_raw"}


def capabilities(values):
    """Always allow clearing an active send, even after a physical switch."""
    route = values["direct_monitor"]
    if route not in ROUTES:
        return ()
    blocked = values["preamp_0_hiz"] or any(
        values[f"preamp_{n}_{flag}"] for n in (0, 1) for flag in ("link", "48v"))
    return tuple(key for key in OPERATIONS if not blocked or not key.startswith("direct")
                 or route in ("on", "input" + key[-1]))


def now_ns():
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


@dataclass(frozen=True)
class Receipt:
    floor: int
    count: int
    stamp: int
    busy: bool

    def current(self, generation):
        return not self.busy and self.floor <= generation and 0 <= now_ns() - self.stamp < 200_000_000


def receipt(text):
    """These rows belong to one cached driver snapshot, including during a write."""
    def row(prefix, pattern):
        rows = re.findall(rf"^[ \t]*{prefix}\b.*$", text, re.M)
        match = len(rows) == 1 and re.fullmatch(prefix + " " + pattern, rows[0], re.ASCII)
        _require(match, "missing or invalid Twin control status")
        return tuple(map(int, match.groups()))

    attempted, published, verified, busy = row(
        "controls", r"attempted (\d+) published (\d+) verified (\d+) busy ([01]) invalid 0")
    floor, = row("panel changed", r"generation ([1-9]\d*)")
    stamp, = row("panel sample_ns", r"(\d+) words [0-9a-f]{8}(?: [0-9a-f]{8}){3}")
    _require(busy or attempted == published == verified, "unverified panel write")
    return Receipt(floor, verified, stamp, bool(busy))


@dataclass(frozen=True)
class Change:
    operation: str
    target: int
    generation: int
    deadline: int

    def expected(self, values):
        """Return the requested hardware field and value, including the other send."""
        key, value = self.operation, self.target
        if key not in capabilities(values) or type(value) is not int:
            return None
        if key in ("level", "hp"):
            if not 0 <= value <= 192:
                return None
            field = FIELDS[key]
        elif value not in (0, 1):
            return None
        elif key.startswith("direct"):
            mask = ROUTES.index(values["direct_monitor"])
            bit = 1 << (int(key[-1]) - 1)
            field, value = "direct_monitor", ROUTES[mask | bit if value else mask & ~bit]
        else:
            field, value = FIELDS[key], bool(value)
        return (field, value) if values[field] != value else None


class PanelControls(LocalMonitor):
    """One command in flight. Any ambiguous write revokes the whole session."""

    profile_type = TwinMkII
    property_path = "/devices/0/PanelControls"

    def __init__(self, observer, path, write):
        super().__init__(observer, path)
        self.write = write
        self.nonce = ""
        self.generation = 0
        self.values = self.status = None
        self.stopping = False
        self.failed = asyncio.Event()

    def _advertise(self, ready):
        self.generation = self.observer.source.generation
        self.nonce = secrets.token_hex(16) if ready and not self.stopping else ""
        offer = " ".join((self.nonce, "desktop3", *capabilities(self.values))) if self.nonce else ""
        self.observer._push_to_clients(self.property_path, offer)

    def sample(self, sample):
        source = self.observer.source
        previous = self.values
        expired = self.nonce and not self.status.current(self.generation)
        self.status = receipt(source.record)
        if sample:
            self.values = sample[0]
        if self.busy or self.invalid or self.stopping:
            return
        if self.nonce and (expired or not self.status.current(self.generation) or self.values != previous):
            self._advertise(False)
        if sample and not self.nonce and self._ready(source.generation):
            self._advertise(True)

    def _ready(self, generation):
        return (not self.invalid and not self.observer.closing and self.server.is_serving()
                and self.values and self.values["direct_monitor"] in ROUTES
                and self.status.current(generation))

    def _dispatch(self, change, previous, count, cleanup):
        # The worker may have waited in a queue. Re-read the same card and
        # reject a changed offer even if the polling loop hasn't caught up.
        generation, values, _, text = self.observer.source.snapshot()
        status = receipt(text)
        if (self.invalid or self.stopping != cleanup or status.count != count or
                generation < change.generation):
            return None
        if cleanup:
            # Only shutdown may use a newer page. A knob turn must not
            # strand a send, and the complete route must still match.
            if (change.operation not in ("direct1", "direct2") or change.target != 0
                    or values["direct_monitor"] != previous["direct_monitor"]):
                return None
            change = replace(change, generation=generation)
        elif values != previous:
            return None
        if not status.current(change.generation):
            return None
        try:
            self.write(change)
        except OSError as error:
            # The driver reports a stale offer or busy ownership only
            # before publication. A lost receipt is always terminal.
            if error.errno not in (errno.ESTALE, errno.EBUSY):
                raise
            return None
        return change.generation

    async def _apply(self, key, value, *, cleanup=False):
        source = self.observer.source
        generation = source.generation if cleanup else self.generation
        if self.busy or not self._ready(generation) or self.stopping != cleanup:
            return "declined"
        change = Change(key, value, generation, now_ns() + 3_000_000_000)
        target = change.expected(self.values)
        if target is None:
            return "declined"
        self.busy = True
        self.idle.clear()
        confirmed = False
        try:
            self._advertise(False)
            count = self.status.count
            # Cancelling an asyncio waiter cannot stop an ALSA call.
            # Keep the lease through repeated cancellation and loop shutdown.
            work = asyncio.get_running_loop().run_in_executor(
                None, self._dispatch, change, self.values, count, cleanup)
            interrupted = None
            while not work.done():
                try:
                    await asyncio.shield(work)
                except asyncio.CancelledError as error:
                    self.invalid = True
                    interrupted = error
            generation = work.result()
            if interrupted:
                raise interrupted
            if generation is None:
                confirmed = True
                return "declined"
            field, expected = target
            # Sends have a DSP route receipt. Only mailbox writes advance
            # attempted/published/verified. Require two new serviced samples.
            expected_count = count + int(field != "direct_monitor")
            limit = _now() + .6
            seen = 0
            last = source.generation
            while not self.invalid and _now() < limit:
                await asyncio.sleep(.01)
                if last == source.generation:
                    continue
                last = source.generation
                if not self._ready(last) or self.status.floor <= generation:
                    continue
                if self.status.count != expected_count:
                    break
                if self.values[field] != expected:
                    if field == "direct_monitor":
                        break
                    confirmed = True
                    self._advertise(True)
                    return "changed"
                seen += 1
                if seen == 2:
                    confirmed = True
                    self._advertise(True)
                    return "applied"
            return None
        finally:
            if not confirmed:
                self.invalid = True
                self.failed.set()
            self.busy = False
            self.idle.set()

    async def _accept(self, reader, writer):
        self.peers.add(writer)
        try:
            if _peer_uid(writer) != os.getuid() or len(self.peers) > 4:
                return
            nonce = self.nonce
            line = await asyncio.wait_for(reader.readuntil(b"\n"), .5)
            if await asyncio.wait_for(reader.read(1), .5):
                return
            match = re.fullmatch(rb"([0-9a-f]{32}) ([a-z0-9]+) (0|[1-9][0-9]{0,2})\n", line)
            if not match:
                return
            result = "declined"
            if match[1].decode() == nonce == self.nonce:
                result = await self._apply(match[2].decode(), int(match[3]))
            if result:
                writer.write(result.encode() + b" " + line)
                await asyncio.wait_for(writer.drain(), .5)
        except (OSError, EOFError, ValueError, RuntimeError, asyncio.LimitOverrunError, asyncio.TimeoutError):
            pass
        finally:
            self.peers.discard(writer)
            writer.close()

    async def shutdown(self):
        self.stopping = True
        self._advertise(False)
        await self.idle.wait()
        for n in (1, 2):
            _require(self._ready(self.observer.source.generation), "panel no longer current")
            if self.values["direct_monitor"] in ("on", f"input{n}"):
                result = await self._apply(f"direct{n}", 0, cleanup=True)
                _require(result == "applied", "cannot confirm direct send off")
        # A terminal driver status can change without another panel sample.
        generation, values, _, text = self.observer.source.snapshot()
        _require(receipt(text).current(generation) and values["direct_monitor"] == "off",
                 "cannot confirm both direct sends off")


async def run(observer, card, path):
    import panel_alsa

    _require(hardware.PANEL_BDF.with_name("mkii_controls").read_text().strip() == "3",
             "Twin panel control requires mkii_controls=3")
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    with panel_alsa.control(card, observer.source) as write:
        async with PanelControls(observer, path, write) as controls:
            tasks = [asyncio.create_task(coro) for coro in
                     (observer.observe(), stop.wait(), controls.failed.wait())]
            for sig in (signal.SIGINT, signal.SIGTERM):
                loop.add_signal_handler(sig, stop.set)
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                if tasks[0] in done:
                    await tasks[0]
                _require(done == {tasks[1]}, "panel session lost")
                await controls.shutdown()
            except BaseException as error:
                raise RuntimeError(f"{error}. Direct sends may still be on. Mute MON and lower HP") from error
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                for sig in (signal.SIGINT, signal.SIGTERM):
                    loop.remove_signal_handler(sig)
