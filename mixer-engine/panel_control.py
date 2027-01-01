# SPDX-License-Identifier: GPL-2.0-only
"""Typed local Twin operations. Never route general-purpose mixer SETs here."""
import asyncio
from dataclasses import dataclass
import errno
import fcntl
import logging
import os
import re
import secrets
import socket
import struct
import time

from hardware import monitor_hw_to_tapered
from panel_socket import LocalMonitor, _now, _peer_uid, _require
from panel_twin_mkii import TwinMkII

# ALSA operation numbers in driver/ua_mkii_controls.h. Retired PAD
# requests (10 and 11) must never be interpreted as another control.
OPERATIONS = {
    "level": 1, "mute": 2, "direct1": 3, "direct2": 4,
    "hp": 5, "dim": 6, "mono": 7, "gain1": 8, "gain2": 9,
    "hpf1": 12, "hpf2": 13, "phase1": 14, "phase2": 15,
    "micline1": 16, "micline2": 17, "micpad1": 18, "micpad2": 19, "link": 20,
    "phantom1": 21, "phantom2": 22,
    # The gain-only MIC grants use the existing gain operations.
    "micgain1": 8, "micgain2": 9,
}
ROUTES = ("off", "input1", "input2", "on")
FIELDS = {"level": "monitor_level_raw", "mute": "monitor_mute", "hp": "hp1_level_raw",
          "dim": "monitor_dim", "mono": "monitor_mono"}
EFFECT_LIMIT = 136  # -28 dB on MON
LINE_CONTROLS = ("gain1", "gain2", "hpf1", "hpf2", "phase1", "phase2")
MIC_GAIN_KEYS = ("micgain1", "micgain2")
PAD_KEYS = ("micpad1", "micpad2")
PREAMP_KEYS = LINE_CONTROLS + PAD_KEYS + MIC_GAIN_KEYS
SOURCE_KEYS = ("micline1", "micline2")
PHANTOM_KEYS = ("phantom1", "phantom2")
LINE_PERMISSION = "line-controls"
PHANTOM_FAULT = "unconfirmed-48v"
MIX_FLAGS = {"monitor": "InputMonitoring", "imute": "MonitorMute"}


def reserve_source(permission):
    """Serialize a relay with a whole FX edit, including queued broker work.

    The private session file already spans both processes. The kernel
    checks each dispatch independently. Never block the audio observer.
    """
    try:
        handle = permission.open("rb")
    except OSError:
        return None
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def effects(values):
    return tuple(key for key in ("dim", "mono") if values[FIELDS[key]])


def restore_limit(values, heard_zero, ceiling):
    """Track only levels observed with an unmuted, unaltered stereo mix."""
    raw = values["monitor_level_raw"]
    stereo = not values["monitor_mute"] and not effects(values)
    heard_zero |= stereo and raw == 0
    if not heard_zero or raw > 148:
        return heard_zero, 0
    return heard_zero, raw if stereo else min(ceiling, raw)


def connections(values):
    return tuple((values[f"preamp_{i}_micline"], values[f"preamp_{i}_link"]) for i in range(2))


LINE_PAIR = ((True, False), (True, False))


def _matched_pair(values):
    return all(values[f"preamp_0_{k}"] == values[f"preamp_1_{k}"]
               for k in ("gain", "pad", "lowcut", "phase"))


def _input_options(values):
    """Source, single MIC gain/pad or physical pair link, with MON parked."""
    if any(not 10 <= values[f"preamp_{i}_gain"] <= 47 for i in range(2)):
        return ()
    pair = connections(values)
    matched = _matched_pair(values)
    if pair == ((True, True), (True, True)):
        return ("link",) if matched else ()
    if pair == LINE_PAIR:
        return ("micline1", "micline2") + (("link",) if matched else ())
    for i in range(2):
        if pair[i] == (False, False) and pair[1-i] == (True, False):
            return (f"micline{i+1}", f"micpad{i+1}", f"gain{i+1}")
    return ()


def hp_limit(values, bench, ceiling=0):
    """Maximum upward HP target on this sample. The driver owns the ceiling."""
    raw = values["hp1_level_raw"]
    if bench:
        return 12 if not raw else 0
    return min(raw + 12, ceiling) if raw < ceiling <= 148 else 0


def valid_focus(values):
    # "unset" means an input owns the encoder. The MkII has two.
    focus = values["front_panel_focus"]
    selected = values.get("front_panel_input")
    return focus in ("monitor", "headphone") or (
        focus == "unset" and type(selected) is int and selected in (0, 1))


def _desktop_panel_valid(values):
    return (valid_focus(values) and values["direct_monitor"] in ROUTES
            and all(type(level) is int and 0 <= level <= 192
                    for level in (values["monitor_level_raw"], values["hp1_level_raw"])))


