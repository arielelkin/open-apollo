# SPDX-License-Identifier: GPL-2.0-only
"""Session intent and the Twin MkII's short, process-bound DSP send lease."""
import asyncio
import logging
import time

from panel_alsa import OUTPUT_MAX_AGE_NS, OUTPUT_TIMEOUT_NS
from panel_twin_mkii import TwinMkII


PAIRS = (("monitor1", "imute1"), ("monitor2", "imute2"))
ROUTES = ("off", "input1", "input2", "both")
RENEW = 23


def effective(settings):
    return sum(1 << i for i, (listen, mute) in enumerate(PAIRS)
               if settings[listen] and not settings[mute])


class PanelSends:
    """Only the observer that confirmed an ON may keep that route alive."""

    def __init__(self, observer, actions):
        self.paths = {}
        for base, pair in zip(observer.profile.inputs, PAIRS, strict=True):
            for name, key in zip(("InputMonitoring", "MonitorMute"), pair):
                path = f"{base}/{name}"
                self.paths[key] = path
                actions[path + "/value"] = key
                observer.state.add_runtime_property(
                    path, dict(type="bool", value=False, readonly=True))
                observer.state.get_prop_dict(path)["panel_session"] = True
        self.settings = dict.fromkeys(self.paths, False)
        self.revision = self.expires = 0
        self.renewal = None
        self.stopping = False

    def available(self, source, values):
        return (source.send_eligible and source.gain_mask == 3 and
                TwinMkII.possible_send(values) and
                values["direct_monitor"] == ROUTES[effective(self.settings)])

    def owns(self, source, now):
        return (0 < self.expires and now < self.expires and
                source.send_revision == self.revision and source.send_eligible)

    def commit(self, observer, key, value, deadline):
        # The second ON never renews the first. OFF of the last send
        # terminates the lease. A silent intent change does neither.
        before = effective(self.settings)
        self.settings[key] = bool(value)
        after = effective(self.settings)
        if not after:
            self.expires = 0
        elif not before:
            self.expires = deadline
        self.revision = observer.source.send_revision
        observer._publish(self.paths[key], bool(value))

    def schedule(self, owner, now):
        if (self.renewal is None and self.owns(owner.observer.source, now)
                and self.expires - now <= OUTPUT_TIMEOUT_NS * 2 // 3):
            # Renew against a fresh generation even when no knob has moved.
            # User gestures stay pinned to the original offer generation.
            self.renewal = asyncio.create_task(self._renew(
                owner, owner.observer.source.generation, now + OUTPUT_TIMEOUT_NS))

    async def _renew(self, owner, generation, deadline):
        # A newly reserved edit waits for this one ALSA operation. It
        # must still satisfy its original dispatch deadline afterwards.
        try:
            ok = await asyncio.to_thread(owner._dispatch, RENEW, effective(self.settings), deadline, generation)
            if ok is True:
                self.expires = deadline
        except Exception:
            owner.invalid = True
            owner.withdraw()
            logging.exception("Input monitoring lease could not be verified.")
        finally:
            self.renewal = None

    def release(self, source, write, now):
        """Clean exit only, after asyncio.run joined every possible writer.

        Wait for a new eligible page between OFF commands. Never retry
        a rejected send, adopt an existing send or clear through changed
        ownership. On an uncertain exit the driver's expiry remains armed.
        """
        mask = effective(self.settings)
        if not mask or not self.owns(source, now()):
            return
        revision = self.revision
        limit = min(self.expires, now() + OUTPUT_MAX_AGE_NS)
        while now() < limit:
            sample = source.poll()
            if sample is None or sample[1] is None or not source.outputs_since:
                time.sleep(.01)
                continue
            values = sample[0]
            if (source.send_revision != revision or values["direct_monitor"] != ROUTES[mask]
                    or not source.send_eligible or now() >= limit):
                break
            if not mask:
                return
            op = 3 if mask & 1 else 4
            self.stopping = True
            try:
                if write(op, 0, source.generation, now() + OUTPUT_TIMEOUT_NS) is not True:
                    break
            finally:
                self.stopping = False
            mask &= mask - 1
            revision += 2
        raise OSError("Unconfirmed monitor withdrawal on exit. Driver expiry remains armed.")
