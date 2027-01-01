#!/usr/bin/env python3
"""Command-line client for the open-apollo mixer daemon (stdlib only).

    oa-daemon-client.py panel [--watch] [--json]    list preamps and monitor levels (port 4710)
    oa-daemon-client.py panel --meters --watch       display input and output bars
    oa-daemon-client.py direct [--input N] [status|on|off]   input monitoring for this session
    oa-daemon-client.py monitor level -28          local MON level in dB
    oa-daemon-client.py monitor mute on            local MON mute
    oa-daemon-client.py monitor hp -80             independent headphone level in dB
    oa-daemon-client.py input 1 direct off         local input 1 monitoring
    oa-daemon-client.py input 1 gain 38            input gain in whole dB
    oa-daemon-client.py input 1 hpf on             low cut
    oa-daemon-client.py input 2 phase on           invert polarity
    oa-daemon-client.py input 1 source mic         MIC/LINE switch when granted
    oa-daemon-client.py input 1 48v off            MIC phantom power when explicitly granted
    oa-daemon-client.py input 1 pad on             MIC pad when granted
    oa-daemon-client.py input 1 link on            attended bench physical input pair
    oa-daemon-client.py monitor --socket PATH level DB   accept a supervised MON level
    oa-daemon-client.py monitor --socket PATH mute on    accept a supervised MON mute
    oa-daemon-client.py fx status               list physical Console effects and positions
    oa-daemon-client.py fx set 1 1176-mon output 20480   set the active output position
    oa-daemon-client.py fx --json watch --meters        follow input insert changes
    oa-daemon-client.py session                 own the desktop session without a GUI
    oa-daemon-client.py session --status        read the running owner's JSON header
    oa-daemon-client.py session --watch         follow owner status as JSON Lines
    oa-daemon-client.py session --daw [PROFILE] list or select a DAW preference while disconnected
    oa-daemon-client.py audio [--jack-libdir LIB] DIR PROGRAM [ARGS ...]   private stereo I/O
    oa-daemon-client.py desktop DIR        publish stereo input and output in Sound Settings
    oa-daemon-client.py set PATH VALUE     set a control, print the echo
    oa-daemon-client.py get PATH           print the value at PATH
    oa-daemon-client.py watch [--json] [--for SECONDS] PATH...   subscribe, print pushes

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
import shutil
import signal
import socket
import struct
import sys
import textwrap
import time

import oa_fx
import oa_twin_mkii as twin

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
            if not args.json:
                print(f"{time.monotonic() - t0:8.3f} {show(msg)}", flush=True)
                continue
            if not isinstance(msg, dict):
                print("Expected a mixer event object", file=sys.stderr)
                return 1
            try:
                if not oa_fx.emit_event(msg):
                    return 1
            except ValueError:
                print("Invalid JSON in mixer event", file=sys.stderr)
                return 1
            if "error" in msg:
                return 1
        if args.json and conn.eof:
            print("Mixer disconnected", file=sys.stderr)
            return 1
    except KeyboardInterrupt:
        pass
    return 0


def panel_paths(tree, meters=False, *, root=None):
    """Discover panel rows independently of channel count, numbering and gain."""
    groups = tree["children"]
    device = tree.get("properties", {})
    observer = device.get("PanelReadOnly", {}).get("value") is True
    is_twin = observer and twin.is_twin(device)

    def reported(props, key):
        return key in props and (not observer or props[key].get("panel_readback") is True)

    if observer:
        paths = ["/TalkbackOn/value"] if reported(root or {}, "TalkbackOn") else []
        for key in ("FrontPanelFocus", "DirectMonitor", "AltMonSelection"):
            if reported(device, key):
                paths.append(f"/devices/0/{key}/value")
        layout = twin.control_layout(tree)
        if layout and layout.owner == "PanelControls":
            paths.append("/devices/0/PanelControls/value")
        if paths:
            yield "/devices/0", "Front panel", paths
    elif device.get("DirectMonitorAvailable", {}).get("value") is True:
        yield "/devices/0", "Mixer", ["/devices/0/DirectMonitor/value"]

    for kind in ("inputs", "outputs"):
        for index, row in groups.get(kind, {}).get("children", {}).items():
            if not index.isdecimal():
                continue
            props = row.get("properties", {})
            name = props.get("Name", {}).get("value", "")
            base = f"/devices/0/{kind}/{index}"
            children = row.get("children", {})
            if kind == "inputs":
                pre = children.get("preamps", {}).get("children", {}).get("0", {}).get("properties", {})
                if not observer and "Gain" not in pre:
                    continue
                paths = [f"{base}/{key}/value" for key in ("IOType", "Stereo", "DirectMonitor")
                         if reported(props, key)]
                if observer:
                    paths += [f"{base}/{key}/value" for key in ("InputMonitoring", "MonitorMute")
                              if props.get(key, {}).get("panel_session") is True]
                paths += [f"{base}/preamps/0/{key}/value" for key in
                          ("Gain", "48V", "Pad", "LowCut", "Phase", "HiZ") if reported(pre, key)]
            else:
                if not observer and "CRMonitorLevel" not in props:
                    continue
                paths = [f"{base}/{key}/value" for key in
                         ("CRMonitorLevel", "Mute", "DimOn", "MixToMono") if reported(props, key)]
            for lane, meter in children.get("meters", {}).get("children", {}).items():
                # Legacy Twin observers duplicate the mono reading on lane 1.
                if (not observer or is_twin) and kind == "inputs" and lane != "0":
                    continue
                # A full mixer template includes unused surround slots. An
                # observer explicitly marks each supported lane instead.
                if not observer and meters and kind == "outputs" and lane not in ("0", "1"):
                    continue
                if lane.isdecimal() and reported(meter.get("properties", {}), "MeterLevel"):
                    prefix = f"{base}/meters/{lane}/"
                    paths.append(prefix + "MeterLevel/value")
                    if meters:
                        for key in ("MeterPeakLevel", "MeterClip", "Clip"):
                            if reported(meter["properties"], key):
                                paths.append(prefix + key + "/value")
            # The Twin also exposes HP focus on a CUE alias.
            if reported(props, "SelectedOnFront") and not (
                    is_twin and kind == "outputs" and not paths and reported(device, "FrontPanelFocus")):
                paths.append(base + "/SelectedOnFront/value")
            if paths:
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
    return f"Direct monitoring {setting} (analog inputs to the monitor mix)"


def meter_lines(rows, values, *, stored_mic=False, width=None):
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
            if "DirectMonitor" in controls:
                yield "  " + direct_label(controls["DirectMonitor"])
            if "PanelControls" in controls:
                offered = twin.local_controls(controls["PanelControls"])
                if width:
                    yield from textwrap.wrap(offered, width=max(20, width),
                                             initial_indent="  ", subsequent_indent="    ")
                else:
                    yield "  " + offered
            if "FrontPanelFocus" in controls:
                detail.append("Focus " + label(controls["FrontPanelFocus"]).upper())
        elif "InputMonitoring" in controls:
            detail.extend(switches(controls, (("InputMonitoring", "Input monitoring"),
                                              ("MonitorMute", "Mute"))))
            detail.append("Send " + direct_state(controls.get("DirectMonitor")))
        elif "DirectMonitor" in controls:
            detail.append("Monitor " + direct_state(controls["DirectMonitor"]))
        source = controls.get("IOType")
        if stored_mic and "HiZ" in controls and type(controls["HiZ"]) is not bool:
            source = None
        elif stored_mic and controls.get("HiZ") is True:
            # The front jack overrides the stored rear source on this Twin.
            source = "Hi-Z"
        if stored_mic and ("IOType" in controls or "HiZ" in controls):
            detail.append(label(source) if isinstance(source, str) and source else "Source unavailable")
        elif "IOType" in controls:
            detail.append(label(source))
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
        mic = "Mic " if stored_mic and source != "Mic" else ""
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
    fields = ("PanelReadOnly,DeviceOnline,DeviceTypeID,Name,IOType,Gain,48V,Pad,LowCut,Phase,HiZ,CRMonitorLevel,Mute,"
              "DimOn,MixToMono,MeterLevel,Stereo,SelectedOnFront,AltMonSelection,DirectMonitor,"
              "InputMonitoring,MonitorMute,DirectMonitorAvailable,FrontPanelFocus,PanelControls,PanelMonitorOffer")
    if meters:
        fields += ",MeterPeakLevel,MeterClip,Clip"
    # TalkbackOn lives at the root and must have its own readback marker.
    conn.send("get /?recursive=1&propfilter=TalkbackOn," + fields)
    for msg in conn.messages(args.timeout, total=args.timeout):
        if isinstance(msg, dict) and msg.get("path") == "/":
            try:
                tree = msg["data"]["children"]["devices"]["children"]["0"]
                rows = list(panel_paths(tree, meters, root=msg["data"].get("properties")))
            except (KeyError, AttributeError, TypeError):
                print("Invalid panel map", file=sys.stderr)
                return 1
            if rows:
                break
            return 1
    else:
        print("No panel map received", file=sys.stderr)
        return 1
    props = tree.get("properties", {})
    observer = props.get("PanelReadOnly", {}).get("value") is True
    stored_mic = observer and twin.is_twin(props)
    if args.observer and not observer:
        print("Expected a read-only panel observer", file=sys.stderr)
        return 1
    pulse = "/MeterPulse/value"
    if observer:
        conn.send(f"subscribe {pulse}")
        hint = "48V and Pad are MIC settings. " if stored_mic else ""
        twin.control_diagnostic(f"Read-only TCP panel. {hint}Null means unavailable.")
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
            try:
                return oa_fx.emit_event(values, sort_keys=True)
            except ValueError:
                print("Invalid JSON in panel event", file=sys.stderr)
                return False
        if meters:
            cols, height = shutil.get_terminal_size() if interactive else (0, 0)
            lines = list(meter_lines(rows, values, stored_mic=stored_mic,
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
            if "/devices/0/DirectMonitor/value" in group:
                fields.append(direct_label(values["/devices/0/DirectMonitor/value"]))
            for path in group:
                value = values[path]
                if path == "/devices/0/DirectMonitor/value":
                    continue
                if path == "/devices/0/PanelControls/value":
                    fields.append(twin.local_controls(value))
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
                if display() is False:
                    return 1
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


def cmd_monitor(conn: Conn, args) -> int:
    """Discover the live session before sending anything on its private socket."""
    fields = "PanelReadOnly,DeviceOnline," + twin.CONTROL_FIELDS
    conn.send("get /devices/0?recursive=1&func_id=1&propfilter=" + fields)
    for msg in conn.messages(None, args.timeout):
        if not isinstance(msg, dict) or msg.get("path") != "/devices/0":
            continue
        try:
            tag = msg["parameters"]["func_id"]
            if type(tag) is not int or tag != 1 or "error" in msg:
                continue
            tree = msg["data"]
            props = tree["properties"]
            if props["DeviceOnline"]["value"] is not True:
                break
            layout = twin.control_layout(tree)
        except (KeyError, TypeError, AttributeError):
            break
        if not layout:
            break
        if layout.owner == "PanelControls":
            return twin.runtime_request(conn, tree, layout, args, accept_offer, direct_label)
        return twin.supervised_request(args, props[layout.owner].get("value"), accept_offer, direct_label)
    return twin.control_result(args, "unavailable", "No matching local panel backend available")


def accept_offer(args, offer, confirmation):
    with socket.socket(socket.AF_UNIX) as channel:
        channel.settimeout(args.timeout)
        channel.connect(args.socket)
        _, uid, _ = struct.unpack("3i", channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid != os.getuid() or uid == 0:
            return twin.control_result(args, "declined", "Wrong local monitor owner")
        runtime = confirmation is None
        expected = f"{'applied' if runtime else 'verified'} {offer}\n".encode()
        declined = f"declined {offer}\n".encode()
        changed = f"changed {offer}\n".encode()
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
                        message = "Panel change declined before dispatch"
                        if args.verb == "input" and args.operation == "48v":
                            message = "48V change declined before dispatch."
                        return twin.control_result(args, "declined", message)
                    if runtime and getattr(args, "allow_changed", False) and reply == changed:
                        return twin.control_result(
                            args, "changed", "Panel changed again after the write. Check the current setting. Do not retry.")
                    if reply == expected:
                        if confirmation:
                            return twin.control_result(args, "confirmed", confirmation)
                        return 0
                    break
                reply += data
        except (OSError, KeyboardInterrupt):
            pass
    if args.verb == "direct" or (args.verb == "input" and args.operation in ("direct", "monitor", "mute")):
        message = "Direct monitoring may still be on. Mute MON and lower HP to minimum. Do not retry."
    else:
        message = "Panel result unknown. Stop and check the hardware. Do not retry."
    return twin.control_result(args, "unknown", message)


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


def session_events(args):
    """Observe either owner without attaching a renderer or claiming audio."""
    received = False
    try:
        with oa_fx.local_client(oa_fx.SESSION, args.timeout) as peer:
            for state in oa_fx.local_events(peer, args.duration):
                phase = state["phase"]
                if not received and phase != "ready":
                    raise ValueError("no active desktop session")
                if not oa_fx.emit_event(state):
                    return 1
                if not args.watch or phase == "closed":
                    return 0
                if phase in ("absent", "error", "hold"):
                    return 1
                received = True
            return 0
    except KeyboardInterrupt:
        return 0
    except (OSError, EOFError, ValueError, TypeError, KeyError) as error:
        oa_fx.emit_event(dict(phase="unknown" if received else "unavailable", message=str(error)))
        return 1


def cmd_session(parser, args):
    """Exec the desktop owner so interrupt and termination reach it directly."""
    from pathlib import Path
    from zipfile import ZipFile

    if args.host != "127.0.0.1" or args.port is not None:
        parser.error("session only runs on the local desktop, without a daemon port")
    if args.duration is not None and (not args.watch or not math.isfinite(args.duration) or args.duration <= 0):
        parser.error("--for requires --watch and a positive finite duration")
    if args.status or args.watch:
        if not math.isfinite(args.timeout) or args.timeout <= 0:
            parser.error("--timeout must be positive and finite")
        return session_events(args)
    archive = getattr(__loader__, "archive", None)
    if archive:
        root = Path(archive).resolve().parents[1] / "lib/open-apollo/console"
        owner = root / "tools/oa_console.py"
        if not (root / ".installed-by-uaconsole").is_file() or not owner.is_file():
            parser.error("install Console with --desktop-audio to run a session")
        with ZipFile(archive) as app:
            options = json.loads(app.read("desktop.json"))
    else:
        owner = Path(__file__).resolve().with_name("oa_console.py")
        options = []
    if args.check:
        options.append("--check")
    if args.daw is not None:
        options.append("--daw=" + args.daw)
    os.execv(sys.executable, [sys.executable, "-BEs", str(owner), "--headless", *options])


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
    w.add_argument("--json", action="store_true",
                   help="emit one native JSON object per line, fail on error or disconnect")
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
    direct = sub.add_parser("direct", help="analog inputs to the monitor mix for this session")
    direct.set_defaults(path="/devices/0/DirectMonitor/value")
    direct.add_argument("--input", type=int, help="physical input number, starting at 1")
    direct.add_argument("--socket", help="accept a supervised Twin change over a local socket")
    direct.add_argument("value", choices=("status", "on", "off"), nargs="?", default="status")
    twin.add_controls(sub)
    oa_fx.arguments(sub)
    session = sub.add_parser("session", help="run desktop audio in the foreground without a GUI",
                             description="Run the same desktop owner as Console. Prints JSON Lines "
                                         "on lifecycle or route changes. Stop with Ctrl+C or SIGTERM. "
                                         "If Console is already open, use panel and fx directly.")
    mode = session.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="check the installation without starting audio")
    mode.add_argument("--status", action="store_true", help="print the current desktop route and DAW status as JSON")
    mode.add_argument("--watch", action="store_true", help="subscribe to the running owner's status as JSON Lines")
    mode.add_argument("--daw", nargs="?", const="list", metavar="PROFILE",
                      help="list or set the DAW preference for the next connection")
    session.add_argument("--for", dest="duration", type=float, metavar="SECONDS", help="duration for --watch")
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
    if args.verb == "session":
        return cmd_session(p, args)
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
    if args.verb == "fx":
        return oa_fx.run(p, args)
    if args.verb in ("get", "set") and (
            not args.path or "?" in args.path or any(c.isspace() for c in args.path)):
        p.error("expected a single control path without query parameters")
    if args.verb == "watch":
        if args.duration is not None and (not math.isfinite(args.duration) or args.duration <= 0):
            p.error("watch --for requires a finite positive duration")
        if args.json and any(not path.startswith("/") or any(c.isspace() for c in path)
                             for path in args.paths):
            p.error("watch --json expects absolute paths without whitespace")
    if args.verb == "panel" and args.observer and args.host != "127.0.0.1":
        p.error("--observer expects --host 127.0.0.1")
    if args.verb == "direct" and args.input is not None:
        if args.input < 1:
            p.error("input numbers start at 1")
        args.path = f"/devices/0/inputs/{args.input - 1}/DirectMonitor/value"
    twin.validate_control(p, args)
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
        return twin.control_result(args, "unavailable", f"cannot connect to {args.host}:{args.port}: {e}", status=2)
    with conn.sock:
        try:
            if args.verb == "input" or (args.verb == "direct" and args.socket is not None):
                return cmd_monitor(conn, args)
            return {"set": cmd_request, "get": cmd_request, "direct": cmd_request,
                    "watch": cmd_watch, "panel": cmd_panel, "monitor": cmd_monitor}[args.verb](conn, args)
        except OSError as error:
            message = f"Connection failed: {error}"
            if getattr(args, "panel_dispatched", False):
                return twin.control_result(args, "unknown", f"{message}. Check the hardware. Do not retry.")
            return twin.control_result(args, "unavailable", message)


if __name__ == "__main__":
    sys.exit(main())
