# SPDX-License-Identifier: GPL-2.0-only
"""Passive reads of the cold Twin MkII DUO driver's cached ALSA panel."""
from pathlib import Path
import re
import time

from hardware import monitor_hw_to_tapered
from panel_twin_mkii import TwinMkII

PROFILES = {TwinMkII.model: TwinMkII}
SOUND = Path("/sys/class/sound")
ASOUND = Path("/proc/asound")
PARAMETER = Path("/sys/module/ua_apollo/parameters/mkii_duplex_bdf")
PANEL_TIMEOUT_NS = 1_000_000_000


def decode(text):
    """Decode values for replay. Only Panel.poll establishes live freshness."""
    return _snapshot(text)[:3]


def _snapshot(text):
    """Decode one snapshot, including its optional driver age bound."""
    rows = {}
    for line in text.splitlines():
        # Require a single unambiguous row for each reading. Numbered
        # input rows use the physical channel, independent of stereo pairing.
        parts = line.split()
        if not parts:
            raise ValueError("empty mixer readback row")
        name = parts[0]
        if name in ("input", "switches") and len(parts) > 1:
            name += " " + parts[1]
        if name in rows:
            raise ValueError(f"duplicate mixer readback field {name}")
        rows[name] = line

    def fields(name, pattern, convert=int):
        match = re.fullmatch(name + r"[ \t]+" + pattern, rows.pop(name, ""), re.ASCII)
        if not match:
            raise ValueError(f"invalid or missing mixer readback field {name}")
        return tuple(map(convert, match.groups()))

    generation, = fields("readback", r"generation ([1-9][0-9]{0,19})")
    if generation >= 1 << 64:
        raise ValueError("invalid mixer readback generation")
    sample_ns = None
    if "panel" in rows:
        sample_ns, = fields("panel", r"sample_ns (0|[1-9][0-9]{0,19})")
        if sample_ns >= 1 << 64:
            raise ValueError("invalid panel sample_ns")
    mute_since = outputs_since = 0
    manual = None
    if "mute" in rows and "outputs" in rows:
        raise ValueError("conflicting Twin control profiles")
    if "mute" in rows:
        mute_since, = fields("mute", r"since (0|[1-9][0-9]{0,19})")
        if mute_since > generation:
            raise ValueError("invalid mute baseline generation")
    if "outputs" in rows:
        outputs_since, manual = fields(
            "outputs", r"since (0|[1-9][0-9]{0,19}) manual (0|[1-9][0-9]{0,19})")
        if (outputs_since > generation or manual > generation or
                (outputs_since and not 0 < manual <= outputs_since)):
            raise ValueError("invalid output baseline generation")
    mon, mute, dim, mono = fields("monitor", r"raw (\d{1,3}) mute ([01]) dim ([01]) mono ([01])")
    hp, talk = fields("headphone", r"raw (\d{1,3}) talk ([01])")
    if max(mon, hp) > 192:
        raise ValueError("invalid output level")
    alt, = fields("altmon_select", "([0-3])")
    sends = "sends" in rows
    route, = fields("direct", "monitor (off|input1|input2|both|unknown)" if sends
                    else "monitor (off|unknown)", str)
    focus, = fields("headphone_focus", "(unset|monitor|headphone)", str)
    selected, = fields("selected_input", "([0-7])")
    if focus == "unset" and selected >= 2:
        raise ValueError("invalid Twin panel selection")
    values = dict(monitor_mute=bool(mute), monitor_dim=bool(dim), monitor_mono=bool(mono),
                  monitor_level_raw=mon, monitor_level_tapered=monitor_hw_to_tapered(mon),
                  hp1_level_raw=hp, talkback_active=bool(talk), altmon_selection=alt,
                  direct_monitor=route, front_panel_focus=focus, front_panel_input=selected)
    for i in range(2):
        line, phantom, gain, hiz = fields(
            f"input {i+1}", r"line ([01]) phantom ([01]) gain (\d{1,2}) hiz1 ([01])")
        if gain != 0 and not 10 <= gain <= 65:
            raise ValueError("invalid preamp gain")
        # Both rows repeat input 1's one physical front jack.
        if i and values["preamp_0_hiz"] != bool(hiz):
            raise ValueError("inconsistent Hi-Z")
        values["preamp_0_hiz"] = bool(hiz)
        pad, lowcut, phase, link = fields(
            f"switches {i+1}", "pad ([01]) lowcut ([01]) phase ([01]) link ([01])")
        prefix = f"preamp_{i}_"
        values[prefix + "gain"] = gain
        for key, value in (("micline", line), ("48v", phantom), ("pad", pad),
                           ("lowcut", lowcut), ("phase", phase), ("link", link)):
            values[prefix + key] = bool(value)
    gain_mask = None
    if "gains" in rows:
        gain_mask, *codes = fields("gains", r"mask ([0-3]) raw (0|[1-9]\d?) (0|[1-9]\d?)")
        if manual is None or (gain_mask and not outputs_since):
            raise ValueError("gain eligibility requires output evidence")
        for i, code in enumerate(codes):
            prefix = f"preamp_{i}_"
            db = min(code + 9, 65) if code else 0
            if code > 63 or values[prefix + "gain"] != db:
                raise ValueError("inconsistent raw preamp gain")
            if gain_mask & (1 << i) and (code > 56 or not (code or values[prefix + "micline"])):
                raise ValueError("invalid gain eligibility")
            values[prefix + "gain_raw"] = code
    # Older preamp drivers publish gains alone. Never infer permission
    # from the displayed source, gain or monitor state.
    if sends and not {"relays", "link"} <= rows.keys():
        raise ValueError("send status requires the mixer profile")
    relay_mask = 0
    if "relays" in rows:
        relay_mask, = fields("relays", r"mask ([0-9]|1[0-5])")
        if gain_mask is None:
            raise ValueError("relay eligibility requires gain evidence")
        if relay_mask and (gain_mask != 3 or relay_mask & ~TwinMkII.possible_relays(values)):
            raise ValueError("invalid relay eligibility")
    link_eligible = None
    if "link" in rows:
        link_eligible, = fields("link", "eligible ([01])")
        if gain_mask is None:
            raise ValueError("link eligibility requires gain evidence")
        if link_eligible and (not outputs_since or not TwinMkII.possible_link(values)
                              or gain_mask != (0 if values["preamp_0_link"] else 3)):
            raise ValueError("invalid link eligibility")
    revision, eligible = 0, False
    if sends:
        revision, eligible = fields("sends", r"revision ([1-9]\d{0,19}) eligible ([01])")
        if (revision >= 1 << 64 or (route == "unknown" and outputs_since)
                or (eligible and not TwinMkII.possible_send(values))):
            raise ValueError("invalid send status")
    lanes = fields("meter", r"words ([0-9a-f]{8}) ([0-9a-f]{8})", lambda word: int(word, 16))
    if rows.keys() - {"low_noise", "temperature_raw", "analog_board_id"}:
        raise ValueError("unexpected mixer readback format")
    return (generation, values, lanes, sample_ns, mute_since, outputs_since, manual,
            gain_mask, relay_mask, link_eligible, revision, bool(eligible))


