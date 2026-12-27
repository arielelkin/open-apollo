#!/usr/bin/env python3
"""Command-line client for the open-apollo mixer daemon (stdlib only).

    oa-daemon-client.py panel [--watch] [--json]    list preamps and monitor levels (port 4710)
    oa-daemon-client.py panel --meters --watch       display input and output bars
    oa-daemon-client.py direct [--input N] [status|on|off]   input monitoring for this session
    oa-daemon-client.py monitor level -28          local MON level in dB
    oa-daemon-client.py monitor mute on            local MON mute
    oa-daemon-client.py monitor hp -80             independent headphone level in dB
    oa-daemon-client.py input 1 direct off         local input 1 monitoring
    oa-daemon-client.py input 1 gain 38            LINE or attended MIC gain in 1 dB steps
    oa-daemon-client.py input 1 hpf on             LINE low cut
    oa-daemon-client.py input 2 phase on           invert LINE polarity
    oa-daemon-client.py input 1 source mic         attended bench MIC/LINE switch
    oa-daemon-client.py input 1 pad on             attended bench MIC pad
    oa-daemon-client.py input 1 link on            attended bench physical input pair
    oa-daemon-client.py monitor --socket PATH level DB   accept a supervised MON level
    oa-daemon-client.py monitor --socket PATH mute on    accept a supervised MON mute
    oa-daemon-client.py audio [--jack-libdir LIB] DIR PROGRAM [ARGS ...]   private stereo I/O
    oa-daemon-client.py desktop DIR        publish stereo input and output in Sound Settings
    oa-daemon-client.py set PATH VALUE     set a control, print the echo
    oa-daemon-client.py get PATH           print the value at PATH
    oa-daemon-client.py watch [--for SECONDS] PATH...   subscribe, print pushes

Examples:
    oa-daemon-client.py set /devices/0/inputs/0/FaderLevel/value -6
    oa-daemon-client.py set /devices/0/inputs/1/Solo/value true
    oa-daemon-client.py get /devices/0/inputs/0/Pan/value
    oa-daemon-client.py watch /devices/0/inputs/0/FaderLevel/value

The daemon speaks NUL-terminated messages: commands are text
("set <path> <value>"), replies and pushes are JSON {"path":..., "data":...}.
Host and port: --host/--port, or OA_DAEMON_HOST / OA_DAEMON_PORT; the
default is 4710 for /dev/ua_apollo0. A second Apollo is 100 higher per index.

VALUE is sent as given: true/false, a number, or a string (quote a string
that contains spaces).  get and set wait for a tagged reply (func_id).
The set echo confirms a daemon response, not physical hardware state.
Exit status: 0 ok,
1 the daemon answered with an error or nothing came back, 2 usage/connection.
"""

import argparse
import json
import math
import os
import re
import shutil
import signal
import socket
import struct
import sys
import textwrap
import time

NUL = b"\x00"
DEFAULT_PORT = 4710


class Conn:
    def __init__(self, host: str, port: int, timeout: float):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.buf = b""
        self.eof = False

    def send(self, text: str) -> None:
        self.sock.sendall(text.encode("utf-8") + NUL)

    def messages(self, timeout, total=None):
        """Yield decoded messages (dict, or the raw text when not JSON)
        until `timeout` seconds pass without data (None = no idle limit)
        or `total` seconds have passed since the call (None = no limit)."""
        end = None if total is None else time.monotonic() + total
        while True:
            while NUL in self.buf:
                if end is not None and time.monotonic() >= end:
                    return
                raw, self.buf = self.buf.split(NUL, 1)
                if not raw:
                    continue
                text = raw.decode("utf-8", errors="replace")
                try:
                    yield json.loads(text)
                except ValueError:
                    yield text
            if end is not None:
                left = end - time.monotonic()
                if left <= 0:
                    return
                self.sock.settimeout(left if timeout is None
                                     else min(timeout, left))
            else:
                self.sock.settimeout(timeout)
            try:
                data = self.sock.recv(65536)
            except socket.timeout:
                return
            if not data:
                self.eof = True
                return
            self.buf += data


def show(msg) -> str:
    return msg if isinstance(msg, str) else json.dumps(msg, separators=(",", ":"))


def cmd_request(conn: Conn, args) -> int:
    # One request per connection. The daemon can also send initial values
    # and subscription pushes for the same path without the request tag.
    direct = args.verb == "direct"
    setting = args.value != "status" if direct else args.verb == "set"
    verb = "set" if setting else "get"
    suffix = f" {args.value}" if setting else ""
    conn.send(f"{verb} {args.path}?func_id=1{suffix}")
    for msg in conn.messages(None, args.timeout):
        if not isinstance(msg, dict) or msg.get("path") != args.path:
            continue
        params = msg.get("parameters")
        tag = params.get("func_id") if isinstance(params, dict) else None
        if type(tag) is not int or tag != 1:
            # Some daemon refusals omit the query parameters.
            if tag is not None or "error" not in msg:
                continue
        if "error" in msg or "data" not in msg:
            print(show(msg), file=sys.stdout if setting else sys.stderr)
            return 1
        if direct:
            value = msg["data"]
            print(direct_label(value, args.input))
            known = ("on", "off") if args.input else ("on", "off", "input1", "input2", "mixed")
            return int(value not in known or (setting and value != args.value))
        if setting:
            print(show(msg))
        else:
            print(json.dumps(msg["data"]))
        return 0
    print(f"no tagged reply for {args.path}", file=sys.stderr)
    return 1


