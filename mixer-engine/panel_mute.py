# SPDX-License-Identifier: GPL-2.0-only
"""Opt-in local MON mute. Only the private mixer connection can issue a guarded SET."""
import asyncio
import logging
import re
import secrets
import time

from panel_alsa import OUTPUT_TIMEOUT_NS, fresh_dispatch
from panel_readback import PANEL_TIMEOUT_NS
from panel_socket import LocalMonitor, run_with_monitor
from panel_twin_mkii import TwinMkII


def _now():
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


class PanelMute(LocalMonitor):
    profile_type = TwinMkII
    metadata = dict(panel_backend=TwinMkII.control_backend, panel_mute_only=True)
    pattern = re.compile(rb"[0-9a-f]{32} mute 1\n")

    def __init__(self, observer, path, write, *, engine=False):
        super().__init__(observer, path, write)
        self.engine = engine
        if engine:
            self.metadata = dict(panel_backend="engine-v1", panel_mute_only=True)
            self.property = observer.profile.mon + "/Mute"
            observer.state.get_prop_dict(self.property)["panel_action"] = "mute-on"
        self.task = None
        self.pending = None
        self.dispatched = None

    def check_offer(self):
        if not self.observer.source.mute_since:
            self.withdraw()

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

    def _reserve(self, offer, deadline):
        """Consume the exact observation before handing the only write to a worker."""
        observer = self.observer
        now = _now()
        if self.dispatched == offer:
            return "unknown"
        if (self.busy or self.invalid or observer._closing or not observer.server
                or not observer.server.is_serving() or not self.offer or self.offer != offer
                or not 0 < observer.source.mute_since <= self.generation
                or not 0 <= now - observer.source.sample_ns < PANEL_TIMEOUT_NS
                or not fresh_dispatch(now, deadline)):
            return "declined"
        self.busy = True
        self.idle.clear()
        self.dispatched = offer
        self.withdraw()
        return None

    def output_ready(self):
        source = self.observer.source
        return (not self.invalid and not self.observer._closing
                and 0 < source.mute_since <= self.generation
                and 0 <= _now() - source.sample_ns < PANEL_TIMEOUT_NS)

    def _dispatch(self, deadline):
        if not self.output_ready() or not fresh_dispatch(_now(), deadline):
            return False
        return self.write(self.generation, deadline)

    async def _apply(self, deadline):
        try:
            wrote = await asyncio.to_thread(self._dispatch, deadline)
            if wrote is False:
                self.dispatched = None
                return "declined"
            if wrote is not True:
                raise OSError("no driver receipt")
            self.completed = _now()
            self.expected = dict(self.baseline, monitor_mute=True)
            self.pending = asyncio.get_running_loop().create_future()
            limit = min(deadline, self.completed + PANEL_TIMEOUT_NS)
            matched = await asyncio.wait_for(self.pending, (limit - self.completed) / 1e9)
            if not matched or self.invalid or self.observer._closing or _now() >= limit:
                raise OSError("panel changed during MON mute")
            return "applied"
        except BaseException:
            self.invalid = True
            logging.exception("MON mute unconfirmed. Further writes disabled.")
            raise
        finally:
            self.pending = None
            self.busy = False
            self.idle.set()

    async def _request(self, writer, match, accepted):
        # Compatibility with the original single-command client.
        line = match[0]
        deadline = _now() + OUTPUT_TIMEOUT_NS
        outcome = self._reserve(line[:-3].decode("ascii"), deadline) or await self._apply(deadline)
        if outcome != "unknown":
            writer.write(outcome.encode("ascii") + b" " + line)
            await writer.drain()

    def submit(self, client, cmd):
        """Only reached on a peer-checked engine connection."""
        params = cmd.raw_params
        def receipt(outcome):
            if client.closed:
                return
            if outcome == "applied":
                self.observer._send_response(client, cmd.path, True, params)
            else:
                self.observer._send_engine_error(client, cmd.path, "openapollo.panel_" + outcome, params)

        if (cmd.path != self.property + "/value" or cmd.value is not True
                or params.keys() != {"func_id", "if_panel", "expected", "until_ns"}
                or any(not isinstance(value, str) for value in params.values())
                or params["expected"] != "false"
                or not re.fullmatch("[0-9a-f]{32}", params["if_panel"])
                or not re.fullmatch("[1-9][0-9]{0,18}", params["until_ns"])
                or not re.fullmatch("[1-9][0-9]{0,18}", params["func_id"])):
            receipt("declined")
            return
        deadline = int(params["until_ns"])
        if deadline - OUTPUT_TIMEOUT_NS < client.panel_since:
            receipt("declined")
            return
        refused = self._reserve(params["if_panel"] + " mute", deadline)
        if refused:
            receipt(refused)
            return

        async def finish():
            try:
                outcome = await self._apply(deadline)
            except Exception:
                outcome = "unknown"
            receipt(outcome)

        self.task = asyncio.create_task(finish())


async def run_with_mute(observer, path, write):
    await run_with_monitor(PanelMute(observer, path, write))