def _desktop_relays(values, *, phantom=False):
    """Park MON. Older profiles also require HP at minimum and a LINE peer."""
    focus = values["front_panel_focus"]
    pair = values.get("relay_parked_pair") is True
    if phantom and (not pair or values.get("relay_invalid") or values.get("phantom_manual") is not True):
        return ()
    if not pair and focus != "monitor" and not (focus == "unset" and values.get("relay_preamp_focus") is True):
        return ()
    if (values["monitor_mute"] is not True
            or values["monitor_level_raw"] != 0 or (not pair and values["hp1_level_raw"] != 0)
            or values["monitor_dim"] is not False or values["monitor_mono"] is not False
            or type(values["altmon_selection"]) is not int or values["altmon_selection"] != 0
            or values["talkback_active"] is not False
            or values["direct_monitor"] != "off" or values["preamp_0_hiz"] is not False):
        return ()
    for i in range(2):
        p = f"preamp_{i}_"
        gain = values[p + "gain"]
        if (values[p + "link"] is not False or type(values[p + "48v"]) is not bool
                or type(values[p + "micline"]) is not bool
                or type(gain) is not int or not 10 <= gain <= 65):
            return ()
        if phantom:
            if values.get(p + "invalid_mic_gain"):
                return ()
        elif values[p + "48v"] or gain > 47:
            return ()
    if phantom:
        return tuple(key for i, key in enumerate(PHANTOM_KEYS) if not values[f"preamp_{i}_micline"])
    return tuple(key for i, key in enumerate(SOURCE_KEYS) if pair or values[f"preamp_{1-i}_micline"])


def _desktop_preamp(values, i, mic):
    """Keep the original source eligible throughout an independent edit."""
    p = f"preamp_{i}_"
    line = values[p + "micline"]
    if (type(line) is not bool or line == mic or (mic and values.get(p + "invalid_mic_gain"))
            or any(values[f"preamp_{j}_link"] is not False for j in range(2))
            or (i == 0 and values["preamp_0_hiz"] is not False)):
        return False
    gain = values[p + "gain"]
    return not mic or (values[p + "48v"] is False and type(gain) is int and 10 <= gain <= 65)


def _desktop_link(values, *, unlinking=False):
    """Only join or separate a matched rear LINE pair, without copying edits."""
    for i in range(2):
        p = f"preamp_{i}_"
        gain = values[p + "gain"]
        if (values[p + "micline"] is not True or values[p + "48v"] is not False
                or type(values[p + "link"]) is not bool
                or type(gain) is not int or not 10 <= gain <= 65):
            return False
    return (values["preamp_0_hiz"] is False
            and values["preamp_0_link"] == values["preamp_1_link"]
            and ((unlinking and not values["preamp_0_link"]) or _matched_pair(values)))


def desktop_options(values, *, source_switch=False, mic_controls=False, mic_gain=False,
                    preamp_edits=False, input_fx=None, input_fx_source=None):
    """Mode 3 permits independent preamp edits and separately guarded relays."""
    if not _desktop_panel_valid(values):
        return ()
    idle_inputs = input_fx == input_fx_source == ("none", "none")
    if input_fx is None:  # Older drivers have no physical insert ownership.
        input_fx = ("none", "none")
    if input_fx_source is not None:
        # A manual switch leaves a stale chain removable and Direct-off
        # available. Only a matching binding allows Direct-on or a relay.
        def confirmed(i, state):
            source = "line" if values[f"preamp_{i}_micline"] else "mic"
            expected = "none" if state == "none" else source
            return state if input_fx_source[i] == expected else "unknown"

        input_fx = tuple(confirmed(i, state) for i, state in enumerate(input_fx))
    options = ["level", "mute", "hp", "dim", "mono"]
    for n, state in enumerate(input_fx, 1):
        if state in ("none", "rec", "mon") or values["direct_monitor"] in ("on", f"input{n}"):
            options.append(f"direct{n}")
    # A marker can appear after startup. Do not downgrade a guarded
    # PAD to an independent PAD if the owner lacks the combined profile.
    if values.get("relay_invalid") or (values.get("relay_parked_pair") and
            not (source_switch is True and preamp_edits is True and mic_controls is True and mic_gain is False)):
        source_switch = mic_controls = False
    sources = _desktop_relays(values) if source_switch is True else ()
    guarded = preamp_edits is True and source_switch is True
    # Powered MICs lose their ordinary preamp grants. Keep OFF available
    # independently, only with explicit idle ownership on both strips.
    if guarded and idle_inputs:
        options.extend(_desktop_relays(values, phantom=True))
    for i in range(2):
        mic = values[f"preamp_{i}_micline"] is False
        if not _desktop_preamp(values, i, mic):
            continue
        # Keep the MIC gain key stable across the PAD eligibility boundary.
        # Otherwise a turn across 47 dB would lose its own receipt.
        if mic and (mic_controls is not True or guarded):
            if mic_gain is True or preamp_edits is True:
                options.append(MIC_GAIN_KEYS[i])
            if preamp_edits is True:
                options.extend((f"hpf{i+1}", f"phase{i+1}"))
            if mic_controls is True and SOURCE_KEYS[i] in sources:
                options.append(PAD_KEYS[i])
            continue
        options.extend((f"gain{i+1}", f"hpf{i+1}", f"phase{i+1}"))
        if mic:
            options.append(f"micpad{i+1}")
    if preamp_edits is True and input_fx == ("none", "none") and _desktop_link(values):
        options.append("link")
    # Keep parked PAD eligibility independent of source ownership.
    bound = input_fx_source is not None and values.get("relay_parked_pair") is True
    options.extend(key for key, state in zip(SOURCE_KEYS, input_fx)
                   if key in sources and (state == "none" or (bound and state in ("rec", "mon"))))
    return tuple(options)