class Panel:
    """One card binding. A failed poll ends the observation session."""
    model = TwinMkII.model

    def __init__(self, card):
        if type(card) is not int or card < 0:
            raise ValueError("expected an ALSA card number")
        self.bdf = PARAMETER.read_text().strip()
        if not re.fullmatch(r"[a-f0-9]{4}:[a-f0-9]{2}:[01][a-f0-9]\.[0-7]", self.bdf):
            raise ValueError("expected the opt-in Twin MkII DUO profile")
        self.device = SOUND / f"card{card}" / "device"
        self.path = ASOUND / f"card{card}" / "mixer_state"
        self.identity = self.binding()
        self.generation = 0
        self.sample_ns = 0
        self.mute_since = self.outputs_since = self.manual_generation = 0
        self.gain_mask = self._gain_page = None
        self.relay_mask = 0
        self.link_eligible = None
        self.send_revision = 0
        self.send_eligible = False
        self._active_revision = 0
        self.started_ns = None

    def binding(self):
        target = self.device.resolve(strict=True)
        # ua_mkii_claim_cold_probe checks DSP count, firmware, FPGA and
        # boot words before this profile can register its ALSA card.
        if (target.name != self.bdf or PARAMETER.read_text().strip() != self.bdf or
                (target / "driver").resolve(strict=True).name != "ua_apollo"):
            raise ValueError("panel device changed")
        ids = tuple((target / name).read_text().strip() for name in
                    ("vendor", "device", "subsystem_vendor", "subsystem_device"))
        if ids != ("0x1a00", "0x0002", "0x1a00", "0x000d"):
            raise ValueError("unexpected Twin MkII PCI identity")
        return target.stat().st_ino, self.path.stat().st_ino, PARAMETER.stat().st_ino

    def poll(self):
        if self.started_ns is None:
            self.started_ns = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        if self.binding() != self.identity:
            raise ValueError("panel replaced")
        text = self.path.read_text(encoding="ascii")
        if self.binding() != self.identity:
            raise ValueError("panel replaced during read")
        now = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        if not self.generation and text == "no mixer readback yet\n":
            if now - self.started_ns >= PANEL_TIMEOUT_NS:
                raise ValueError("panel readback stalled")
            return None
        (generation, values, lanes, sample_ns, mute_since, outputs_since, manual, gain_mask,
         relay_mask, link_eligible, revision, eligible) = _snapshot(text)
        if sample_ns is None:
            raise ValueError("panel sample_ns missing from driver, need a timed Twin MkII readback")
        if generation < self.generation:
            raise ValueError("panel restarted")
        # A late driver service can drain an old sample into a new
        # generation. Bound its age by the previous readback request.
        if generation == 1 and sample_ns == 0 and not self.sample_ns:
            if now - self.started_ns >= PANEL_TIMEOUT_NS:
                raise ValueError("panel readback stalled")
            self.generation = generation
            return None
        if not sample_ns or not 0 <= now - sample_ns < PANEL_TIMEOUT_NS:
            raise ValueError("stale or invalid panel sample_ns")
        # Lack of output evidence withdraws control while leaving valid
        # passive samples readable. Never forget a previous manual change.
        if manual is None:
            manual = self.manual_generation
        if manual < self.manual_generation:
            raise ValueError("inconsistent manual change generation")
        # A DSP pair can complete between physical panel refreshes. The
        # initial idle binding can appear (or go away) without a send.
        if self.sample_ns and bool(revision) != bool(self.send_revision):
            raise ValueError("panel control profile changed")
        if revision < self.send_revision:
            raise ValueError("send revision went backwards")
        previous = self._gain_page
        if revision and previous is not None:
            old, new = previous["direct_monitor"], values["direct_monitor"]
            # Lost evidence is a withdrawal, even before a lease worker
            # has finished. It can never turn an active route into OFF.
            idle = old == "unknown" and new == "off" and self._active_revision != revision
            if old != new and revision == self.send_revision and new != "unknown" and not idle:
                raise ValueError("send changed without a new revision")
        if revision and values["direct_monitor"] in ("input1", "input2", "both"):
            self._active_revision = revision
        if generation == self.generation:
            if sample_ns != self.sample_ns:
                raise ValueError("panel timestamp changed without a new generation")
            changed = previous is not None and values != previous
            if gain_mask is not None and changed and (
                    not revision or values != dict(previous, direct_monitor=values["direct_monitor"])):
                raise ValueError("panel values changed without a new generation")
            if manual != self.manual_generation:
                # The in-flight gain writer can observe a peer lose ownership
                # after this page was published. It can only fence the current
                # generation, never change the sample or grant another edit.
                if self._gain_page is None or outputs_since or gain_mask != 0 or manual != generation:
                    raise ValueError("inconsistent manual change generation")
                self.manual_generation = manual
            # STOP can withdraw eligibility even before a new page arrives.
            if not mute_since:
                self.mute_since = 0
            transition = revision != self.send_revision or (revision != 0 and changed)
            if (transition or outputs_since != self.outputs_since or gain_mask != self.gain_mask
                    or relay_mask != self.relay_mask or link_eligible != self.link_eligible):
                self.outputs_since = 0
                self.gain_mask = None if gain_mask is None else 0
                self.relay_mask = 0
                self.link_eligible = None if link_eligible is None else 0
            self.send_revision = revision
            self.send_eligible &= eligible and not transition
            if transition:
                self._gain_page = values
                return values, None
            return None
        if sample_ns <= self.sample_ns:
            raise ValueError("panel timestamp did not advance")
        first = not self.generation
        self.generation, self.sample_ns = generation, sample_ns
        self.mute_since = mute_since
        self.outputs_since, self.manual_generation = outputs_since, manual
        # A busy ioctl can temporarily suppress the mask on an unchanged page.
        self.gain_mask = gain_mask
        self.relay_mask = relay_mask
        self.link_eligible = link_eligible
        self.send_revision, self.send_eligible = revision, eligible
        self._gain_page = values if gain_mask is not None else None
        return None if first else (values, lanes)
