# SPDX-License-Identifier: GPL-2.0-only
"""Read only cached ALSA panel telemetry. Never open a PCM or control device."""
from pathlib import Path
import re
import time

import hardware
from panel_twin_mkii import TwinMkII

# A device map alone does not establish support. Each probe needs an
# explicit profile binding its sample to Console paths and meter lanes.
PROFILES = {TwinMkII.model: TwinMkII}

SOUND = Path("/sys/class/sound")
ASOUND = Path("/proc/asound")


def decode(text):
    """The isolated Twin MkII DUO proc format, including stored MIC flags."""
    if "invalid mixer readback" in text or "no mixer readback" in text:
        raise ValueError("invalid mixer readback")

    def fields(name, pattern, convert=int):
        # Count candidate rows first. A malformed second copy must not
        # leave the first one looking authoritative.
        rows = re.findall(rf"^[ \t]*{name}\b.*$", text, re.M)
        match = len(rows) == 1 and re.fullmatch(name + r"[ \t]+" + pattern, rows[0])
        if not match:
            raise ValueError(f"invalid or ambiguous panel field {name}")
        return tuple(map(convert, match.groups()))

    generation, = fields("readback", r"generation ([1-9][0-9]*)")
    mon, mute, dim, mono = fields(r"monitor[ \t]+raw", r"(\d+) mute ([01]) dim ([01]) mono ([01])")
    hp, talk = fields("headphone", r"raw (\d+) talk ([01])")
    alt, = fields("altmon_select", r"([0-3])")
    result = dict(monitor_mute=bool(mute), monitor_dim=bool(dim), monitor_mono=bool(mono),
                  talkback_active=bool(talk), altmon_selection=alt)
    # Missing or ambiguous route telemetry stays unknown. MON mute is independent.
    routes = re.findall(r"^[ \t]*direct\b.*$", text, re.M)
    route = len(routes) == 1 and re.fullmatch("direct monitor (on|off|input1|input2|changing|unknown)", routes[0])
    result["direct_monitor"] = route[1] if route else "unknown"
    focus, = fields("headphone_focus", "(unset|monitor|headphone)", str)
    selected, = fields("selected_input", "([0-7])")
    if focus == "unset" and selected >= 2:
        raise ValueError("unrecognized Twin panel selection")
    result["front_panel_input"] = selected
    result["front_panel_focus"] = focus
    for name, value in (("monitor", mon), ("hp1", hp)):
        if value > 192:
            raise ValueError("unverified output level")
        result[name + "_level_raw"] = value
        result[name + "_level_tapered"] = hardware.monitor_hw_to_tapered(value)
    for i in range(2):
        line, phantom, gain, hiz = fields(
            rf"input[ \t]+{i+1}", r"line ([01]) phantom ([01]) gain (\d+) hiz1 ([01])")
        if gain != 0 and not 10 <= gain <= 65:
            raise ValueError("invalid input gain")
        if i and result["preamp_0_hiz"] != bool(hiz):
            raise ValueError("inconsistent Hi-Z")
        result["preamp_0_hiz"] = bool(hiz)
        pad, lowcut, phase, link = fields(
            rf"switches[ \t]+{i+1}", "pad ([01]) lowcut ([01]) phase ([01]) link ([01])")
        prefix = f"preamp_{i}_"
        result[prefix + "gain"] = gain
        for key, value in (("micline", line), ("48v", phantom), ("pad", pad),
                           ("lowcut", lowcut), ("phase", phase), ("link", link)):
            result[prefix + key] = bool(value)
    lanes = fields("meter", r"words ([0-9a-f]{8}) ([0-9a-f]{8})", lambda word: int(word, 16))
    return generation, result, lanes


class Panel:
    model = TwinMkII.model

    def __init__(self, card):
        self.bdf = hardware.PANEL_BDF.read_text().strip()
        if not re.fullmatch(r"[a-f0-9]{4,8}:[a-f0-9]{2}:[01][a-f0-9]\.[0-7]", self.bdf):
            raise ValueError("expected an isolated Twin MkII DUO probe")
        self.device = SOUND / f"card{card}" / "device"
        self.path = ASOUND / f"card{card}" / "mixer_state"
        self.identity = self.binding()
        self.generation = 0
        self.last = time.monotonic()

    def binding(self):
        target = self.device.resolve(strict=True)
        if (target.name != self.bdf or hardware.PANEL_BDF.read_text().strip() != self.bdf or
                (target / "driver").resolve(strict=True).name != "ua_apollo"):
            raise ValueError("panel device changed")
        return target.stat().st_ino, self.path.stat().st_ino

    def snapshot(self):
        minimum = self.generation
        if self.binding() != self.identity:
            raise ValueError("panel replaced")
        text = self.path.read_text()
        generation, values, lanes = decode(text)
        if self.binding() != self.identity or generation < minimum:
            raise ValueError("panel restarted")
        return generation, values, lanes, text

    def poll(self):
        generation, values, lanes, text = self.snapshot()
        self.record = text
        now = time.monotonic()
        if generation == self.generation:
            if now - self.last > 1:
                raise ValueError("panel readback stalled")
            return None
        first = not self.generation
        self.last, self.generation = now, generation
        return None if first else (values, lanes)
