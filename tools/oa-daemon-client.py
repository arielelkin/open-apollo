#!/usr/bin/env python3
"""Tiny client for the open-apollo mixer daemon (stdlib only), for titan tests.

    oa-daemon-client.py set PATH VALUE     set a control, print the echo
    oa-daemon-client.py get PATH           print the value at PATH
    oa-daemon-client.py get --plugin PATH  inspect a live input NormalizedValue
    oa-daemon-client.py set --if-plugin ID PATH VALUE  edit that load and print readback
    oa-daemon-client.py watch [--for SECONDS] PATH...   subscribe, print pushes
    oa-daemon-client.py panel --mute-on /absolute/owner.sock [--json]
    oa-daemon-client.py panel [--device INDEX] [--meters] [--watch] [--json]

Examples:
    oa-daemon-client.py set /devices/0/inputs/0/FaderLevel/value -6
    oa-daemon-client.py set /devices/0/inputs/1/Solo/value true
    oa-daemon-client.py get /devices/0/inputs/0/Pan/value
    oa-daemon-client.py watch /devices/0/inputs/0/FaderLevel/value
    oa-daemon-client.py --port 4710 panel --meters --watch

panel reads cached mixer state or a fresh read-only hardware report from a
panel observer. Defaults, saved settings and software meters (including
placeholder levels) cannot confirm hardware state or signal.
--device selects a tree index within the chosen daemon, independently of
--port. JSON prints a snapshot followed by changed paths only with --watch.
A null value means unavailable. The Twin MkII observer reports the stored
MIC/LINE choice and MIC flags separately from its Hi-Z jack sensor.
Only --mute-on requests a local Twin MkII MON mute. HP remains live.

The daemon speaks NUL-terminated messages: commands are text
("set <path> <value>"), replies and pushes are JSON {"path":..., "data":...}.
Host and port: --host/--port, or OA_DAEMON_HOST / OA_DAEMON_PORT; the
default port is 4711 (the daemon itself defaults to 4710 for /dev/ua_apollo0;
pass --port 4710 for a stock start).  A second Apollo is 100 higher per index.

Guarded SET accepts a normalized number from 0 to 1 and the PluginLoadId
from get --plugin. It checks the load again before writing and prints a
fresh parameter snapshot after the echo. A failed readback cannot undo a SET.

For ordinary SET, VALUE is sent as given: true/false, a number, or a string (quote a string
that contains spaces).  get and set require a numeric func_id echo and
ignore unsolicited pushes. An echo confirms a daemon reply only. Exit status: 0 ok,
1 the daemon answered with an error or nothing came back, 2 usage/connection.
"""

import argparse
import json
import math
import os
import re
import socket
import stat
import struct
import sys
import time
from urllib.parse import parse_qs

NUL = b"\x00"
DEFAULT_PORT = 4711


class Conn:
    def __init__(self, host: str, port: int, timeout: float):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.buf = b""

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
                return
            self.buf += data


def show(msg) -> str:
    return msg if isinstance(msg, str) else json.dumps(msg, separators=(",", ":"))


def request(conn, verb, target, timeout, value=None):
    """Match one transaction even if initial pushes include the same path."""
    path, _, query = target.partition("?")
    params = parse_qs(query, keep_blank_values=True)
    if "func_id" not in params:
        target += ("&" if "?" in target else "?") + "func_id=1"
    expected = int(params.get("func_id", ["1"])[0])
    suffix = f" {value}" if verb == "set" else ""
    deadline = time.monotonic() + timeout
    conn.send(f"{verb} {target}{suffix}")
    if verb == "set" and path.lower() == "/sleep":
        path = "/Sleep"
    elif verb == "get" and path == "ping":
        path = "/ping"
    for msg in conn.messages(None, deadline - time.monotonic()):
        if not isinstance(msg, dict) or msg.get("path") != path:
            continue
        params = msg.get("parameters")
        tag = params.get("func_id") if isinstance(params, dict) else None
        if type(tag) is int and tag == expected:
            return msg
        # The daemon omits parameters on some SET refusals.
        if tag is None and "error" in msg:
            return msg
    detail = " (SET outcome unknown)" if verb == "set" else ""
    print(f"no tagged reply for {path}{detail}", file=sys.stderr)
    return None