def cmd_watch(conn: Conn, args) -> int:
    for path in args.paths:
        conn.send(f"subscribe {path}")
    t0 = time.monotonic()
    try:
        for msg in conn.messages(None, args.duration):
            print(f"{time.monotonic() - t0:8.3f} {show(msg)}", flush=True)
    except KeyboardInterrupt:
        pass
    return 0


def panel_paths(tree, meters=False):
    """Discover preamps and monitor outputs from the selected device map."""
    groups = tree["children"]
    observer = tree.get("properties", {}).get("PanelReadOnly", {}).get("value") is True

    def reported(props, key):
        return key in props and (not observer or props[key].get("panel_readback") is True)

    if observer:
        paths = ["/TalkbackOn/value"]
        for key in ("FrontPanelFocus", "DirectMonitor", "AltMonSelection"):
            if reported(tree["properties"], key):
                paths.append(f"/devices/0/{key}/value")
        if tree["properties"].get("PanelControls", {}).get("panel_control") is True:
            paths.append("/devices/0/PanelControls/value")
        yield "/devices/0", "Front panel", paths
    elif tree.get("properties", {}).get("DirectMonitorAvailable", {}).get("value") is True:
        yield "/devices/0", "Mixer", ["/devices/0/DirectMonitor/value"]

    for kind in ("inputs", "outputs"):
        for index, row in groups.get(kind, {}).get("children", {}).items():
            if not index.isdecimal():
                continue
            props = row.get("properties", {})
            name = props.get("Name", {}).get("value", "")
            base = f"/devices/0/{kind}/{index}"
            if kind == "inputs":
                pre = row.get("children", {}).get("preamps", {}).get("children", {}).get("0", {})
                if not reported(pre.get("properties", {}), "Gain"):
                    continue
                paths = [f"{base}/{key}/value" for key in ("IOType", "Stereo", "DirectMonitor")
                         if reported(props, key)]
                paths += [f"{base}/preamps/0/{key}/value" for key in
                          ("Gain", "48V", "Pad", "LowCut", "Phase", "HiZ")
                          if reported(pre["properties"], key)]
            else:
                # Older observers carry headphone focus on CUE 1 only.
                # With physical focus available, don't mark two outputs.
                if not reported(props, "CRMonitorLevel") and not (
                        observer and not reported(tree["properties"], "FrontPanelFocus")
                        and reported(props, "SelectedOnFront")):
                    continue
                paths = [f"{base}/{key}/value" for key in
                         ("CRMonitorLevel", "Mute", "DimOn", "MixToMono") if reported(props, key)]
            if reported(props, "SelectedOnFront"):
                paths.append(base + "/SelectedOnFront/value")
            lanes = row.get("children", {}).get("meters", {}).get("children", {})
            for lane, meter in lanes.items():
                # One physical meter per preamp. The map always provides a
                # second lane for stereo pairs, duplicating mono signals.
                if kind == "inputs" and lane != "0":
                    continue
                # The stereo panel mirrors Console. The monitor template
                # also has slots for unused surround channels.
                if meters and kind == "outputs" and lane not in ("0", "1"):
                    continue
                if lane.isdecimal() and reported(meter.get("properties", {}), "MeterLevel"):
                    prefix = f"{base}/meters/{lane}/"
                    paths.append(prefix + "MeterLevel/value")
                    if meters:
                        for key in ("MeterPeakLevel", "MeterClip", "Clip"):
                            if reported(meter["properties"], key):
                                paths.append(prefix + key + "/value")
            yield base, name, paths


def direct_state(value):
    return value.upper() if value in ("on", "off", "changing") else "UNKNOWN"


def direct_label(value, channel=None):
    if not channel and value in ("input1", "input2"):
        return f"Direct monitoring ON for input {value[-1]} only"
    if not channel and value == "mixed":
        return "Direct monitoring MIXED (see panel for individual inputs)"
    setting = direct_state(value)
    if channel:
        return f"Input {channel} monitor {setting}"
    return f"Direct monitoring {setting} (analog inputs to MON)"


def meter_lines(rows, values, *, observer=False, width=None):
    """Render a complete sample. Missing readings never imply a quiet signal."""
    def number(v):
        return type(v) in (int, float) and math.isfinite(v)

    def label(v):
        return "".join(c if " " <= c <= "~" else "?" for c in str(v))[:16]

    def switches(controls, names):
        for key, name in names:
            if key in controls:
                v = controls[key]
                state = "ON" if v is True else "OFF" if v is False else "?"
                yield f"{name} {state}"

    yield "  * selected      dBFS      -60       -40       -20        0"
    for base, name, group in rows:
        controls = {p.split("/")[-2]: values[p] for p in group if "/meters/" not in p}
        selected = "*" if controls.get("SelectedOnFront") is True else " "
        title = selected + label(name or base.removeprefix("/devices/0/"))
        detail = []
        if base == "/devices/0":
            yield "  " + direct_label(controls.get("DirectMonitor"))
            if "PanelControls" in controls:
                offered = local_controls(controls["PanelControls"])
                if width:
                    yield from textwrap.wrap(offered, width=max(20, width),
                                             initial_indent="  ", subsequent_indent="    ")
                else:
                    yield "  " + offered
            if "FrontPanelFocus" in controls:
                detail.append("Focus " + label(controls["FrontPanelFocus"]).upper())
        elif "DirectMonitor" in controls:
            detail.append("Monitor " + direct_state(controls["DirectMonitor"]))
        if "IOType" in controls:
            detail.append(label(controls["IOType"]))
        for key in ("Gain", "CRMonitorLevel"):
            if key in controls:
                v = controls[key]
                detail.append(f"{v:g} dB" if number(v) else "unavailable")
        detail.extend(switches(controls, (("Mute", "Mute"), ("DimOn", "Dim"),
                                         ("MixToMono", "Mono"), ("TalkbackOn", "Talkback"))))
        if "AltMonSelection" in controls:
            detail.append("ALT=" + label(controls["AltMonSelection"]))
        yield (f"{title:<18} " + " ".join(detail)).rstrip()
        # The Twin observer reports stored MIC flags. On the full mixer
        # a LINE Pad property can instead represent a reference level.
        other = controls.get("IOType") in ("Line", "Hi-Z") or controls.get("HiZ") is True
        mic = "Mic " if observer and other else ""
        inputs = list(switches(controls, (("48V", mic + "48V"), ("Pad", mic + "Pad"), ("LowCut", "HPF"),
                                          ("Phase", "Invert"), ("HiZ", "Hi-Z"), ("Stereo", "Link"))))
        if inputs:
            yield "  " + "  ".join(inputs)
        for path in group:
            if not path.endswith("/MeterLevel/value"):
                continue
            prefix = path.removesuffix("MeterLevel/value")
            lane = prefix.split("/")[-2]
            side = {"0": "Left", "1": "Right"}.get(lane, lane) if "/outputs/" in base else "Input"
            value = values[path]
            if not number(value):
                yield f"  {side:<5}  unavailable"
                continue
            peak = values.get(prefix + "MeterPeakLevel/value")
            clipped = any(values.get(prefix + k + "/value") is True for k in ("MeterClip", "Clip"))
            filled = round((max(-60., min(0., value)) + 60) / 2)
            bar = "#" * filled + "." * (30 - filled)
            hold = f"peak {peak:5.1f}" if number(peak) else "          "
            yield f"  {side:<5}  {value:5.1f}  {hold}  [{bar}]" + (" CLIP" if clipped else "")