def capabilities(values, bench, resume=0, hp_ceiling=0, *, bench_inputs=False, line_ceiling=None):
    """Offer only transitions possible in this sample. The driver rechecks."""
    raw, muted = values["monitor_level_raw"], values["monitor_mute"]
    direct = values["direct_monitor"]
    if (bench and values["front_panel_focus"] != "monitor") or not valid_focus(values):
        return ()
    if (direct not in ROUTES or type(raw) is not int or not 0 <= raw <= 192
            or values["talkback_active"] or values["altmon_selection"]
            or values["preamp_0_hiz"]):
        return ()
    for i in range(2):
        p = f"preamp_{i}_"
        if values[p + "48v"] or values[p + "gain"] > 47:
            return ()
    parked = raw == 0 and muted
    live = 0 < raw <= min(resume, EFFECT_LIMIT)
    active = effects(values)
    clean = direct == "off" and not active
    inputs = (bench and bench_inputs and parked and clean
              and not values["hp1_level_raw"])
    if connections(values) != LINE_PAIR:
        return _input_options(values) if inputs else ()
    if raw > 148:
        # A physical turn above the write ceiling permits only attenuation
        # back into range or an explicit mute, even under DIM or MONO.
        if bench:
            return ()
        return ("level",) if muted else ("level", "mute")
    hp = ()
    playing = not muted and (raw == EFFECT_LIMIT if bench else live)
    if clean and (parked or playing):
        limit = hp_limit(values, bench, hp_ceiling)
        if limit:
            hp = ("hp", f"hpmax{limit}")
        elif values["hp1_level_raw"]:
            hp = ("hp",)
    options = []
    if not active:
        if bench or not parked:
            options.append("level")
        if bench or not muted or raw <= resume:
            options.append("mute")
        if parked:
            # MON mute does not silence HP. Allow an active send to be
            # cleared even after a physical increase in headphone level.
            for n in (1, 2):
                if bench or not values["hp1_level_raw"] or direct in ("on", f"input{n}"):
                    options.append(f"direct{n}")
    else:
        # A physical switch must never hide mute or attenuation. Never
        # grant a louder restore based on a level heard under DIM/MONO.
        if raw:
            options.append("level")
        if not muted:
            options.append("mute")
    options.extend(hp)
    if bench and parked and direct == "off":
        options += ["dim", "mono"]
        for i in range(2):
            if values[f"preamp_{i}_gain"] >= 10:
                options.append(f"gain{i+1}")
        options += ["hpf1", "hpf2", "phase1", "phase2"]
        if inputs:
            options.extend(_input_options(values))
    elif (not bench and parked and clean and not values["hp1_level_raw"]
          and line_ceiling and len(line_ceiling) == 2 and
          all(10 <= values[f"preamp_{i}_gain"] <= limit <= 47
              for i, limit in enumerate(line_ceiling))):
        # Advertise both restore limits even if a channel is already at
        # minimum. Both clients must distinguish these from bench grants.
        for n, limit in enumerate(line_ceiling, 1):
            if limit > 10:
                options.append(f"gain{n}")
            options.append(f"line{n}max{limit}")
        options += ["hpf1", "hpf2", "phase1", "phase2"]
    elif direct == "off":
        if active and (parked or (live and len(active) == 1)):
            options.extend(active)
        elif not active and live and not muted:
            options += ["dim", "mono"]
    return tuple(options)