def cmd_request(conn: Conn, args) -> int:
    msg = request(conn, args.verb, args.path, args.timeout, getattr(args, "value", None))
    if msg is None:
        return 1
    failed = "error" in msg or "data" not in msg
    if args.verb == "set":
        print(show(msg))
    elif failed:
        print(show(msg), file=sys.stderr)
    else:
        print(json.dumps(msg["data"]))
    return int(failed)


PLUGIN_FILTER = ("NativePluginHosting,DeviceOnline,Power,PluginLoadId,EffectName,"
                 "Name,NormalizedValue,StringValue,StepValue")


def plugin_snapshot(conn, args, tag):
    """Check hosting, load and parameter together, including after a tagged SET."""
    target = f"/?recursive=1&propfilter={PLUGIN_FILTER}&func_id={tag}"
    reply = request(conn, "get", target, args.timeout)
    if not reply or "error" in reply:
        raise ValueError(f"plug-in snapshot unavailable ({show(reply)})")
    root = reply["data"]
    device, channel, insert, index = args.plugin_indices
    tree = root["children"]["devices"]["children"][device]
    if root["properties"]["NativePluginHosting"]["value"] is not True:
        raise ValueError("native plug-in hosting disabled")
    if tree["properties"]["DeviceOnline"]["value"] is not True:
        raise ValueError("device offline")
    row = tree["children"]["inputs"]["children"][channel]
    slot = row["children"]["effects"]["children"][insert]
    props = slot["properties"]
    lease = props["PluginLoadId"]
    load_id = lease["value"]
    if (props["Power"]["value"] is not True or lease.get("readonly") is not True
            or lease.get("type") != "string" or not re.fullmatch("[0-9a-f]{32}", load_id)
            or (args.if_plugin is not None and load_id != args.if_plugin)):
        raise ValueError("inactive or stale plug-in load")
    param = slot["children"]["parameters"]["children"][index]["properties"]
    norm = param["NormalizedValue"]
    if norm.get("type") != "float" or norm.get("readonly") or norm.get("read_only"):
        raise ValueError("expected a writable normalized parameter")
    value = norm["value"]
    effect = props["EffectName"]["value"]
    name, text = param["Name"]["value"], param["StringValue"]["value"]
    if (not effect or not all(isinstance(s, str) for s in (effect, name, text))
            or type(value) not in (int, float) or not 0 <= value <= 1):
        raise ValueError("invalid plug-in parameter")
    result = dict(path=args.path, PluginLoadId=load_id, EffectName=effect,
                  Name=name, NormalizedValue=value, StringValue=text)
    if "StepValue" in param:
        step = param["StepValue"]["value"]
        if type(step) not in (int, str):
            raise ValueError("invalid StepValue")
        result["StepValue"] = step
    return result


def cmd_plugin(conn, args):
    stage = "inspection"
    try:
        snapshot = plugin_snapshot(conn, args, args.tag + 1)
        if args.verb == "set":
            target = f"{args.path}?if_plugin={args.if_plugin}&func_id={args.tag}"
            reply = request(conn, "set", target, args.timeout, args.value)
            if reply is None:
                return 1
            if "error" in reply:
                print(show(reply), file=sys.stderr)
                return 1
            stage = "confirmation after SET (outcome unknown)"
            if (reply["parameters"].get("if_plugin") != args.if_plugin
                    or type(reply["data"]) not in (int, float) or reply["data"] != args.value):
                raise ValueError("invalid guarded SET reply")
            snapshot = plugin_snapshot(conn, args, args.tag + 2)
    except (AttributeError, KeyError, TypeError, ValueError) as e:
        print(f"plug-in {stage} failed ({e})", file=sys.stderr)
        return 1
    print(show(snapshot))
    return 0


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


INPUT = ("IOType", "Stereo", "SelectedOnFront")
PREAMP = ("Gain", "48V", "Pad", "LowCut", "Phase", "HiZ")
OUTPUT = ("CRMonitorLevel", "Mute", "DimOn", "MixToMono", "SelectedOnFront")
METER = ("MeterLevel", "MeterPeakLevel", "MeterClip", "Clip")
PANEL_DEVICE = ("FrontPanelFocus", "AltMonSelection", "DirectMonitor")
PANEL_INPUT = ("DirectMonitor",)
PANEL_PREAMP = ("GainTapered",)
PANEL_OUTPUT = ("CRMonitorLevelTapered",)
PANEL_TIMEOUT = 1.0
PANEL_PULSE = "/MeterPulse/value"