def cmd_panel(conn: Conn, args) -> int:
    meters = getattr(args, "meters", False)
    fields = ("PanelReadOnly,DeviceOnline,Name,IOType,Gain,48V,Pad,LowCut,Phase,HiZ,CRMonitorLevel,Mute,"
              "DimOn,MixToMono,MeterLevel,Stereo,SelectedOnFront,AltMonSelection,DirectMonitor,"
              "DirectMonitorAvailable,FrontPanelFocus,PanelControls")
    if meters:
        fields += ",MeterPeakLevel,MeterClip,Clip"
    conn.send("get /devices/0?recursive=1&propfilter=" + fields)
    for msg in conn.messages(args.timeout, total=args.timeout):
        if isinstance(msg, dict) and msg.get("path") == "/devices/0":
            try:
                rows = list(panel_paths(msg["data"], meters))
            except (KeyError, AttributeError, TypeError):
                print("Invalid panel map", file=sys.stderr)
                return 1
            if rows:
                break
            return 1
    else:
        print("No panel map received", file=sys.stderr)
        return 1
    observer = msg["data"].get("properties", {}).get("PanelReadOnly", {}).get("value") is True
    if args.observer and not observer:
        print("Expected a read-only panel observer", file=sys.stderr)
        return 1
    pulse = "/MeterPulse/value"
    if observer:
        conn.send(f"subscribe {pulse}")
        print("Read-only TCP panel. "
              "48V and Pad are MIC settings. Null means unavailable.", file=sys.stderr)
    online = "/devices/0/DeviceOnline/value"
    paths = {path for _, _, group in rows for path in group} | {online}
    for path in sorted(paths):
        conn.send(f"subscribe {path}")
    values = {}
    pending = {}
    last_pulse = None
    interactive = meters and args.watch and not args.json and sys.stdout.isatty() and os.getenv("TERM") != "dumb"
    previous_lines = 0

    def display():
        nonlocal previous_lines
        if args.json:
            print(json.dumps(values, sort_keys=True), flush=True)
            return
        if meters:
            cols, height = shutil.get_terminal_size() if interactive else (0, 0)
            lines = list(meter_lines(rows, values, observer=observer,
                                     width=cols - 1 if interactive else None))
            if interactive:
                if previous_lines and previous_lines < height:
                    sys.stdout.write(f"\033[{previous_lines}F")
                    if len(lines) < previous_lines:
                        sys.stdout.write("\033[J")
                lines = ["\033[2K" + line[:max(1, cols - 1)] for line in lines]
                previous_lines = len(lines)
            print("\n".join(lines), flush=True)
            return
        lines = []
        for base, name, group in rows:
            fields = []
            if base == "/devices/0":
                fields.append(direct_label(values.get("/devices/0/DirectMonitor/value")))
            for path in group:
                value = values[path]
                if path == "/devices/0/DirectMonitor/value":
                    continue
                if path == "/devices/0/PanelControls/value":
                    fields.append(local_controls(value))
                elif observer and path.endswith("/Stereo/value"):
                    fields.append(f"Link={value}")
                elif "/meters/" in path:
                    level = "unavailable" if value is None else f"{value:.1f} dBFS"
                    fields.append(f"meter{path.split('/')[-3]}={level}")
                else:
                    fields.append(f"{path.split('/')[-2]}={value}")
            lines.append(f"{base} {name}  " + "  ".join(fields))
        print("\n".join(lines), flush=True)

    deadline = time.monotonic() + args.timeout
    end = time.monotonic() + args.duration if args.duration is not None else None
    dirty = False
    next_print = 0
    initial_only = getattr(args, "initial_only", False)
    displayed = False
    freshness = time.monotonic() + 2 if observer else None
    try:
        while True:
            now = time.monotonic()
            complete = len(values) == len(paths)
            if freshness is not None and now >= freshness:
                print("Panel heartbeat stopped", file=sys.stderr)
                return 1
            if not complete and now >= deadline:
                print("Incomplete panel response", file=sys.stderr)
                return 1
            if displayed and initial_only:
                # Keep checking the entire subscription, including heartbeats
                # and disconnects, without logging every meter transition.
                dirty = False
            if complete and dirty and (now >= next_print or (end and now >= end)):
                display()
                displayed = True
                if not args.watch:
                    return 0
                dirty = False
                next_print = now + .1
            if end is not None and now >= end:
                return 0 if complete else 1
            until = next_print if complete and dirty else end if complete else deadline
            if end is not None:
                until = min(end, until)
            if freshness is not None:
                until = freshness if until is None else min(freshness, until)
            timeout = None if until is None else max(.001, until - now)
            for msg in conn.messages(timeout, total=timeout):
                if observer and isinstance(msg, dict) and msg.get("path") == pulse and type(msg.get("data")) is int:
                    # The first response is cached. Later pulses close a
                    # complete generation, including paired focus changes.
                    tick = msg["data"]
                    if last_pulse is not None and tick > last_pulse:
                        freshness = time.monotonic() + 2
                        if pending:
                            values.update(pending)
                            pending.clear()
                            dirty = True
                    elif last_pulse is not None and tick < last_pulse:
                        print("Panel heartbeat restarted", file=sys.stderr)
                        return 1
                    last_pulse = tick
                    break
                if not isinstance(msg, dict) or msg.get("path") not in paths or "data" not in msg:
                    continue
                if msg["path"] == online and msg["data"] is not True:
                    print("Device disconnected", file=sys.stderr)
                    return 1
                if observer:
                    pending[msg["path"]] = msg["data"]
                else:
                    values[msg["path"]] = msg["data"]
                    dirty = True
                break
            if conn.eof:
                print("Panel disconnected", file=sys.stderr)
                return 1
    except KeyboardInterrupt:
        return 0