@dataclass(frozen=True)
class Change:
    operation: str
    target: int
    generation: int
    deadline: int
    hp_max: int = 0  # userspace constraint only, never sent to ALSA
    desktop3: bool = False
    source_switch: bool = False
    mic: bool = False  # Source bound to this preamp grant, not the current selector.

    def expected(self, values):
        """Return the complete target panel, or None for a no-op/invalid step."""
        key, value = self.operation, self.target
        if key not in OPERATIONS or type(value) is not int:
            return None
        if key in PHANTOM_KEYS:
            if (not self.desktop3 or self.source_switch is not True or value not in (0, 1)
                    or not _desktop_panel_valid(values) or key not in _desktop_relays(values, phantom=True)):
                return None
            field = f"preamp_{int(key[-1])-1}_48v"
            return dict(values, **{field: bool(value)}) if values[field] != value else None
        gain_only = key in MIC_GAIN_KEYS
        if gain_only and (not self.desktop3 or self.mic is not True):
            return None
        if self.desktop3:
            full_mic = self.mic and not gain_only
            relay = key in SOURCE_KEYS or (full_mic and key in PAD_KEYS)
            pair = relay and self.source_switch and values.get("relay_parked_pair") is True
            # Low cut and polarity keep their original MIC binding, even
            # when the parked relay grant disappears during playback.
            mic_filter = full_mic and key.startswith(("phase", "hpf"))
            options = desktop_options(values, source_switch=self.source_switch,
                                      preamp_edits=pair or mic_filter or key == "link",
                                      mic_controls=pair or full_mic, mic_gain=gain_only)
            if key not in options or (full_mic and not (
                    f"micpad{key[-1]}" in options or f"micgain{key[-1]}" in options)):
                return None
        result = values.copy()
        if key in ("level", "hp"):
            field = FIELDS[key]
            if not 0 <= value <= 192 or value == values[field]:
                return None
            if not self.desktop3:
                if value > min(148, values[field] + 12):
                    return None
                if key == "hp" and value > values[field] and value > self.hp_max:
                    return None
                if key == "level" and effects(values) and value > values[field]:
                    return None
            result[field] = value
            result[field.removesuffix("raw") + "tapered"] = monitor_hw_to_tapered(value)
        elif gain_only or key.startswith("gain"):
            field = f"preamp_{int(key[-1])-1}_gain"
            if not 10 <= value <= 65:
                return None
            if not self.desktop3 and (value > 47 or abs(values[field] - value) != 1):
                return None
            result[field] = value
        elif value not in (0, 1):
            return None
        elif key.startswith("direct"):
            mask = ROUTES.index(values["direct_monitor"])
            bit = 1 << (int(key[-1]) - 1)
            result["direct_monitor"] = ROUTES[mask | bit if value else mask & ~bit]
        elif key in FIELDS:
            result[FIELDS[key]] = bool(value)
        elif key == "link":
            result["preamp_0_link"] = result["preamp_1_link"] = bool(value)
        else:
            switch = {"hpf": "lowcut", "micpad": "pad"}.get(key[:-1], key[:-1])
            result[f"preamp_{int(key[-1])-1}_{switch}"] = bool(value)
        return result if result != values else None