def indexed(node, group):
    for index, child in node.get("children", {}).get(group, {}).get("children", {}).items():
        if index.isascii() and index.isdecimal():
            yield index, child


def panel_value(value):
    return None if isinstance(value, float) and not math.isfinite(value) else value


def panel_read_only(tree):
    props = tree.get("properties", {})
    if "PanelReadOnly" not in props:
        return False
    marker = props["PanelReadOnly"]
    if not isinstance(marker, dict) or type(marker.get("value")) is not bool:
        raise ValueError("invalid PanelReadOnly marker")
    return marker["value"]


def check_panel_online(tree):
    if tree.get("properties", {}).get("DeviceOnline", {}).get("value") is not True:
        raise ValueError("panel device offline")


def panel_values(tree, base, meters, *, root=None):
    """Extract this device's cached controls or its marked hardware readings."""
    observer = panel_read_only(tree)
    values = {}

    def add(node, prefix, keys):
        props = node.get("properties", {})
        for key in keys:
            if key not in props:
                continue
            prop = props[key]
            if observer:
                marker = prop.get("panel_readback", False)
                if type(marker) is not bool:
                    raise ValueError(f"invalid panel_readback marker at {prefix}/{key}")
                if not marker:
                    continue
            values[f"{prefix}/{key}/value"] = panel_value(prop.get("value"))

    if observer:
        check_panel_online(tree)
        if root is not None:
            add(root, "", ("TalkbackOn",))
        add(tree, base, PANEL_DEVICE)

    for kind in ("inputs", "outputs"):
        for index, row in indexed(tree, kind):
            path = f"{base}/{kind}/{index}"
            if kind == "inputs":
                preamps = [(i, pre) for i, pre in indexed(row, "preamps")
                           if observer or "Gain" in pre.get("properties", {})]
                if not observer and not preamps:
                    continue
                add(row, path, INPUT + PANEL_INPUT if observer else ("Name",) + INPUT)
                for i, pre in preamps:
                    add(pre, f"{path}/preamps/{i}", PREAMP + PANEL_PREAMP if observer else PREAMP)
            else:
                if not observer and "CRMonitorLevel" not in row.get("properties", {}):
                    continue
                add(row, path, OUTPUT + PANEL_OUTPUT if observer else ("Name",) + OUTPUT)
            if meters:
                for lane, meter in indexed(row, "meters"):
                    # Stock maps include unused surround slots. Show only
                    # the first pair, by index, without assuming live audio.
                    if observer or lane in ("0", "1"):
                        add(meter, f"{path}/meters/{lane}", METER)
    if not values:
        raise ValueError("no panel readbacks" if observer else "no preamps or monitor outputs")
    if not observer:
        add(tree, base, ("DeviceOnline", "Name"))
    return values


def panel_snapshots(conn, args, index, keys):
    """Prove pulse progress, then re-read values and their current metadata together."""
    base = f"/devices/{index}"
    online = f"{base}/DeviceOnline/value"
    conn.sock.settimeout(args.timeout)
    conn.send(f"subscribe {online}")
    conn.send(f"subscribe {PANEL_PULSE}")
    timeout = min(args.timeout, PANEL_TIMEOUT)
    target = "/?recursive=1&propfilter=" + ",".join((*keys, "MeterPulse", "TalkbackOn"))
    pulse = None
    tag = 1
    while True:
        for msg in conn.messages(None, timeout):
            if not isinstance(msg, dict):
                continue
            path = msg.get("path")
            if path == online and ("error" in msg or msg.get("data") is not True):
                raise ValueError("panel device offline")
            if path != PANEL_PULSE:
                continue
            tick = msg.get("data")
            if "error" in msg or type(tick) is not int or tick < 0:
                raise ValueError("invalid panel heartbeat")
            if pulse is None:
                pulse = tick
            elif tick < pulse:
                raise ValueError("panel heartbeat restarted")
            elif tick > pulse:
                break
        else:
            raise ValueError("panel heartbeat stopped or daemon disconnected")

        msg = request(conn, "get", f"{target}&func_id={tag}", timeout)
        if msg is None or "error" in msg:
            raise ValueError("panel snapshot unavailable")
        root = msg["data"]
        devices = root["children"]["devices"]["children"]
        if args.mute_on is not None:
            if set(devices) != {"0"}:
                raise ValueError("expected only device 0")
            tag += 1
        tree = devices[index]
        if not panel_read_only(tree):
            raise ValueError("read-only panel marker disappeared")
        pulse = root["properties"]["MeterPulse"]["value"]
        if type(pulse) is not int or pulse < tick:
            raise ValueError("invalid panel snapshot heartbeat")
        values = panel_values(tree, base, args.meters, root=root)
        yield tree, values