OUTPUTS = {"level": "CRMonitorLevel", "hp": "CRMonitorLevel", "mute": "Mute",
           "dim": "DimOn", "mono": "MixToMono"}
INPUTS = {"direct": "DirectMonitor", "gain": "preamps/0/Gain", "hpf": "preamps/0/LowCut",
          "phase": "preamps/0/Phase", "source": "IOType", "pad": "preamps/0/Pad", "link": "Stereo"}
PAIR = ("/devices/0/inputs/0", "/devices/0/inputs/1")


def input_key(op, channel):
    if op == "link":
        return "link"
    return {"source": "micline", "pad": "micpad"}.get(op, op) + str(channel)


KEYS = set(OUTPUTS) | {input_key(op, n) for op in INPUTS for n in (1, 2)}
LINE_KEYS = {input_key(op, n) for op in ("gain", "hpf", "phase") for n in (1, 2)}


def grants(value):
    invalid = "", [], 0, {}
    parts = value.split(" ") if isinstance(value, str) else []
    if len(parts) < 2 or not re.fullmatch("[0-9a-f]{32}", parts[0]):
        return invalid
    names = []
    hp_max = 0
    line_max = {}
    for part in parts[1:]:
        if part in KEYS and part not in names:
            names.append(part)
        elif not hp_max and "hp" in parts and re.fullmatch(r"hpmax[1-9][0-9]{0,2}", part):
            hp_max = int(part[5:])
            if hp_max > 148:
                return invalid
        elif match := re.fullmatch(r"line([12])max([0-9]{2})", part):
            channel, limit = map(int, match.groups())
            if channel in line_max or not 10 <= limit <= 47:
                return invalid
            line_max[channel] = limit
        else:
            return invalid
    # Bare gain, HPF and phase are bench controls. Desktop LINE always
    # supplies both ceilings, even if only one switch is available.
    if line_max and (len(line_max) != 2 or LINE_KEYS.isdisjoint(names)
                     or set(names) - LINE_KEYS - {"level", "mute", "direct1", "direct2", "hp"}
                     or ("hp" in names and not 1 <= hp_max <= 12)):
        return invalid
    return parts[0], names, hp_max, line_max


def local_controls(value):
    _, names, hp_max, line_max = grants(value)
    labels = {"hp": f"hp (up to {(hp_max-192)/2:g} dB)" if hp_max else "hp (lower only)",
              "link": "input 1 link"}
    for n in (1, 2):
        labels[f"micline{n}"] = f"input {n} source"
        labels[f"micpad{n}"] = f"input {n} pad"
        labels[f"gain{n}"] = f"input {n} gain" + (f" (up to {line_max[n]} dB)" if line_max else "")
        labels[f"hpf{n}"] = f"input {n} hpf"
        labels[f"phase{n}"] = f"input {n} phase"
    return "Local controls " + (", ".join(labels.get(k, k) for k in names) or "unavailable")


def panel_output(tree, hp=False):
    # MON reports mute and a level. The HP encoder reports its own level
    # only. CUE and analog outputs lack it.
    outputs = [base for base, _, paths in panel_paths(tree)
               if "/outputs/" in base and base + "/CRMonitorLevel/value" in paths
               and (base + "/Mute/value" in paths) != hp]
    if len(outputs) != 1:
        raise ValueError("ambiguous panel output")
    return outputs[0]


def readback(tree, path):
    node = tree
    parts = path.removeprefix("/devices/0/").split("/")
    for part in parts[:-1]:
        node = node["children"][part]
    prop = node["properties"][parts[-1]]
    if prop.get("panel_readback") is not True:
        raise ValueError("control has no hardware readback")
    return prop["value"]


