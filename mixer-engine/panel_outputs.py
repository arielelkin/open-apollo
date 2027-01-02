# SPDX-License-Identifier: GPL-2.0-only
"""Explicit Twin MkII DUO output and preamp controls on the local observer socket."""
import asyncio
import json
import logging
import re
import secrets
import time

from hardware import monitor_hw_to_tapered
from panel_alsa import OUTPUT_MAX_AGE_NS, OUTPUT_TIMEOUT_NS, fresh_dispatch
from panel_readback import PANEL_TIMEOUT_NS
from panel_socket import LocalMonitor
from panel_twin_mkii import TwinMkII


# Wire key -> guarded driver operation, decoded physical field, inclusive maximum.
OUTPUTS = {
    "level": (1, "monitor_level_raw", 192),
    "mute": (2, "monitor_mute", 1),
    "hp": (5, "hp1_level_raw", 192),
    "dim": (6, "monitor_dim", 1),
    "mono": (7, "monitor_mono", 1),
}
# One mask bit enables all three operations on that physical input.
PREAMPS = (
    {"Gain": "gain1", "LowCut": "lowcut1", "Phase": "phase1"},
    {"Gain": "gain2", "LowCut": "lowcut2", "Phase": "phase2"},
)
GAINS = {
    "gain1": (8, "preamp_0_gain", 65),
    "gain2": (9, "preamp_1_gain", 65),
}
ACTIONS = {
    **OUTPUTS, **GAINS,
    "lowcut1": (12, "preamp_0_lowcut", 1),
    "lowcut2": (13, "preamp_1_lowcut", 1),
    "phase1": (14, "preamp_0_phase", 1),
    "phase2": (15, "preamp_1_phase", 1),
}


def _now():
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


def _raw_value(key, text, *, expected=False):
    if key in GAINS:
        if expected and text == "0.0":
            return 0
        if re.fullmatch(r"(?:[1-5][0-9]|6[0-5])\.0", text):
            return int(text[:-2])
        return None
    if key in ("level", "hp"):
        if re.fullmatch(r"(?:0\.0|-0\.5|-[1-9][0-9]?\.[05])", text) and float(text) >= -96:
            return 192 + int(2 * float(text))
        return None
    return {"true": 1, "false": 0}.get(text)


