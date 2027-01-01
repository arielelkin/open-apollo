# SPDX-License-Identifier: GPL-2.0-only
"""Read only cached ALSA panel telemetry. Never open a PCM or control device."""
from pathlib import Path
import re
import time

from hardware import monitor_hw_to_tapered
from panel_twin_mkii import TwinMkII

# A device map alone does not establish support. Each probe needs an
# explicit profile binding its sample to Console paths and meter lanes.
PROFILES = {TwinMkII.model: TwinMkII}

SOUND = Path("/sys/class/sound")
ASOUND = Path("/proc/asound")
PARAMETER = Path("/sys/module/ua_apollo/parameters/mkii_test_bdf")


def decode(text):
    """The isolated Twin MkII DUO proc format, including stored MIC flags."""
    if "invalid mixer readback" in text or "no mixer readback" in text:
        raise ValueError("invalid mixer readback")

    def fields(name, pattern, convert=int):
        # Count candidate rows first. A malformed second copy must not
        # leave the first one looking authoritative to the live controls.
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
    # Older drivers have no route telemetry. MON mute is independent.
    routes = re.findall(r"^[ \t]*direct\b.*$", text, re.M)
    route = len(routes) == 1 and re.fullmatch("direct monitor (on|off|input1|input2|changing)", routes[0])
    result["direct_monitor"] = route[1] if route else "unknown"
    focus, = fields("headphone_focus", "(unset|monitor|headphone)", str)
    selected, = fields("selected_input", "([0-7])")
    if focus == "unset" and selected >= 2:
        raise ValueError("unrecognized Twin panel selection")
    result["front_panel_input"] = selected
    result["front_panel_focus"] = focus
    # Older builds only accept parked relay edits with MON selected.
    rows = re.findall(r"^[ \t]*relay_.*$", text, re.M | re.I)
    result["relay_preamp_focus"] = rows == ["relay_focus monitor input1 input2"]
    if rows == ["relay_mode parked_pair"]:
        result["relay_parked_pair"] = True
    elif rows and not result["relay_preamp_focus"]:
        result["relay_invalid"] = True
    for name, value in (("monitor", mon), ("hp1", hp)):
        if value > 192:
            raise ValueError("unverified output level")
        result[name + "_level_raw"] = value
        result[name + "_level_tapered"] = monitor_hw_to_tapered(value)
    # Desktop drivers can report rb[0], rb[2], rb[3], rb[6]. The displayed
    # gain clamps reserved GainC codes 57..63 to the same 65 dB as code 56.
    samples = re.findall(r"^[ \t]*panel[ \t]+sample_ns\b.*$", text, re.M)
    sample = len(samples) == 1 and re.fullmatch(
        r"panel sample_ns [0-9]+ words [0-9a-f]{8} [0-9a-f]{8} ([0-9a-f]{8}) [0-9a-f]{8}", samples[0])
    gain_word = int(sample[1], 16) if sample else 0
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
        if samples and not line and not 1 <= ((gain_word >> (6 * i)) & 0x3f) <= 56:
            result[prefix + "invalid_mic_gain"] = True
        for key, value in (("micline", line), ("48v", phantom), ("pad", pad),
                           ("lowcut", lowcut), ("phase", phase), ("link", link)):
            result[prefix + key] = bool(value)
    # Manual power needs its own driver opt-in and unambiguous raw gains.
    # Missing or malformed evidence leaves ordinary panel readback intact.
    rows = re.findall(r"^[ \t]*phantom_.*$", text, re.M | re.I)
    if (rows == ["phantom_mode manual"] and result.get("relay_parked_pair") and sample
            and all(((gain_word >> (6 * i)) & 0x3f) + 9 == result[f"preamp_{i}_gain"] for i in range(2))):
        result["phantom_manual"] = True
    lanes = fields("meter", r"words ([0-9a-f]{8}) ([0-9a-f]{8})", lambda word: int(word, 16))
    return generation, result, lanes