def check_panel_route(tree, op, channel, line_max, focus, names):
    """Require the corresponding physical setup as well as a session grant."""
    mon = panel_output(tree)
    level = readback(tree, mon + "/CRMonitorLevel")
    mute = readback(tree, mon + "/Mute")
    parked = level == -96 and mute is True
    hp_live = (op == "hp" and not line_max and mute is False and type(level) in (int, float)
               and -95.5 <= level <= -28 and level * 2 == int(level * 2))
    mic_gain = op == "gain" and set(names) == {
        f"gain{channel}", f"micline{channel}", f"micpad{channel}"}
    # Missing desktop keys are common during playback. Only an offered
    # bare input key identifies the bench and its selector requirement.
    offered = op in INPUTS and input_key(op, channel) in names
    bench_line = offered and op in ("gain", "hpf", "phase") and not line_max and not mic_gain
    if offered and (bench_line or mic_gain or op in ("source", "pad", "link")) and focus != "monitor":
        raise ValueError("bench input changes require MON selected")
    if (line_max or (op != "hp" and not bench_line)) and readback(
            tree, panel_output(tree, True) + "/CRMonitorLevel") != -96:
        raise ValueError("input changes require headphones at minimum")
    if not (parked or hp_live):
        if op == "hp":
            raise ValueError("HP needs MON muted at minimum or stereo playback through -28 dB")
        raise ValueError("input changes require MON muted at minimum")
    if ((not bench_line and (readback(tree, mon + "/DimOn") is not False
                             or readback(tree, mon + "/MixToMono") is not False))
            or readback(tree, "/devices/0/DirectMonitor") != "off"
            or readback(tree, PAIR[0] + "/preamps/0/HiZ") is not False):
        raise ValueError("check MON effects, direct monitoring and Hi-Z")

    links, settings = [], []
    for n, base in enumerate(PAIR, 1):
        pre = base + "/preamps/0/"
        if readback(tree, base + "/DirectMonitor") != "off" or readback(tree, pre + "48V") is not False:
            raise ValueError("direct monitoring and 48V must be off on both inputs")
        source = readback(tree, base + "/IOType")
        if n == channel and (op == "pad" or mic_gain):
            if source != "Mic":
                raise ValueError("expected a MIC input")
        elif not (n == channel and op == "source") and source != "Line":
            raise ValueError(f"input {n} must be LINE")
        links.append(readback(tree, base + "/Stereo"))
        gain = readback(tree, pre + "Gain")
        switches = [readback(tree, pre + k) for k in ("Pad", "LowCut", "Phase")]
        allow_zero = (op == "hp" and not line_max) or (bench_line and (op != "gain" or n != channel))
        if (type(gain) not in (int, float) or not (10 <= gain <= 47 or (allow_zero and gain == 0))
                or int(gain) != gain or any(type(v) is not bool for v in switches)):
            raise ValueError("check gain and input switch readings")
        if line_max and gain > line_max[n]:
            raise ValueError(f"input {n} exceeds its LINE gain limit")
        settings.append((gain, switches))
    if any(type(link) is not bool for link in links) or links[0] != links[1]:
        raise ValueError("input link readings disagree")
    if op == "link":
        if settings[0] != settings[1]:
            raise ValueError("link requires two matching LINE inputs")
    elif links[0]:
        raise ValueError("input pair must be unlinked")


def panel_target(tree, args, hp_max=0, line_max=None, names=()):
    """Match one actual readback path, never a default slot in the map."""
    op = "direct" if args.verb == "direct" else args.operation
    mon = panel_output(tree)
    level = readback(tree, mon + "/CRMonitorLevel")
    if type(level) not in (int, float) or not -96 <= level <= 0 or not (2 * float(level)).is_integer():
        raise ValueError("invalid MON level readback")
    if level > -22 and op != "level" and not (op == "mute" and args.value == "on"):
        raise ValueError("above -22 dB, only lowering MON or muting is available")
    if op in INPUTS:
        key = input_key(op, args.input)
        path = PAIR[args.input - 1] + "/" + INPUTS[op]
    else:
        key = op
        path = (panel_output(tree, True) if op == "hp" else mon) + "/" + OUTPUTS[op]

    old = readback(tree, path)
    focus = readback(tree, "/devices/0/FrontPanelFocus")
    if focus not in ("monitor", "headphone", "input1", "input2"):
        raise ValueError("unknown physical focus")
    if op == "direct":
        if (level != -96 or readback(tree, mon + "/Mute") is not True
                or readback(tree, mon + "/DimOn") is not False or readback(tree, mon + "/MixToMono") is not False):
            raise ValueError("direct monitoring requires MON muted at minimum with DIM and MONO off")
        # Only the bench offers a level edit with MON muted at minimum.
        if (args.value == "on" and not ("level" in names and focus == "monitor" and not line_max)
                and readback(tree, panel_output(tree, True) + "/CRMonitorLevel") != -96):
            raise ValueError("set HP to minimum before enabling direct monitoring")
    if line_max or op == "hp" or (op in INPUTS and op != "direct"):
        check_panel_route(tree, op, getattr(args, "input", None), line_max, focus, names)
    if op in ("level", "hp", "gain"):
        if type(old) not in (int, float) or not math.isfinite(old):
            raise ValueError("missing level readback")
        expected = args.value
        if op == "gain":
            if abs(old - expected) != 1:
                raise ValueError("change input gain by exactly 1 dB")
            if line_max and expected > line_max[args.input]:
                raise ValueError(f"input {args.input} gain limited to {line_max[args.input]} dB")
            target = int(expected)
        else:
            if expected > -22 or expected > old + 6:
                raise ValueError("maximum -22 dB, increase up to 6 dB")
            target = int(192 + 2 * expected)
            if op == "hp":
                if not -96 <= old <= 0 or not (2 * float(old)).is_integer():
                    raise ValueError("invalid HP level readback")
                if expected > old and target > hp_max:
                    if not hp_max:
                        raise ValueError("use the physical HP knob to set the headphone limit")
                    raise ValueError(f"next HP setting limited to {(hp_max - 192) / 2:g} dB")
    elif op == "source":
        if old not in ("Mic", "Line"):
            raise ValueError("missing input source readback")
        expected = args.value.capitalize()
        target = int(expected == "Line")
    else:
        expected = args.value if op == "direct" else args.value == "on"
        if (op == "direct" and old not in ("on", "off")) or (op != "direct" and type(old) is not bool):
            raise ValueError("missing switch readback")
        target = int(args.value == "on")
    if expected == old:
        raise ValueError("panel already at requested value")
    return key, target, path + "/value", expected