class PanelControls(LocalMonitor):
    """One command in flight. Any ambiguous write revokes the whole session."""

    profile_type = TwinMkII
    property_path = "/devices/0/PanelControls"

    def __init__(self, observer, path, *, bench=False, bench_inputs=False, desktop=False,
                 desktop3=False):
        super().__init__(observer, path)
        _require(not (bench and desktop), "conflicting control owners")
        self.desktop = desktop
        self.desktop3 = desktop and desktop3
        self.insert_key = None
        self.live_direct = False
        self.fx_hold = None
        self.source_switch = self.mic_controls = self.mic_gain = self.preamp_edits = False
        self.source_change = self.preamp_change = None
        self.closing = False
        self.bench = bench
        self.bench_inputs = bench_inputs
        self.line_permission = None
        self.phantom_fault = None
        self.write = None
        self.stamp = self.count = 0
        self.options = ()
        self.nonce = ""
        self.previous = self.target = None
        self.moved = self.mismatch = self.superseded = False
        self.route = "off"
        self.confirmed_effects = ()
        self.confirmed_inputs = LINE_PAIR
        self.unmuted_at_zero = False
        self.resume = self.generation = 0
        # These choices belong to this mixer session. DirectMonitor
        # remains the independently observed DSP send, never a preference.
        if desktop:
            for base in observer.profile.inputs:
                for name in MIX_FLAGS.values():
                    path = f"{base}/{name}"
                    observer.state.add_runtime_property(path, dict(type="bool", value=False, readonly=True))
                    observer.state.get_prop_dict(path)["panel_session"] = True

    def accepts_route(self, direct, parked):
        if self.busy and self.target["direct_monitor"] != self.route:
            if direct == "changing":
                return self.desktop3 or parked
            return (parked or not self.bench) and direct in (self.route, self.target["direct_monitor"])
        return direct == self.route

    def accepts_inputs(self, values):
        pair = connections(values)
        if pair != self.confirmed_inputs and not (self.busy and pair == connections(self.target)):
            return False
        if pair == LINE_PAIR:
            return True
        return self.bench and bool(self._options(values))

    @property
    def _generation_floor(self):
        return getattr(self.observer.source, "generation_floor", 0)

    def _desktop_options(self, values):
        return desktop_options(values, source_switch=self.source_switch, preamp_edits=self.preamp_edits,
                               mic_controls=self.mic_controls, mic_gain=self.mic_gain,
                               input_fx=getattr(self.observer.source, "input_fx", None),
                               input_fx_source=getattr(self.observer.source, "input_fx_source", None))

    def _relay(self, key):
        return self.desktop3 and (key in SOURCE_KEYS or key in PHANTOM_KEYS or
                                  (key in PAD_KEYS and self.source_switch and self.preamp_edits))

    def _options(self, values):
        if self.desktop3:
            options = self._desktop_options(values)
            if not options or values["direct_monitor"] != self.route:
                return ()
        else:
            options = capabilities(values, self.bench, self.resume,
                                   getattr(self.observer.source, "hp_ceiling", 0),
                                   bench_inputs=self.bench_inputs, line_ceiling=self._line_limits())
        if self.desktop and (self.closing or not self.line_permission.is_file()):
            if not self.closing:
                return ()
            # Only the existing send(s) may be cleared after withdrawal.
            return tuple(k for k in options if k.startswith("direct") and
                         values["direct_monitor"] in ("on", "input" + k[-1]))
        if self.desktop and values["direct_monitor"] == self.route:
            if self.insert_key is not None and not self.live_direct:
                return tuple(k for k in options if not k.startswith("direct"))
            # A choice which leaves the send silent needs no hardware
            # permission. A change to the send needs the usual grant.
            keys = list(options)
            for n, base in enumerate(self.observer.profile.inputs, 1):
                direct = f"direct{n}"
                monitoring, muted = self._mix_state(base)
                if muted or direct in options:
                    keys.append(f"monitor{n}")
                if not monitoring or direct in options:
                    keys.append(f"imute{n}")
                if muted and direct in options:
                    keys.remove(direct)
            if self.fx_hold is not None:
                # The two sends share one physical mask. A second route
                # transition during DESTROY/LOAD can strand the first
                # strip dry. Leave the peer signal and master controls live.
                n = str(self.fx_hold + 1)
                keys = [k for k in keys if k != "link" and k not in PHANTOM_KEYS and not k.endswith(n)
                        and k[:-1] not in (*MIX_FLAGS, "direct")]
            return tuple(keys)
        return options

    def _mix_state(self, base):
        get = self.observer.state.get_value
        return get(base + "/InputMonitoring"), get(base + "/MonitorMute")

    def _mix_edit(self, key, value):
        """Resolve a single choice against the other one in the live tree."""
        base = self.observer.profile.inputs[int(key[-1]) - 1]
        name = MIX_FLAGS.get(key[:-1], "InputMonitoring")  # also handles directN
        monitoring, muted = self._mix_state(base)
        if name == "MonitorMute":
            muted = bool(value)
        else:
            monitoring = bool(value)
        return (f"{base}/{name}", bool(value)), int(monitoring and not muted)

    def _line_limits(self):
        limits = getattr(self.observer.source, "line_ceiling", None)
        if (limits and len(limits) == 2 and all(10 <= n <= 47 for n in limits)
                and self.line_permission and self.line_permission.is_file()):
            return limits
        return None

    def line_allowed(self, change):
        """Check the legacy LINE restore limits and independent permission."""
        key = change.operation
        if self.bench or key not in LINE_CONTROLS:
            return True
        limits = self._line_limits()
        return bool(limits and (not key.startswith("gain") or change.target <= limits[int(key[-1])-1]))

    def permitted(self, change):
        """Check again immediately before dispatch, including queued work."""
        if self.insert_key is not None and not self.live_direct and change.operation.startswith("direct"):
            return False
        if change.desktop3 != self.desktop3 or change.generation < self._generation_floor:
            return False
        if not self.desktop3 and (change.mic or change.operation in MIC_GAIN_KEYS + PHANTOM_KEYS):
            return False
        if self.desktop and (self.closing or not self.line_permission.is_file()):
            return (self.closing and change.operation in ("direct1", "direct2") and change.target == 0
                    and self.route in ("on", "input" + change.operation[-1]))
        if self.desktop3:
            if self.fx_hold is not None and change.operation == f"direct{self.fx_hold+1}" and change.target:
                modes = getattr(self.observer.source, "input_fx", None)
                if self.fx_interrupted or not modes or modes[self.fx_hold] != self.fx_mode:
                    return False
            if (change.operation.startswith("direct") and change.target and
                    change.operation not in self._desktop_options(self.observer.last_panel)):
                return False
            if change.operation in SOURCE_KEYS + PHANTOM_KEYS + PREAMP_KEYS or change.operation == "link":
                # Reuse the published policy. A panel move can withdraw a
                # relay and leave MIC gain, low cut and polarity available.
                relay = self._relay(change.operation)
                active = self.source_change if relay else self.preamp_change
                if not self._live() or change.operation not in self._desktop_options(self.observer.last_panel):
                    return False
                if relay and self.observer.last_panel != self.previous:
                    return False
                if self.busy:
                    if active != change or self.moved or self.mismatch:
                        return False
                elif change.generation != self.generation or change.operation not in self.options:
                    return False
            # A physical source change while queued can withdraw an input.
            return change.expected(self.observer.last_panel) is not None
        return self.line_allowed(change)

    def accepts_effects(self, values):
        # Desktop users also operate physical switches. A recorder run
        # admits only the confirmed or currently dispatched combination.
        active = effects(values)
        if not self.desktop3 and active and values["direct_monitor"] == "changing":
            return False
        if not self.bench:
            return True
        if active and self.busy and self.target["direct_monitor"] != self.route:
            return False
        if active and values["direct_monitor"] != "off":
            return False
        return (active == self.confirmed_effects or
                (self.busy and active == effects(self.target)))

    def activate(self, write, *, line_permission=None):
        """Called only after both streams are running and their owners checked."""
        _require(not self.invalid and self.write is None, "control session unavailable")
        _require(not self.desktop or line_permission is not None, "desktop permission missing")
        if self.desktop and self.path.name != "monitor.sock":
            # Only advertise an override. The CLI already knows the default
            # and resolves per-launch names inside its own private directory.
            self.observer.state.get_prop_dict(self.property_path)["panel_socket"] = self.path.name
        self.line_permission = line_permission
        self.write = write

    def _advertise(self, options):
        self.generation = self.observer.source.generation
        # A pending sample blocks offers only. The audio guard still
        # needs _options() to validate the confirmed bench input state.
        if self.generation < self._generation_floor:
            options = ()
        self.options = options
        self.nonce = secrets.token_hex(16) if options else ""
        # The policy tag belongs to the offer, never the command vocabulary.
        tag = ("desktop3",) if self.desktop3 and options else ()
        if (tag and self.source_switch and self.preamp_edits and self.mic_controls and not self.mic_gain
                and self.previous.get("relay_parked_pair") is True):
            tag += ("parked_pair",)
        self.observer._push_to_clients(self.property_path, " ".join((self.nonce, *tag, *options)))

    def _relay_matches(self, values, sample):
        if not sample.get("relay_parked_pair"):
            return values == sample
        # Encoder selection and HP have no part in this relay command.
        # The driver still checks their bounds on every raw observation.
        ignored = ("hp1_level_raw", "hp1_level_tapered", "front_panel_focus", "front_panel_input")
        return (values.keys() == sample.keys() and valid_focus(values)
                and type(values["hp1_level_raw"]) is int and 0 <= values["hp1_level_raw"] <= 192
                and all(v == sample[k] for k, v in values.items() if k not in ignored))

    def _matches_target(self, values):
        if self.source_change is not None:
            return self._relay_matches(values, self.target)
        # A desktop send changes only the route. The driver reports the
        # target mask only after both DSPs consume it and the panel fence
        # succeeds. A later knob turn is independent of that receipt.
        if not self.bench and self.target["direct_monitor"] != self.previous["direct_monitor"]:
            return values["direct_monitor"] == self.target["direct_monitor"]
        if self.desktop:
            return self._matches_fields(values, self.target)
        return values == self.target

    def _matches_fields(self, values, sample):
        # A concurrent physical edit cannot confirm a command. Compare
        # every field changed by that command, including derived levels.
        return all(values[k] == sample[k] for k in self.target if self.target[k] != self.previous[k])

    def _before_target(self, values):
        if self.source_change is not None:
            return self._relay_matches(values, self.previous)
        if (self.target["direct_monitor"] != self.previous["direct_monitor"]
                and values["direct_monitor"] == "changing"):
            return self.desktop or values == dict(self.previous, direct_monitor="changing")
        return self._matches_fields(values, self.previous) if self.desktop else values == self.previous

    def sample(self, values):
        now = _now()
        self.count += 1
        if self.fx_hold is not None and (now - self.stamp >= .5 or
                any(values.get(k) != v for k, v in self.fx_reference.items())):
            self.fx_interrupted = True
        if self.write and not self.desktop3:
            # A physical unmute at zero can fall between observer polls.
            # The driver records it for this transport. Only a sampled
            # unmuted stereo level can establish the actual restore limit.
            latched = not self.bench and getattr(self.observer.source, "unmuted_at_zero", False) is True
            self.unmuted_at_zero, self.resume = restore_limit(
                values, self.unmuted_at_zero or latched, self.resume)
        if self.busy:
            if now - self.stamp >= .5:
                self.mismatch = True
            edit = self.preamp_change
            if edit and not (_desktop_link(values, unlinking=not edit.target) if edit.operation == "link" else
                             _desktop_preamp(values, int(edit.operation[-1]) - 1, edit.mic)):
                # Once the driver and observer have both seen the requested
                # value, a panel change supersedes it just like a knob turn.
                if self.write_complete and self.moved and values["direct_monitor"] == self.route:
                    self.superseded = True
                else:
                    self.mismatch = True
            elif self._matches_target(values):
                self.moved = True
            elif (self.desktop3 and self.source_change is None and self.moved and
                  self.target["direct_monitor"] == self.route == values["direct_monitor"]):
                # Each sample is a newer decoded generation. A knob can
                # move again after the kernel's confirmation. Remember
                # even a transient change back to the original setting.
                self.superseded = True
            elif self.moved or not self._before_target(values):
                self.mismatch = True
        elif self.write and not self.invalid:
            # The owner renames the marker when leaving Ready. Do not
            # acknowledge withdrawal while a command is still in flight.
            ending = (self.desktop and not self.closing
                      and self.line_permission.with_name("controls-closing").is_file())
            if ending:
                self.closing = True
            options = self._options(values)
            # The driver sees raw fields and transitions between polls.
            # Renew the entire offer, never rebase an outstanding token.
            if (ending or self.options != options or self.previous != values or
                    self.generation < self._generation_floor or now - self.stamp >= .5):
                self.previous = values.copy()
                self._advertise(options)
            if ending:
                self.line_permission.with_name("controls-idle").touch(mode=0o600, exist_ok=False)
        self.stamp = now

    def _live(self):
        return (not self.invalid and not self.observer.closing and
                self.server.is_serving() and 0 <= _now() - self.stamp < .5)

    async def _accept(self, reader, writer):
        self.peers.add(writer)
        try:
            if _peer_uid(writer) != os.getuid() or len(self.peers) > 4:
                return
            nonce, offered = self.nonce, self.generation
            line = await asyncio.wait_for(reader.readuntil(b"\n"), .5)
            if line.startswith(b"hold "):
                await self._hold_send(reader, writer, line)
                return
            if await asyncio.wait_for(reader.read(1), .5):
                return
            match = re.fullmatch(rb"([0-9a-f]{32}) ([a-z0-9]+) (0|[1-9][0-9]{0,2})\n", line)
            if not match:
                return
            key, value = match[2].decode(), int(match[3])
            if self.nonce and self.generation < self._generation_floor:
                # The bound can advance without triggering sample().
                self._advertise(())
            current = match[1].decode() == nonce == self.nonce
            live, available = self._live(), key in self.options
            if not current or self.busy or not live or not available:
                reason = f"offer {offered} current={current} busy={self.busy} live={live} available={available}"
                await self._decline(writer, line, reason)
                return
            mix = None
            if self.desktop and key[:-1] in (*MIX_FLAGS, "direct"):
                mix, send = self._mix_edit(key, value)
                if (value not in (0, 1) or self.observer.state.get_value(mix[0]) == mix[1]
                        or key not in self._options(self.previous)):
                    await self._decline(writer, line, "mix state")
                    return
                if send == (self.route in ("on", "input" + key[-1])):
                    self.observer._push_to_clients(*mix)
                    self._advertise(self._options(self.previous))
                    writer.write(b"applied " + line)
                    await asyncio.wait_for(writer.drain(), .5)
                    return
                key, value = "direct" + key[-1], send
            deadline = time.clock_gettime_ns(time.CLOCK_BOOTTIME) + 3_000_000_000
            limit = 0
            if key == "hp" and not self.desktop3:
                limit = hp_limit(self.previous, self.bench, getattr(self.observer.source, "hp_ceiling", 0))
            mic = self.desktop3 and key in PREAMP_KEYS and (
                f"micgain{key[-1]}" in self.options or f"micpad{key[-1]}" in self.options)
            change = Change(key, value, self.generation, deadline, limit, self.desktop3,
                            self.source_switch, mic)
            target = change.expected(self.previous)
            muted_raise = (not self.bench and not self.desktop3 and key == "level" and
                           self.previous["monitor_mute"] and value > self.previous["monitor_level_raw"])
            if target is None or not self.permitted(change) or muted_raise:
                self._advertise(self._options(self.previous))
                await self._decline(writer, line, "target or permission", change)
                return
            if self._relay(key) and self.previous.get("relay_parked_pair"):
                guard = reserve_source(self.line_permission)
                if guard is None:
                    if key in PHANTOM_KEYS:
                        self._advertise(self._options(self.previous))
                    await self._decline(writer, line, "input effects changing", change)
                    return
                with guard:
                    await self._apply(change, target, writer, line, mix)
            else:
                await self._apply(change, target, writer, line, mix)
        except (OSError, EOFError, asyncio.LimitOverrunError, asyncio.TimeoutError):
            pass
        finally:
            self.peers.discard(writer)
            writer.close()

    async def _hold_send(self, reader, writer, line):
        """One desktop owner connection spans one confirmed strip edit.

        A disconnect, timeout or changed source leaves the strip muted. A
        normal panel client cannot initiate a hold or replay its release.
        """
        match = re.fullmatch(rb"hold ([01]) ([01]) (mon|rec|none) ([0-9a-f]{32})\n", line)
        peer = writer.get_extra_info("socket")
        pid, _, _ = struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if (not match or pid != os.getppid() or not self.desktop3 or not self.live_direct
                or self.insert_key != "live" or self.fx_hold is not None or not self._live()
                or self.busy or not self.write or self.closing):
            return
        index = int(match[1])
        base = self.observer.profile.inputs[index]
        key = f"direct{index+1}"
        values = self.observer.last_panel
        if (key not in self.options or key not in self._options(values)
                or values[f"preamp_{index}_micline"] != bool(int(match[2]))
                or self._mix_state(base) != (True, False)):
            return

        async def route(enabled, mode, request):
            states = getattr(self.observer.source, "input_fx", None)
            if (not self._live() or self.busy or self.closing or self.fx_interrupted
                    or not states or states[index] != mode or self._mix_state(base) != (True, enabled)):
                return False
            self.fx_mode = mode
            deadline = time.clock_gettime_ns(time.CLOCK_BOOTTIME) + 3_000_000_000
            change = Change(key, int(enabled), self.observer.source.generation, deadline, desktop3=True)
            target = change.expected(self.observer.last_panel)
            if target is None or not self.permitted(change):
                return False
            self.previous = self.observer.last_panel.copy()
            await self._apply(change, target, writer, request, (base + "/MonitorMute", not enabled))
            return self.route == target["direct_monitor"] and not self.invalid

        self.fx_hold = index
        self.fx_reference = {k: v for k, v in values.items() if k.startswith(f"preamp_{index}_")}
        self.fx_interrupted = False
        try:
            if not await route(False, match[3].decode(), line):
                return
            # Only the verified desktop parent can hold this connection.
            # Each hardware request has its own deadline. A full chain can
            # need many confirmed writes, so end the hold on receipt or EOF.
            release = await reader.readuntil(b"\n")
            resume = re.fullmatch(rb"resume (mon|rec|none) ([0-9a-f]{32})\n", release)
            if not resume or resume[2] != match[4] or await asyncio.wait_for(reader.read(1), .5):
                return
            # The panel and the FX broker have independent polling cycles.
            # Check ownership again on a sample newer than the final receipt.
            count, deadline = self.count, _now() + .6
            while (self.count == count or self.busy) and self._live() and _now() < deadline:
                await asyncio.sleep(.01)
            if self.count > count and _now() < deadline:
                await route(True, resume[1].decode(), release)
        finally:
            self.fx_hold = None
            if self._live() and not self.busy and self.previous == self.observer.last_panel:
                self._advertise(self._options(self.previous))

    async def _decline(self, writer, line, reason, change=None):
        # Never log the wire request or untrusted operation names.
        logging.getLogger(__name__).warning(
            "Panel declined (%s) operation=%s generation=%d readback=%d floor=%d",
            reason, change.operation if change else "-", change.generation if change else self.generation,
            self.observer.source.generation, self._generation_floor)
        writer.write(b"declined " + line)
        await asyncio.wait_for(writer.drain(), .5)

    async def _apply(self, change, target, writer, line, mix=None):
        self.busy = True
        self.idle.clear()
        self.target = target
        self.source_change = change if self._relay(change.operation) else None
        self.preamp_change = (change if self.desktop3 and self.source_change is None
                              and change.operation in (*PREAMP_KEYS, "link") else None)
        self.write_complete = False
        self.moved = self.mismatch = self.superseded = False
        confirmed = False
        try:
            # Withdraw immediately, before yielding to a competing client.
            self._advertise(())
            # The hardware call may sleep through several DSP service ticks.
            # The observer and both audio heartbeat loops must keep running.
            try:
                await asyncio.to_thread(self.write, change)
                self.write_complete = True
            except OSError as error:
                # The driver reserves ESTALE for refusal before publication.
                # A stale snapshot never authorizes a retry.
                if error.errno != errno.ESTALE:
                    raise
                confirmed = True
                await self._decline(writer, line, "dispatch ESTALE", change)
                return
            limit = _now() + .6
            while not self.moved and self._live() and _now() < limit:
                await asyncio.sleep(.01)
            end = self.count + 2
            while self.count < end and self._live() and _now() < limit:
                await asyncio.sleep(.01)
            if (not self._live() or self.mismatch or self.count < end or not self.moved or
                    _now() >= limit):
                return
            if self.superseded:
                # The driver verified this write and we saw its target.
                # It is no longer authoritative. Publish only the latest
                # observed state under a fresh token, never retry.
                confirmed = True
                writer.write(b"changed " + line)
                await asyncio.wait_for(writer.drain(), .5)
                if self._live() and not self.mismatch:
                    self.previous = self.observer.last_panel.copy()
                    self._advertise(self._options(self.previous))
                return
            if not self._matches_target(self.observer.last_panel):
                return
            self.route = target["direct_monitor"]
            self.confirmed_effects = effects(target)
            self.confirmed_inputs = connections(target)
            if mix:
                self.observer._push_to_clients(*mix)
            # A desktop client can leave after verified readback. The next
            # sample renews the offer if delivery fails. Other owners still
            # require a delivered receipt.
            confirmed = self.desktop
            writer.write(b"applied " + line)
            await asyncio.wait_for(writer.drain(), .5)
            confirmed = True
            # A stateless CLI can issue its next command as soon as it
            # receives EOF. Publish the confirmed state before closing.
            latest = self.observer.last_panel
            if (self._live() and not self.mismatch and
                    (latest == target or ((self.preamp_change or self.source_change)
                                         and self._matches_target(latest)))):
                self.previous = latest.copy()
                self._advertise(self._options(latest))
        finally:
            self.invalid |= not confirmed
            self.source_change = self.preamp_change = None
            self.busy = False
            self.idle.set()
            # A CLI request can fail owner confirmation even after a clean
            # driver receipt. Tell the desktop before this process exits.
            if not confirmed and change.operation in PHANTOM_KEYS and self.phantom_fault is not None:
                try:
                    self.phantom_fault.touch(mode=0o600, exist_ok=False)
                except OSError:
                    logging.getLogger(__name__).exception("Could not report unconfirmed 48V")