class Panel:
    model = TwinMkII.model

    def __init__(self, card):
        self.bdf = PARAMETER.read_text().strip()
        if not re.fullmatch(r"[a-f0-9]{4}:[a-f0-9]{2}:[a-f0-9]{2}\.[0-7]", self.bdf):
            raise ValueError("expected an isolated Twin MkII DUO probe")
        self.device = SOUND / f"card{card}" / "device"
        self.path = ASOUND / f"card{card}" / "mixer_state"
        self.identity = self.binding()
        self.generation = 0
        self.generation_floor = 0
        self.unmuted_at_zero = False
        self.hp_ceiling = 0
        self.line_ceiling = None
        self.input_fx = None
        self.input_fx_source = None
        self.last = time.monotonic()

    def binding(self):
        target = self.device.resolve(strict=True)
        if (target.name != self.bdf or PARAMETER.read_text().strip() != self.bdf or
                (target / "driver").resolve(strict=True).name != "ua_apollo"):
            raise ValueError("panel device changed")
        return target.stat().st_ino, self.path.stat().st_ino

    def poll(self):
        if self.binding() != self.identity:
            raise ValueError("panel replaced")
        text = self.path.read_text()
        generation, values, lanes = decode(text)
        if self.binding() != self.identity or generation < self.generation:
            raise ValueError("panel restarted")
        # A refusal can advance the driver's lower bound without a new
        # sample. Never let this metadata refresh the audio heartbeat.
        lines = text.splitlines()
        rows = [s for s in lines if s.startswith("panel changed generation")]
        if rows or self.generation_floor:
            # Older drivers omit this row. Once present, a missing or
            # ambiguous bound withholds controls until a fresh sample.
            match = (re.fullmatch(r"panel changed generation ([1-9][0-9]{0,19})", rows[0])
                     if len(rows) == 1 else None)
            floor = int(match[1]) if match else generation + 1
            self.generation_floor = max(self.generation_floor, min(floor, generation + 1))
        # Insert ownership can change between panel samples. Keep it out
        # of physical relay receipts and never refresh the heartbeat here.
        rows = [s for s in lines if s.lstrip().startswith("input_fx")]
        if rows or self.input_fx is not None:
            def ownership(n, field, choices):
                matches = [row for row in rows if re.match(rf"^[ \t]*{field}[ \t]+{n}\b", row)]
                match = len(matches) == 1 and re.fullmatch(rf"{field} {n} ({choices})", matches[0])
                return match[1] if match else "unknown"

            self.input_fx = tuple(ownership(n, "input_fx", "none|pending|rec|mon|unknown") for n in (1, 2))
            if self.input_fx_source is not None or any(s.lstrip().startswith("input_fx_source") for s in rows):
                # The driver reports the owner's binding, separately from
                # the physical input. Never infer a new binding from a knob.
                live = [s for s in rows if s.lstrip().startswith("input_fx_live_edit")]
                controls = [s for s in lines if s.lstrip().startswith("controls ")]
                idle = len(controls) == 1 and re.fullmatch(
                    r"controls attempted ([0-9]{1,10}) published \1 verified \1 busy 0 invalid 0", controls[0])
                self.input_fx_source = ("unknown", "unknown")
                if idle and values.get("relay_parked_pair") and live == ["input_fx_live_edit 1"]:
                    self.input_fx_source = tuple(ownership(n, "input_fx_source", "none|mic|line|unknown")
                                                 for n in (1, 2))
        now = time.monotonic()
        if generation == self.generation:
            if now - self.last > 1:
                raise ValueError("panel readback stalled")
            return None
        first = not self.generation
        # Keep driver observations separate from panel values compared
        # during a transaction. Missing or ambiguous rows add no authority.
        rows = [s for s in lines if s.startswith("monitor unmuted_at_zero")]
        self.unmuted_at_zero = rows == ["monitor unmuted_at_zero 1"]
        rows = [s for s in lines if s.startswith("monitor hp_ceiling")]
        match = re.fullmatch(r"monitor hp_ceiling ([1-9][0-9]{0,2})", rows[0]) if len(rows) == 1 else None
        self.hp_ceiling = int(match[1]) if match and int(match[1]) <= 148 else 0
        rows = [s for s in lines if s.startswith("monitor line_ceiling")]
        match = re.fullmatch(r"monitor line_ceiling (\d\d) (\d\d)", rows[0], re.ASCII) if len(rows) == 1 else None
        pair = tuple(map(int, match.groups())) if match else ()
        self.line_ceiling = pair if pair and 10 <= min(pair) <= max(pair) <= 47 else None
        self.last, self.generation = now, generation
        return None if first else (values, lanes)