def watch_panel_readback(conn, args, index, keys, display):
    before = None
    for _, values in panel_snapshots(conn, args, index, keys):
        if before is None:
            display("snapshot", values)
            if not args.watch:
                return 0
        else:
            changes = {path: value for path, value in values.items()
                       if path not in before or type(value) is not type(before[path]) or value != before[path]}
            changes.update(dict.fromkeys(path for path in before if path not in values))
            if changes:
                display("changes", changes)
        before = values


def mute_snapshot(snapshots):
    tree, values = next(snapshots)
    props = tree["properties"]
    grant = props["PanelControls"]
    if (props["DeviceTypeID"]["value"] != "Apollo Twin MkII"
            or grant.get("type") != "string"
            or grant.get("panel_backend") != "twin-mkii-v1"
            or any(grant.get(k) is not True for k in ("panel_control", "panel_mute_only", "readonly"))
            or not re.fullmatch(r"(?:[0-9a-f]{32} mute)?", grant["value"])):
        raise ValueError("invalid Twin MkII mute offer")
    # Bind the marked Mute to the unique physical MON, never HP or a cached value.
    monitor, = (i for i, row in indexed(tree, "outputs")
                if row["properties"]["IOType"]["value"] == "Monitor")
    path = f"/devices/0/outputs/{monitor}/Mute/value"
    mute = tree["children"]["outputs"]["children"][monitor]["properties"]["Mute"]
    if mute.get("type") != "bool" or type(values.get(path)) is not bool:
        raise ValueError("missing MON mute readback")
    return grant["value"], path, values[path]


def cmd_mute_on(conn, args):
    keys = ("DeviceOnline", "PanelReadOnly", "DeviceTypeID", "PanelControls", "IOType", "Mute")
    snapshots = panel_snapshots(conn, args, "0", keys)
    result = "unavailable"
    observed = {}
    try:
        offer, path, before = mute_snapshot(snapshots)
        if not offer or before:
            raise ValueError("MON mute-on unavailable")
        line = (offer + " 1\n").encode()
        uid = os.getuid()
        folder = os.lstat(os.path.dirname(args.mute_on))
        endpoint = os.lstat(args.mute_on)
        if (not uid or folder.st_uid != uid or folder.st_mode != (stat.S_IFDIR | 0o700)
                or endpoint.st_uid != uid or not stat.S_ISSOCK(endpoint.st_mode)):
            raise ValueError("expected an owned socket in a private 0700 directory")
        with socket.socket(socket.AF_UNIX) as channel:
            channel.settimeout(args.timeout)
            channel.connect(args.mute_on)
            creds = channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            if struct.unpack("3i", creds)[1] != uid:
                raise ValueError("wrong socket owner")
            result = "unknown"
            deadline = time.monotonic() + args.timeout
            channel.sendall(line)
            channel.shutdown(socket.SHUT_WR)
            reply = b""
            while len(reply) <= len(b"declined " + line):
                channel.settimeout(max(0, deadline - time.monotonic()))
                data = channel.recv(128)
                if not data:
                    break
                reply += data
        if reply == b"declined " + line:
            result = "declined"
        elif reply == b"applied " + line:
            updated, current, after = mute_snapshot(snapshots)
            if current == path:
                observed[path] = after
                if not updated and after:
                    result = "confirmed"
    except (AttributeError, KeyError, TypeError, ValueError, OSError, KeyboardInterrupt) as e:
        print(f"MON mute request failed ({e})", file=sys.stderr)
    if args.json:
        print(json.dumps(dict(device="0", result=result, snapshot=observed)))
    if result == "unknown":
        print("MON mute outcome unknown. Check the hardware. Do not retry.", file=sys.stderr)
    elif result == "declined":
        print("MON mute declined", file=sys.stderr)
    elif result == "confirmed" and not args.json:
        print("MON mute confirmed on. HP remains live.")
    return int(result != "confirmed")