class PanelOutputs(LocalMonitor):
    profile_type = TwinMkII
    metadata = dict(panel_backend="engine-v1")

    def __init__(self, observer, path, write, *, preamps=False):
        super().__init__(observer, path, write)
        self.preamps = preamps
        self.gain_mask = None
        mon = observer.profile.mon
        self.actions = {
            mon + "/CRMonitorLevel/value": "level",
            mon + "/Mute/value": "mute",
            observer.profile.hp + "/CRMonitorLevel/value": "hp",
            mon + "/DimOn/value": "dim",
            mon + "/MixToMono/value": "mono",
        }
        if preamps:
            for base, fields in zip(observer.profile.inputs, PREAMPS, strict=True):
                for name, key in fields.items():
                    self.actions[f"{base}/preamps/0/{name}/value"] = key
        for path, action in self.actions.items():
            observer.state.get_prop_dict(path)["panel_action"] = action
        self.sample_ns = 0
        self.first_grant_ns = None
        self.pending = None
        self.dispatched = {}

    def _live(self, now):
        o = self.observer
        return (not self.invalid and not o._closing
                and self.server is not None and self.server.is_serving()
                and o.server is not None and o.server.is_serving()
                and 0 <= now - self.sample_ns < OUTPUT_MAX_AGE_NS)

    def check_offer(self):
        """A stalled page or a STOP can revoke a grant without a new sample."""
        if not self._live(_now()) or not self.observer.source.outputs_since:
            self.withdraw()
            if self.busy and (not self.started or self.confirmations):
                self.lost = True

    def _grant(self, values, nonce):
        if self.first_grant_ns is None:
            self.first_grant_ns = _now()
        self.baseline = values.copy()
        self.generation = self.observer.source.generation
        keys = list(OUTPUTS)
        if self.preamps:
            self.gain_mask = self.observer.source.gain_mask
            for i, fields in enumerate(PREAMPS):
                if self.gain_mask & (1 << i):
                    keys.extend(fields.values())
        self.offered_keys = keys
        self._offer(" ".join([nonce, "mixer" if self.preamps else "outputs", *keys]))

    def sample(self, values):
        if self.invalid:
            return
        source = self.observer.source
        now = _now()
        gap = now - self.sample_ns >= OUTPUT_MAX_AGE_NS
        self.sample_ns = source.sample_ns
        valid = (self._live(now) and source.generation < 1 << 63
                 and (not self.preamps or source.gain_mask is not None)
                 and self.observer.profile.can_control_outputs(values))
        if self.busy:
            self.lost |= gap or not valid
            self._observe(values)
        elif not valid or not source.outputs_since:
            self.withdraw()
        elif (gap or not self.offer or source.outputs_since > self.generation
              or (self.preamps and self.gain_mask != source.gain_mask)
              or self.baseline != values):
            self._grant(values, secrets.token_hex(16))

    def _observe(self, values):
        """Track the addressed field even while the worker is in the ioctl."""
        source = self.observer.source
        if not self.started:
            self.lost |= (values != self.baseline or
                          (self.preamps and self.gain_mask != source.gain_mask) or
                          not 0 < source.outputs_since <= self.generation)
            return
        # The driver records even a manual change and return between polls.
        # An independent physical edit also cancels a held knob's next step.
        physical = source.manual_generation > self.generation
        self.changed |= physical
        # A busy driver suppresses all capabilities until the post completes.
        if self.preamps and source.outputs_since and self.gain_mask != source.gain_mask:
            self.changed = True
        if all(values[k] == self.target[k] for k in self.fields):
            self.seen = True
            self.changed |= values != self.target
        elif self.seen:
            self.changed = True
        else:
            self.lost |= not physical and any(values[k] != self.baseline[k] for k in self.fields)
            self.changed |= values != self.baseline
        if self.pending is None or self.sample_ns < self.completed:
            return
        self.confirmations += 1
        # A successful ioctl already observed the target twice. A later
        # physical turn can precede our first poll, even back to baseline.
        # Only the driver's independent movement marker proves that case.
        self.lost |= not (self.seen or physical) or source.outputs_since <= self.generation
        if not self.pending.done() and (self.lost or self.confirmations >= 2):
            self.pending.set_result(None)

    def output_ready(self):
        return (self._live(_now()) and not (self.busy and self.lost)
                and (not self.preamps or self.gain_mask == self.observer.source.gain_mask)
                and 0 < self.observer.source.outputs_since <= self.generation)

    def _dispatch(self, operation, target, deadline):
        # The executor may have queued us across suspend, withdrawal or exit.
        if not self.output_ready() or not fresh_dispatch(_now(), deadline):
            return False
        self.started = True
        return self.write(operation, target, self.generation, deadline)

    def _reserve_engine(self, cmd, deadline):
        key = self.actions.get(cmd.path)
        if not key:
            return "declined"
        before = _raw_value(key, cmd.raw_params["expected"], expected=True)
        target = _raw_value(key, json.dumps(cmd.value))
        if before is None or target is None:
            return "declined"
        return self._reserve(cmd.raw_params["if_panel"], key, before, target, deadline)

    def _reserve(self, nonce, key, before, target, deadline):
        _, field, maximum = ACTIONS[key]
        attempt = nonce, key, before, target, deadline
        now = _now()
        # We can rule out a dispatch only within this owner's history.
        # An earlier owner might have issued this exact, still-live request.
        current = self.offer.startswith(nonce + " ")
        early = self.first_grant_ns is None or deadline - OUTPUT_TIMEOUT_NS < self.first_grant_ns
        if attempt in self.dispatched or (not current and (early or deadline <= now)):
            return "unknown"
        if (self.busy or early or not current or key not in self.offered_keys
                or before != self.baseline[field] or target > maximum or target == before
                or not self.output_ready() or not fresh_dispatch(now, deadline)):
            # A client treats even a declined gesture as consumed. A new
            # sample can offer the unchanged baseline for a new action.
            if current and not self.busy:
                self.withdraw()
            return "declined"

        self.target = self.baseline.copy()
        self.target[field] = bool(target) if maximum == 1 else target
        if key == "level":
            self.target["monitor_level_tapered"] = monitor_hw_to_tapered(target)
        elif key in GAINS:
            self.target[field + "_raw"] = target - 9
        self.fields = [k for k in self.target if self.target[k] != self.baseline[k]]
        self.dispatched = {k: v for k, v in self.dispatched.items() if v > now}
        self.attempt = attempt
        self.dispatched[attempt] = deadline
        self.started = self.lost = self.seen = self.changed = False
        self.confirmations = 0
        self.busy = True
        self.idle.clear()
        self.withdraw()
        return None

    async def _finish(self, deadline, receipt, drain):
        nonce, key, _, target, _ = self.attempt
        operation = ACTIONS[key][0]
        try:
            result = await asyncio.to_thread(self._dispatch, operation, target, deadline)
            if result is False:
                del self.dispatched[self.attempt]
                receipt("declined")
                await asyncio.wait_for(drain(), PANEL_TIMEOUT_NS / 1e9)
                return
            self.completed = _now()
            if result is not True or self.lost or not self._live(self.completed):
                raise OSError("no verified driver receipt")
            limit = min(deadline, self.completed + PANEL_TIMEOUT_NS)
            self.pending = asyncio.get_running_loop().create_future()
            await asyncio.wait_for(self.pending, (limit - self.completed) / 1e9)
            now = _now()
            if self.lost or not self._live(now) or now >= limit:
                raise OSError("output confirmation lost")
            next_nonce = secrets.token_hex(16)
            if next_nonce == nonce:
                raise OSError("output grant did not rotate")
            if self.changed:
                receipt("changed")
            else:
                receipt("applied", next_nonce)
            await asyncio.wait_for(drain(), (limit - now) / 1e9)
            # Do not publish a continuation across any intervening movement,
            # including movement while the reply was draining.
            now = _now()
            if self.lost or not self._live(now) or now >= limit:
                raise OSError("output receipt lost")
            if not self.changed:
                self._grant(self.target, next_nonce)
        except BaseException:
            # A client can disappear while reading a definite refusal.
            # Only an operation that may have reached the device is ambiguous.
            if self.attempt in self.dispatched:
                self.invalid = True
                logging.exception("Output unconfirmed. Further writes disabled.")
            raise
        finally:
            self.pending = None
            self.busy = False
            self.idle.set()