def runtime_request(conn, tree, args):
    try:
        prop = tree["properties"]["PanelControls"]
        nonce, names, hp_max, line_max = grants(prop["value"])
        if prop.get("panel_control") is not True or not nonce:
            raise ValueError("local panel controls unavailable")
        key, target, path, expected = panel_target(tree, args, hp_max, line_max, names)
        if key not in names:
            raise ValueError(f"{key} unavailable in this panel state")
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        print(f"No change sent ({error})", file=sys.stderr)
        return 1
    if accept_offer(args, f"{nonce} {key} {target}", None):
        return 1
    # The receipt is bound to the exact local operation. Also require a
    # tagged native readback from the same observer connection.
    if key == "link":
        # A pair can only be confirmed by reading both bits together.
        path = "/devices/0"
        conn.send(f"get {path}?recursive=1&func_id=2&propfilter=Stereo")
    else:
        conn.send(f"get {path}?func_id=2")
    for msg in conn.messages(None, args.timeout):
        if not isinstance(msg, dict) or msg.get("path") != path:
            continue
        params = msg.get("parameters")
        if (not isinstance(params, dict) or type(params.get("func_id")) is not int
                or params["func_id"] != 2):
            continue
        value = msg.get("data")
        if key == "link":
            try:
                if not all(readback(value, base + "/Stereo") is expected for base in PAIR):
                    break
            except (KeyError, ValueError, TypeError, AttributeError):
                break
            value = expected
        if ("error" not in msg and value == expected and
                isinstance(value, bool) == isinstance(expected, bool)):
            if key.startswith("direct"):
                print(direct_label(value, args.input))
            else:
                print(f"Panel confirmed {key} {args.value}")
            return 0
        break
    print("Panel readback changed or missing. Check the hardware. Do not retry.", file=sys.stderr)
    return 1


def cmd_monitor(conn: Conn, args) -> int:
    """Discover the live session before sending anything on its private socket."""
    fields = ("PanelReadOnly,DeviceOnline,PanelMonitorOffer,PanelControls,FrontPanelFocus,"
              "CRMonitorLevel,Mute,DimOn,MixToMono,Gain,LowCut,Phase,DirectMonitor,"
              "IOType,Stereo,48V,Pad,HiZ")
    conn.send("get /devices/0?recursive=1&func_id=1&propfilter=" + fields)
    offer = None
    for msg in conn.messages(None, args.timeout):
        if not isinstance(msg, dict) or msg.get("path") != "/devices/0":
            continue
        try:
            tag = msg["parameters"]["func_id"]
            if type(tag) is not int or tag != 1 or "error" in msg:
                continue
            props = msg["data"]["properties"]
            if props["PanelReadOnly"]["value"] is True and props["DeviceOnline"]["value"] is True:
                if "PanelControls" in props:
                    if "PanelMonitorOffer" in props:
                        break
                    return runtime_request(conn, msg["data"], args)
                if props["PanelMonitorOffer"]["panel_control"] is True:
                    offer = props["PanelMonitorOffer"]["value"]
        except (KeyError, TypeError):
            pass
        break
    if args.verb == "input" or (args.verb == "monitor" and args.operation not in ("level", "mute")):
        print("No local panel control available", file=sys.stderr)
        return 1
    if args.verb == "direct":
        requested = f"direct {args.input} {args.value}"
        if not isinstance(offer, str) or not re.fullmatch(r"[a-f0-9]{32} " + requested, offer):
            print("No matching direct monitor change offered", file=sys.stderr)
            return 1
        return accept_offer(args, offer, direct_label(args.value, args.input))
    if not isinstance(offer, str) or not re.fullmatch(r"[a-f0-9]{32} [0-9]{1,3} [01] [0-9]{1,3} [01]", offer):
        print("No supervised monitor change available", file=sys.stderr)
        return 1
    old, muted, new, target = map(int, offer.split()[1:])
    if (max(old, new) > 192 or
            (args.operation == "level" and (old == new or muted != target or args.value != (new-192)/2)) or
            (args.operation == "mute" and (old != new or muted == target or args.value != ("on" if target else "off")))):
        print("Requested change does not match the offered MON transition", file=sys.stderr)
        return 1
    return accept_offer(args, offer, f"Verified MON {(new-192)/2:.1f} dB, mute {'on' if target else 'off'}")


