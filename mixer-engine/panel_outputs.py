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
SOURCES = ("source1", "source2")
PADS = ("pad1", "pad2")
RELAY_MOTION = {"hp1_level_raw", "front_panel_focus", "front_panel_input"}
# Linking changes no monitor routing. Physical output movement cancels a
# continuation, but two matching link samples still prove the paired edit.
LINK_MOTION = RELAY_MOTION | {
    "monitor_level_raw", "monitor_level_tapered", "monitor_mute", "monitor_dim", "monitor_mono",
    "preamp_0_gain", "preamp_1_gain", "preamp_0_gain_raw", "preamp_1_gain_raw",
}
ACTIONS = {
    **OUTPUTS, **GAINS,
    "lowcut1": (12, "preamp_0_lowcut", 1),
    "lowcut2": (13, "preamp_1_lowcut", 1),
    "phase1": (14, "preamp_0_phase", 1),
    "phase2": (15, "preamp_1_phase", 1),
    "source1": (16, "preamp_0_micline", 1),
    "source2": (17, "preamp_1_micline", 1),
    "pad1": (18, "preamp_0_pad", 1),
    "pad2": (19, "preamp_1_pad", 1),
    "link1": (20, "preamp_0_link", 1),
}


def _now():
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


def _raw_value(key, text, *, expected=False):
    if key in SOURCES:
        # The URL carries a bare name. The SET payload is a JSON string.
        if expected:
            return {"Mic": 0, "Line": 1}.get(text)
        return {'"Mic"': 0, '"Line"': 1}.get(text)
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
        self.masks = None
        mon = observer.profile.mon
        self.actions = {
            mon + "/CRMonitorLevel/value": "level",
            mon + "/Mute/value": "mute",
            observer.profile.hp + "/CRMonitorLevel/value": "hp",
            mon + "/DimOn/value": "dim",
            mon + "/MixToMono/value": "mono",
        }
        if preamps:
            self.actions[observer.profile.inputs[0] + "/Stereo/value"] = "link1"
            for base, fields, source, pad in zip(
                    observer.profile.inputs, PREAMPS, SOURCES, PADS, strict=True):
                for name, key in fields.items():
                    self.actions[f"{base}/preamps/0/{name}/value"] = key
                self.actions[f"{base}/IOType/value"] = source
                self.actions[f"{base}/preamps/0/Pad/value"] = pad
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
            if self.busy:
                self._withdraw_dispatch()

    def _withdraw_dispatch(self):
        # A busy driver normally suppresses permissions. Once an eligible
        # target has returned, another withdrawal breaks continuation even
        # if the page was armed too early to count as a fresh confirmation.
        self.dispatch_withdrawn = True
        self.changed |= self.target_masks is not None
        self.lost |= not self.started or bool(self.confirmations)
        if self.link:
            self.lost |= self.observer.source.link_eligible is None

    def _grant(self, values, nonce):
        if self.first_grant_ns is None:
            self.first_grant_ns = _now()
        self.baseline = values.copy()
        self.generation = self.observer.source.generation
        keys = list(OUTPUTS)
        if self.preamps:
            self.masks = self._masks()
            gains, relays, link = self.masks
            for i, fields in enumerate(PREAMPS):
                if gains & (1 << i):
                    keys.extend(fields.values())
                if relays & (1 << i):
                    keys.append(SOURCES[i])
                if relays & (4 << i):
                    keys.append(PADS[i])
                if i == 0 and link:
                    keys.append("link1")
        self.offered_keys = keys
        self._offer(" ".join([nonce, "mixer" if self.preamps else "outputs", *keys]))

    def _masks(self):
        if not self.preamps:
            return None
        source = self.observer.source
        return source.gain_mask, source.relay_mask, source.link_eligible

    def _observe_masks(self, source, at_target):
        # Busy pages suppress permissions. Pin the first eligible target.
        if not self.preamps or not source.outputs_since:
            return
        current = self._masks()
        if at_target and self.target_masks is None:
            gains, relays, link = self.masks
            if self.link:
                gains = 0 if self.target["preamp_0_link"] else 3
            self.changed |= gains != source.gain_mask
            allowed = TwinMkII.possible_relays(self.baseline) ^ TwinMkII.possible_relays(self.target)
            self.changed |= bool((relays ^ source.relay_mask) & ~allowed)
            if (link is None or source.link_eligible is None
                    or TwinMkII.possible_link(self.baseline) == TwinMkII.possible_link(self.target)):
                self.changed |= link != source.link_eligible
            self.target_masks = current
        self.changed |= current != (self.target_masks if at_target else self.masks)

    def _admitted(self, source, values):
        if self.preamps and source.gain_mask is None:
            return False
        if self.observer.profile.can_control_outputs(values):
            return True
        # A linked pair requires the new preamp profile. A busy ioctl
        # suppresses permissions, but both physical bits remain measured.
        return (self.preamps and source.link_eligible is not None
                and (source.link_eligible or (self.busy and not source.outputs_since))
                and TwinMkII.possible_link(values))

    def sample(self, values):
        if self.invalid:
            return
        source = self.observer.source
        now = _now()
        gap = now - self.sample_ns >= OUTPUT_MAX_AGE_NS
        self.sample_ns = source.sample_ns
        valid = (self._live(now) and source.generation < 1 << 63
                 and self._admitted(source, values))
        if self.busy:
            self.lost |= gap or not valid
            if self.link:
                self.lost |= source.link_eligible is None
            else:
                self.lost |= values["preamp_0_link"] != self.baseline["preamp_0_link"]
            if not source.outputs_since:
                self._withdraw_dispatch()
            if self.lost:
                # Passive samples can omit the raw gain fields entirely.
                if self.pending is not None and not self.pending.done():
                    self.pending.set_result(None)
                return
            self._observe(values)
        elif not valid or not source.outputs_since:
            self.withdraw()
        elif (gap or not self.offer or source.outputs_since > self.generation
              or self.masks != self._masks()
              or self.baseline != values):
            self._grant(values, secrets.token_hex(16))

    def _observe(self, values):
        """Track the addressed field even while the worker is in the ioctl."""
        source = self.observer.source
        # ALSA can still be verifying the card after the worker starts.
        # Remember a withdrawal through its final check even if the same
        # values return. During the ioctl the driver normally suppresses
        # its offer, so this latch alone cannot invalidate confirmation.
        self.dispatch_withdrawn |= (values != self.baseline or self.masks != self._masks() or
                                    not 0 < source.outputs_since <= self.generation)
        if not self.started:
            return
        # The driver records even a manual change and return between polls.
        # An independent physical edit also cancels a held knob's next step.
        physical = source.manual_generation > self.generation
        self.changed |= physical
        at_target = all(values[k] == self.target[k] for k in self.fields)
        self._observe_masks(source, at_target)
        if self.relay or self.link:
            expected = self.target if at_target else self.baseline
            self.lost |= self.seen and not at_target
            motion = RELAY_MOTION
            if self.link:
                # Valid linked gains move together. The first unlinked
                # page may already show a turn on just one input.
                motion = LINK_MOTION
                self.lost |= any(not 1 <= values[f"preamp_{i}_gain_raw"] <= 56 for i in (0, 1))
                if not at_target:
                    self.lost |= not TwinMkII.possible_link(values)
            self.lost |= any(values[k] != expected[k] for k in expected if k not in motion)
            self.changed |= values != expected
            self.seen |= at_target
        elif at_target:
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
        self.measured = values.copy()
        # A physical turn can precede our first poll after a successful
        # ioctl. Only the driver can prove it. Relays and LINK still
        # need the exact target on both fresh samples.
        confirmed = at_target if self.relay or self.link else self.seen or physical
        self.lost |= not confirmed or source.outputs_since <= self.generation
        if not self.pending.done() and (self.lost or self.confirmations >= 2):
            self.pending.set_result(None)

    def output_ready(self):
        return (self._live(_now()) and not (self.busy and (self.lost or self.dispatch_withdrawn))
                and self.masks == self._masks()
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
        elif key == "link1":
            self.target["preamp_1_link"] = bool(target)
        self.fields = [k for k in self.target if self.target[k] != self.baseline[k]]
        self.relay = key in SOURCES or key in PADS
        self.link = key == "link1"
        self.target_masks = None
        self.dispatched = {k: v for k, v in self.dispatched.items() if v > now}
        self.attempt = attempt
        self.dispatched[attempt] = deadline
        self.dispatch_withdrawn = self.started = self.lost = self.seen = self.changed = False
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
                self._grant(self.measured, next_nonce)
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