def cmd_panel(conn: Conn, args) -> int:
    if args.mute_on is not None:
        return cmd_mute_on(conn, args)
    keys = ("DeviceOnline", "Name", "PanelReadOnly") + INPUT + PREAMP + OUTPUT
    keys += PANEL_DEVICE + PANEL_INPUT + PANEL_PREAMP + PANEL_OUTPUT
    if args.meters:
        keys += METER
    keys = tuple(dict.fromkeys(keys))
    target = "/devices?recursive=1&propfilter=" + ",".join(keys)
    msg = request(conn, "get", target, args.timeout)
    if msg is None:
        return 1
    if "error" in msg:
        print(show(msg), file=sys.stderr)
        return 1
    try:
        devices = msg["data"]["children"]
        index = args.device
        if index is None:
            if len(devices) != 1:
                raise ValueError("expected one device, select a tree index with --device")
            index = next(iter(devices))
        if not index.isascii() or not index.isdecimal() or index not in devices:
            raise ValueError("device index absent from mixer tree")
        base = f"/devices/{index}"
        tree = devices[index]
        observer = panel_read_only(tree)
        if observer:
            check_panel_online(tree)
        else:
            values = panel_values(tree, base, args.meters)
    except (AttributeError, KeyError, TypeError, ValueError) as e:
        print(f"invalid panel map ({e})", file=sys.stderr)
        return 1

    def display(event, data):
        if args.json:
            print(json.dumps({"device": index,
                              "source": "panel-readback" if observer else "daemon-cache",
                              "hardware_observed": True if observer else None, event: data},
                             allow_nan=False), flush=True)
            return
        if event == "snapshot":
            title = ("Read-only hardware panel" if observer else
                     "Cached mixer values (hardware observation unknown)")
            print(f"{base}  {title}")
        rows = {}
        for path, value in data.items():
            parent, key, _ = path.rsplit("/", 2)
            shown = "?" if value is None else json.dumps(value, allow_nan=False)
            rows.setdefault(parent, []).append(f"{key}={shown}")
        for parent, items in rows.items():
            print(parent or "/", *items, flush=True)

    if observer:
        try:
            return watch_panel_readback(conn, args, index, keys, display)
        except (AttributeError, KeyError, TypeError, ValueError) as e:
            print(f"invalid panel readback ({e})", file=sys.stderr)
            return 1

    display("snapshot", values)
    if not args.watch:
        return 0
    conn.sock.settimeout(args.timeout)
    for path in values:
        conn.send(f"subscribe {path}")
    for msg in conn.messages(None):
        if not isinstance(msg, dict):
            continue
        path = msg.get("path")
        if not isinstance(path, str) or path not in values:
            continue
        if "error" in msg or "data" not in msg:
            print(show(msg), file=sys.stderr)
            return 1
        value = panel_value(msg["data"])
        if type(value) is not type(values[path]) or value != values[path]:
            values[path] = value
            display("changes", {path: value})
    print("mixer disconnected", file=sys.stderr)
    return 1


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        description="open-apollo mixer daemon client (set / get / watch / panel)")
    p.add_argument("--host", default=os.environ.get("OA_DAEMON_HOST",
                                                    "127.0.0.1"))
    p.add_argument("--port", type=int, default=os.environ.get("OA_DAEMON_PORT", DEFAULT_PORT),
                   help="daemon port (client default 4711, stock mixer 4710)")
    p.add_argument("--timeout", type=float,
                   help="reply timeout in seconds (default 1, or 4 for --mute-on)")
    p.set_defaults(plugin=False, if_plugin=None)
    sub = p.add_subparsers(dest="verb", required=True)
    s = sub.add_parser("set", allow_abbrev=False, help="set PATH VALUE")
    s.add_argument("--if-plugin", action="append", metavar="ID",
                   help="require this PluginLoadId for an input NormalizedValue and print readback")
    s.add_argument("path")
    s.add_argument("value")
    g = sub.add_parser("get", allow_abbrev=False, help="get PATH")
    g.add_argument("--plugin", action="store_true",
                   help="inspect a live input NormalizedValue and its PluginLoadId")
    g.add_argument("path")
    w = sub.add_parser("watch", help="watch PATH... (Ctrl-C to stop)")
    w.add_argument("paths", nargs="+")
    w.add_argument("--for", dest="duration", type=float, default=None,
                   metavar="SECONDS", help="stop after this long")
    panel = sub.add_parser("panel", allow_abbrev=False, help="show preamp and monitor settings",
                          description="Show cached mixer values or fresh observer readback.")
    panel.add_argument("--device", help="device index in this daemon's tree")
    panel.add_argument("--json", action="store_true", help="emit one JSON object per line")
    panel.add_argument("--meters", action="store_true", help="include meter readings")
    panel.add_argument("--watch", action="store_true", help="print changes until Ctrl-C")
    panel.add_argument("--mute-on", metavar="SOCKET",
                       help="request Twin MkII MON mute via an absolute local socket path (HP stays live)")
    args = p.parse_args(argv)
    if args.timeout is None:
        # Two seconds for the native control, then a fresh observer read.
        args.timeout = 4.0 if args.verb == "panel" and args.mute_on is not None else 1.0
    if args.verb == "panel" and args.mute_on is not None:
        if (args.host != "127.0.0.1" or args.device not in (None, "0") or args.watch
                or args.meters or not os.path.isabs(args.mute_on)):
            p.error("--mute-on requires an absolute socket path, 127.0.0.1, device 0 and no --watch or --meters")
    if not 1 <= args.port <= 65535:
        p.error("expected a port from 1 to 65535")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        p.error("--timeout must be positive and finite")
    handler = {"set": cmd_request, "get": cmd_request,
               "watch": cmd_watch, "panel": cmd_panel}[args.verb]
    if args.verb in ("get", "set"):
        path, _, query = args.path.partition("?")
        if not path or (args.verb == "set" and any(c.isspace() for c in args.path)):
            p.error("expected a control path")
        params = parse_qs(query, keep_blank_values=True)
        tags = params.get("func_id", ["1"])
        try:
            tag, = tags
            args.tag = int(tag)
        except ValueError:
            p.error("expected one integer func_id")

        if args.verb == "set":
            guards = (args.if_plugin or []) + params.get("if_plugin", [])
            if len(guards) > 1:
                p.error("expected a single if_plugin")
            args.if_plugin = guards[0] if guards else None
        elif "if_plugin" in params:
            p.error("if_plugin applies to SET only")
        if args.plugin or args.if_plugin is not None:
            handler = cmd_plugin
            match = re.fullmatch(r"/devices/([0-9]+)/inputs/([0-9]+)/effects/([0-9]+)/"
                                 r"parameters/([0-9]+)/NormalizedValue(?:/value)?", path)
            if not match or params.keys() - {"func_id", "if_plugin"}:
                p.error("expected an input insert NormalizedValue path")
            args.path, args.plugin_indices = path, match.groups()
            if args.verb == "set":
                if not re.fullmatch("[0-9a-f]{32}", args.if_plugin):
                    p.error("expected a PluginLoadId of 32 lowercase hex digits")
                try:
                    args.value = float(args.value)
                    if not 0 <= args.value <= 1:
                        raise ValueError
                except ValueError:
                    p.error("expected a normalized number from 0 to 1")

    try:
        conn = Conn(args.host, args.port, args.timeout)
    except (OSError, OverflowError) as e:
        print(f"cannot connect to {args.host}:{args.port}: {e}",
              file=sys.stderr)
        return 2
    with conn.sock:
        try:
            return handler(conn, args)
        except (OSError, ValueError) as e:
            detail = " (SET outcome unknown)" if args.verb == "set" else ""
            print(f"mixer communication failed ({e}){detail}", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            return 0 if args.verb == "panel" and args.watch else 1


if __name__ == "__main__":
    sys.exit(main())