def accept_offer(args, offer, confirmation):
    with socket.socket(socket.AF_UNIX) as channel:
        channel.settimeout(args.timeout)
        channel.connect(args.socket)
        _, uid, _ = struct.unpack("3i", channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid != os.getuid() or uid == 0:
            print("Wrong local monitor owner", file=sys.stderr)
            return 1
        runtime = confirmation is None
        expected = f"{'applied' if runtime else 'verified'} {offer}\n".encode()
        declined = f"declined {offer}\n".encode()
        # The connect timeout is independent of the supervised proof.
        # Allow ten seconds and settling time, as Console does.
        deadline = time.monotonic() + 13
        reply = b""
        try:
            channel.sendall((offer + "\n").encode())
            channel.shutdown(socket.SHUT_WR)
            while len(reply) <= len(declined) and time.monotonic() < deadline:
                channel.settimeout(max(.001, deadline - time.monotonic()))
                data = channel.recv(len(declined) + 1 - len(reply))
                if not data:
                    if runtime and reply == declined:
                        print("Panel change declined before dispatch", file=sys.stderr)
                        return 1
                    if reply == expected:
                        if confirmation:
                            print(confirmation)
                        return 0
                    break
                reply += data
        except (OSError, KeyboardInterrupt):
            pass
    if args.verb == "direct" or getattr(args, "operation", None) == "direct":
        print("Direct monitoring may still be on. Keep MON muted at minimum. Do not retry.", file=sys.stderr)
    else:
        print("Panel result unknown. Stop and check the hardware. Do not retry.", file=sys.stderr)
    return 1


def audio_session(folder):
    """Verify that both private sockets still belong to the ready server."""
    from pathlib import Path
    from stat import S_IMODE

    path = Path(folder)
    uid = os.geteuid()
    if (uid == 0 or not path.is_absolute() or path.resolve(strict=True) != path
            or path.stat().st_uid != uid or S_IMODE(path.stat().st_mode) != 0o700):
        raise ValueError("use the private directory printed by --stereo-session")
    ready = path / "ready"
    pid = int(ready.read_text())
    for address in ("pipewire-0", "pulse/native"):
        with socket.socket(socket.AF_UNIX) as peer:
            peer.settimeout(1)
            peer.connect(str(path / address))
            creds = peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            if struct.unpack("3i", creds)[:2] != (pid, uid):
                raise ValueError("audio server changed")
    if int(ready.read_text()) != pid:
        raise ValueError("stereo session ended")
    return path


def launch_audio(folder, program, jack_libdir=None):
    """Select a running local session only for this process and its children."""
    from pathlib import Path
    path = audio_session(folder)
    env = dict(os.environ, PIPEWIRE_RUNTIME_DIR=folder, PIPEWIRE_REMOTE="pipewire-0",
               PULSE_RUNTIME_PATH=str(path / "pulse"), PULSE_SERVER=f"unix:{path}/pulse/native",
               PULSE_CLIENTCONFIG=str(path / "client.conf"), PULSE_SINK="oa_monitor",
               PULSE_SOURCE="oa_line", ALSA_CONFIG_PATH=str(path / "no-alsa.conf"),
               JACK_DEFAULT_SERVER="pipewire-0", JACK_NO_START_SERVER="1",
               PIPEWIRE_LATENCY="2048/48000")
    if jack_libdir is not None:
        # Never take an executable search path from the session or select a
        # private JACK runtime for arbitrary clients without an explicit opt-in.
        lib = Path(jack_libdir)
        if not lib.is_absolute():
            raise ValueError("use an absolute JACK library directory")
        lib = lib.resolve(strict=True)
        if (any(c in str(lib) for c in ":;$")
                or (path / "graph-libdir").read_text() != str(lib)
                or not all((lib / name).is_file()
                           for name in ("libpipewire-0.3.so.0", "libjack.so.0"))):
            raise ValueError("use the trusted JACK directory matching the stereo session")
        env.update(LD_LIBRARY_PATH=str(lib), PIPEWIRE_MODULE_DIR=str(lib / "pipewire-0.3"),
                   SPA_PLUGIN_DIR=str(lib / "spa-0.2"), PIPEWIRE_PROPS="{ node.async = true }")
    # Python ignores SIGPIPE. A program started from a shell normally
    # receives the default disposition, including in its own pipelines.
    saved = signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    try:
        os.execvpe(program[0], program, env)
    finally:
        signal.signal(signal.SIGPIPE, saved)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        description="open-apollo mixer daemon client (set / get / watch)")
    p.add_argument("--host", default=os.environ.get("OA_DAEMON_HOST",
                                                    "127.0.0.1"))
    p.add_argument("--port", type=int, default=os.environ.get("OA_DAEMON_PORT"))
    p.add_argument("--timeout", type=float, default=1.0,
                   help="seconds to wait for a reply (default 1.0)")
    sub = p.add_subparsers(dest="verb", required=True)
    s = sub.add_parser("set", help="set PATH VALUE")
    s.add_argument("path")
    s.add_argument("value")
    g = sub.add_parser("get", help="get PATH")
    g.add_argument("path")
    w = sub.add_parser("watch", help="watch PATH... (Ctrl-C to stop)")
    w.add_argument("paths", nargs="+")
    w.add_argument("--for", dest="duration", type=float, default=None,
                   metavar="SECONDS", help="stop after this long")
    panel = sub.add_parser("panel", help="discover preamps, outputs and meter levels")
    panel.add_argument("--observer", action="store_true", help="require a read-only panel observer on loopback")
    panel.add_argument("--json", action="store_true", help="show native control paths")
    panel.add_argument("--meters", action="store_true", help="show level bars and available peak and clip data")
    panel.add_argument("--watch", action="store_true", help="follow panel changes")
    panel.add_argument("--initial-only", action="store_true",
                       help="keep watching after printing just the first complete snapshot")
    panel.add_argument("--for", dest="duration", type=float, metavar="SECONDS")
    direct = sub.add_parser("direct", help="analog inputs to MON for this mixer session")
    direct.set_defaults(path="/devices/0/DirectMonitor/value")
    direct.add_argument("--input", type=int, help="physical input number, starting at 1")
    direct.add_argument("--socket", help="accept a supervised Twin change over a local socket")
    direct.add_argument("value", choices=("status", "on", "off"), nargs="?", default="status")
    mon = sub.add_parser("monitor", help="local MON level, mute, DIM and MONO, or independent HP level",
                         description="For desktop HP, keep MON "
                                     "muted at minimum or playing at −28 dB or below after "
                                     "unmuting at minimum. Turn off DIM, MONO and direct monitoring. "
                                     "MON mute does not silence HP.")
    inp = sub.add_parser("input", help="local input monitoring, LINE and bench preamp controls",
                         description="When offered, change LINE gain by 1 dB within the limit "
                                     "shown by panel, switch low cut (hpf) or invert polarity "
                                     "(phase). Mute MON at minimum, set HP to minimum "
                                     "and turn off direct monitoring, DIM and MONO. "
                                     "Source, MIC gain, MIC pad and physical pair link require an attended "
                                     "bench grant with MON selected. Either input number controls the same link.")
    inp.add_argument("input", type=int, choices=(1, 2))
    for control, options, value_help in (
            (mon, OUTPUTS, "absolute dB for level or hp, otherwise on or off"),
            (inp, INPUTS, "mic or line for source, whole dB for gain, otherwise on or off")):
        control.add_argument("--socket", help="private session socket (default $XDG_RUNTIME_DIR/open-apollo/monitor.sock)")
        control.add_argument("operation", choices=tuple(options))
        control.add_argument("value", help=value_help)
    audio = sub.add_parser("audio", help="run an app on a local --stereo-session",
                           description="Start a new app instance. For Firefox, use "
                                       "--no-remote --profile DIR with a dedicated profile.")
    audio.add_argument("--jack-libdir", metavar="LIB",
                       help="select the matching private PipeWire JACK runtime and async scheduling")
    audio.add_argument("directory")
    audio.add_argument("program", nargs=argparse.REMAINDER)
    desktop = sub.add_parser("desktop", help="publish a stereo session to the local PipeWire desktop",
                             description="Expose MON and LINE in Sound Settings. Other local "
                                         "outputs and inputs are muted while this command runs.")
    desktop.add_argument("directory")
    args = p.parse_args(argv)
    if args.verb == "desktop":
        from oa_desktop import serve
        import subprocess
        try:
            serve(audio_session(args.directory))
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
            p.exit(2, f"Desktop audio stopped ({exc})\n")
        return 0
    if args.verb == "audio":
        if not args.program:
            p.error("audio needs a program to run")
        try:
            launch_audio(args.directory, args.program, args.jack_libdir)
        except (ValueError, OSError) as exc:
            p.exit(2, f"Cannot launch on the local stereo session ({exc})\n")
        return 0
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        p.error("--timeout must be positive and finite")
    if args.verb in ("get", "set") and (
            not args.path or "?" in args.path or any(c.isspace() for c in args.path)):
        p.error("expected a single control path without query parameters")
    if args.verb == "panel" and args.observer and args.host != "127.0.0.1":
        p.error("--observer expects --host 127.0.0.1")
    if args.verb == "direct" and args.input is not None:
        if args.input < 1:
            p.error("input numbers start at 1")
        args.path = f"/devices/0/inputs/{args.input - 1}/DirectMonitor/value"
    if args.verb == "direct" and args.socket is not None:
        if (args.host != "127.0.0.1" or not os.path.isabs(args.socket)
                or args.value == "status" or args.input not in (1, 2)):
            p.error("supervised direct needs --input 1 or 2, on or off, 127.0.0.1 and an absolute socket path")
    if args.verb in ("monitor", "input"):
        if args.socket is None:
            args.socket = os.path.join(os.getenv("XDG_RUNTIME_DIR", ""), "open-apollo", "monitor.sock")
        if args.host != "127.0.0.1" or not os.path.isabs(args.socket):
            p.error("panel controls require 127.0.0.1 and an absolute socket path")
        if args.operation in ("level", "hp", "gain"):
            try:
                args.value = float(args.value)
            except ValueError:
                p.error("expected a level in dB")
            if args.operation == "gain":
                if not 10 <= args.value <= 47 or not args.value.is_integer():
                    p.error("gain expects 10 to 47 dB in whole dB increments")
            elif not -96 <= args.value <= 0 or not (args.value * 2).is_integer():
                p.error("level expects -96 to 0 dB in half dB increments")
        elif args.operation == "source":
            if args.value not in ("mic", "line"):
                p.error("source expects mic or line")
        elif args.value not in ("on", "off"):
            p.error(f"{args.operation} expects on or off")
    if args.port is None:
        args.port = DEFAULT_PORT
    if args.verb == "panel":
        if args.initial_only and not args.watch:
            p.error("panel --initial-only requires --watch")
        if args.duration is not None and (not args.watch or not math.isfinite(args.duration)
                                          or args.duration <= 0):
            p.error("panel --for requires --watch and a finite positive duration")

    try:
        conn = Conn(args.host, args.port, args.timeout)
    except OSError as e:
        print(f"cannot connect to {args.host}:{args.port}: {e}",
              file=sys.stderr)
        return 2
    with conn.sock:
        try:
            if args.verb == "input" or (args.verb == "direct" and args.socket is not None):
                return cmd_monitor(conn, args)
            return {"set": cmd_request, "get": cmd_request, "direct": cmd_request,
                    "watch": cmd_watch, "panel": cmd_panel, "monitor": cmd_monitor}[args.verb](conn, args)
        except OSError as error:
            print(f"Connection failed: {error}", file=sys.stderr)
            return 1


if __name__ == "__main__":
    sys.exit(main())
