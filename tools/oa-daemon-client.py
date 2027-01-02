#!/usr/bin/env python3
"""Tiny client for the open-apollo mixer daemon (stdlib only), for titan tests.

    oa-daemon-client.py set PATH VALUE     set a control, print the echo
    oa-daemon-client.py get PATH           print the value at PATH
    oa-daemon-client.py get --plugin PATH  inspect a live input NormalizedValue
    oa-daemon-client.py set --if-plugin ID PATH VALUE  edit that load and print readback
    oa-daemon-client.py get --chain SLOT_PATH  inspect a live native input insert
    oa-daemon-client.py set --if-chain ID --replace-load LOAD SLOT_PATH NAME
    oa-daemon-client.py set --if-chain ID /devices/0/inputs/F/RecordPreEffects/value true|false
    oa-daemon-client.py set --if-chain ID SLOT_PATH NAME  add to an empty slot or remove with ''
    oa-daemon-client.py watch [--for SECONDS] PATH...   subscribe, print pushes
    oa-daemon-client.py --engine-socket /absolute/engine.sock panel [--mute | --set-output FIELD VALUE | --set-gain CHANNEL DB | --set-preamp CHANNEL FIELD VALUE | --watch] [--json]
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
On the private engine socket, --mute requests MON mute. HP remains live.
With output controls enabled, use --set-output level (MON) or hp (headphone)
with an absolute dB value from -96 to 0 in half-dB steps, or use mute,
dim or mono with on or off.
With preamp controls enabled, use --set-gain CHANNEL DB with an absolute gain
from 10 to 65 dB in whole-dB steps on the channel's current source. Use
--set-preamp CHANNEL lowcut|phase|pad on|off for a switch setting or
--set-preamp CHANNEL source mic|line for the rear input source.
Use --set-preamp CHANNEL link on|off on the first input of an offered pair.
Use --set-preamp CHANNEL monitoring|mute on|off for direct monitoring.
Input mute affects only the direct monitor path and never the recording.
Panel JSON separates session choices in "session" from measured DirectMonitor.
Optional PipeWire defaults appear in "desktop" as software status only.
null is still pending. An empty string means unrelated to Apollo or unavailable.

The daemon speaks NUL-terminated messages: commands are text
("set <path> <value>"), replies and pushes are JSON {"path":..., "data":...}.
Host and port: --host/--port, or OA_DAEMON_HOST / OA_DAEMON_PORT; the
default port is 4711 (the daemon itself defaults to 4710 for /dev/ua_apollo0;
pass --port 4710 for a stock start).  A second Apollo is 100 higher per index.

Guarded SET accepts a normalized number from 0 to 1 and the PluginLoadId
from get --plugin. It checks the load again before writing and prints a
fresh parameter snapshot after the echo. A failed readback cannot undo a SET.

For chain edits, use the NativeChainId from get --chain on an input insert
such as /devices/0/inputs/2/effects/0. Pass the exact plug-in title to add
to a vacant slot, or pass an empty argument ('') to remove an existing
load. To replace a loaded plug-in, also pass --replace-load with the
PluginLoadId from the same snapshot and supply a different exact title.
On a supported input with hosted inserts, set RecordPreEffects on that
same chain leader to true (MON, record before ordinary inserts) or false
(REC, print those inserts). Neither choice bypasses Unison processing.
The client prints fresh chain readback after a confirmed edit. Use
--timeout to allow extra time for the owner to prepare a plug-in.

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


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate engine message field")
    return fields


class Conn:
    engine = False
    panel_tick = None

    def __init__(self, host: str, port: int, timeout: float, *, engine_socket=None):
        self.engine = engine_socket is not None
        self.sock = (connect_panel_socket(engine_socket, timeout) if self.engine else
                     socket.create_connection((host, port), timeout=timeout))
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
                if self.engine:
                    msg = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
                    # Float edit receipts require a canonical decimal spelling.
                    # Ordinary tree readbacks are JSON numbers.
                    if (isinstance(msg, dict) and type(msg.get("data")) is float
                            and isinstance(msg.get("parameters"), dict) and "if_panel" in msg["parameters"]
                            and json.loads(raw, parse_float=str)["data"] != show(msg["data"])):
                        raise ValueError("noncanonical engine float receipt")
                    yield msg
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


def request(conn, verb, target, timeout, value=None, *, tagged_errors_only=False):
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
        if not isinstance(msg, dict):
            continue
        if msg.get("path") != path:
            # Offline and heartbeat resets also invalidate a pending edit
            # when they arrive between its request and tagged response.
            if conn.engine and conn.panel_tick is not None:
                panel_push(conn, msg, "/devices/0/DeviceOnline/value")
            continue
        params = msg.get("parameters")
        tag = params.get("func_id") if isinstance(params, dict) else None
        if type(tag) is int and tag == expected:
            return msg
        # The daemon omits parameters on some SET refusals.
        if not tagged_errors_only and tag is None and "error" in msg:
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
CHAIN_FILTER = ("NativePluginHosting,NativeChainSupported,NativeReplacementSupported,"
                "NativeMaxInserts,DeviceOnline,NativeRecordTapSupported,Active,Stereo,SampleRate,"
                "NativeChainId,RecordPreEffects,EffectName,EffectInstance,PluginLoadId,Status")
NATIVE_ID = re.compile(r"[0-9a-f]{32}")


def input_snapshot(conn, timeout, tag, propfilter, device, channel, operation):
    target = f"/?recursive=1&propfilter={propfilter}&func_id={tag}"
    reply = request(conn, "get", target, timeout)
    if not reply or "error" in reply:
        raise ValueError(f"{operation} snapshot unavailable ({show(reply)})")
    root = reply["data"]
    tree = root["children"]["devices"]["children"][device]
    if root["properties"]["NativePluginHosting"]["value"] is not True:
        raise ValueError("native plug-in hosting disabled")
    if tree["properties"]["DeviceOnline"]["value"] is not True:
        raise ValueError("device offline")
    row = tree["children"]["inputs"]["children"][channel]
    return root, row


def plugin_snapshot(conn, args, tag):
    """Check hosting, load and parameter together, including after a tagged SET."""
    device, channel, insert, index = args.plugin_indices
    _, row = input_snapshot(conn, args.timeout, tag, PLUGIN_FILTER, device, channel, "plug-in")
    slot = row["children"]["effects"]["children"][insert]
    props = slot["properties"]
    lease = props["PluginLoadId"]
    load_id = lease["value"]
    if (props["Power"]["value"] is not True or lease.get("readonly") is not True
            or lease.get("type") != "string" or not NATIVE_ID.fullmatch(load_id)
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


def chain_slot(slot):
    props = slot["properties"]
    name = props["EffectName"]
    effect, instance = name["value"], props["EffectInstance"]["value"]
    status = props["Status"]["value"]
    if (not isinstance(status, str) or not isinstance(effect, str)
            or type(instance) is not int or instance < 0
            or name.get("readonly") or name.get("read_only")):
        raise ValueError("invalid native chain slot")
    load = props.get("PluginLoadId", {})
    load_id = load.get("value", "")
    if effect:
        if (instance == 0 or load.get("type") != "string" or load.get("readonly") is not True
                or not isinstance(load_id, str) or not NATIVE_ID.fullmatch(load_id)):
            raise ValueError("native chain slot has no confirmed plug-in load")
    elif instance != 0 or load_id != "":
        raise ValueError("native chain slot is not a confirmed vacancy")
    return dict(EffectName=effect, EffectInstance=instance, PluginLoadId=load_id, Status=status)


def chain_snapshot(conn, args, tag):
    """Check the owner's chain grant and the selected slot in one tree read."""
    conn.sock.settimeout(args.timeout)
    device, channel, insert = args.chain_indices
    root, row = input_snapshot(conn, args.timeout, tag, CHAIN_FILTER, device, channel, "chain")
    maximum = root["properties"]["NativeMaxInserts"]["value"]
    if (root["properties"]["NativeChainSupported"]["value"] is not True
            or type(maximum) is not int or not 1 <= maximum <= 4
            or insert is not None and int(insert) >= maximum):
        raise ValueError("native chain editing unavailable for this insert")
    if (args.replace_load is not None
            and root["properties"].get("NativeReplacementSupported", {}).get("value") is not True):
        raise ValueError("native replacement unavailable")
    chain = row["properties"]["NativeChainId"]
    token = chain["value"]
    if (chain.get("type") != "string" or chain.get("readonly") is not True
            or not isinstance(token, str) or not NATIVE_ID.fullmatch(token)):
        raise ValueError("native chain grant unavailable on this input")
    prop = row["properties"]["RecordPreEffects"]
    policy = prop["value"]
    if type(policy) is not bool:
        raise ValueError("invalid recording mode")
    tap = root["properties"].get("NativeRecordTapSupported", {})
    supported = tap.get("type") == "bool" and tap.get("value") is True
    result = dict(path=args.path, NativeChainId=token, RecordPreEffects=policy)
    if tap:
        result["NativeRecordTapSupported"] = supported
    effects = row["children"]["effects"]["children"]
    if insert is not None:
        slot = chain_slot(effects[insert])
        del slot["EffectInstance"]
        return result | slot

    stereo = row["properties"]["Stereo"]["value"]
    rate = root["properties"]["SampleRate"]["value"]
    if (not supported or prop.get("type") != "bool" or prop.get("readonly") or prop.get("read_only")
            or prop.get("enabled", True) is not True or row["properties"]["Active"]["value"] is not True
            or type(stereo) is not bool or (stereo and int(channel) % 2) or type(rate) is not int):
        raise ValueError("record tap unavailable on this input")
    slots = {str(i): chain_slot(effects[str(i)]) for i in range(maximum)}
    if not any(slot["PluginLoadId"] for slot in slots.values()):
        raise ValueError("record tap requires a hosted input insert")
    # A Unison load also belongs to this chain, but cannot arm a tap by itself.
    preamp = row["children"].get("preamps", {}).get("children", {}).get("0", {})
    unison = preamp.get("children", {}).get("effects", {}).get("children", {}).get("0")
    if unison and unison["properties"].get("EffectName", {}).get("value"):
        slots["preamps/0/effects/0"] = chain_slot(unison)
    if any(slot["Status"] for slot in slots.values()):
        raise ValueError("native chain slot is busy")
    return result | dict(Stereo=stereo, SampleRate=rate, slots=slots)


def cmd_chain(conn, args):
    stage = "inspection"
    try:
        snapshot = chain_snapshot(conn, args, args.tag + 1)
        if args.verb == "set":
            if snapshot["NativeChainId"] != args.if_chain:
                raise ValueError("stale NativeChainId")
            if snapshot.get("Status"):
                raise ValueError("native chain slot is busy")
            guards = f"if_chain={args.if_chain}"
            if args.record_tap:
                if snapshot["RecordPreEffects"] is args.value:
                    raise ValueError("record tap is already in the requested mode")
            elif args.replace_load is not None:
                if snapshot["PluginLoadId"] != args.replace_load:
                    raise ValueError("replacement requires the current PluginLoadId")
                if snapshot["EffectName"] == args.value:
                    raise ValueError("replacement requires a different title")
                guards += f"&if_plugin={args.replace_load}"
            elif args.value and snapshot["EffectName"]:
                raise ValueError("adding requires a vacant insert")
            elif not args.value and not snapshot["PluginLoadId"]:
                raise ValueError("removal requires a known plug-in load")
            path = args.path if args.record_tap else args.path + "/EffectName/value"
            target = f"{path}?{guards}&func_id={args.tag}"
            conn.sock.settimeout(args.timeout)
            stage = "confirmation after SET (outcome unknown)"
            reply = request(conn, "set", target, args.timeout, json.dumps(args.value),
                            tagged_errors_only=True)
            if reply is None:
                return 1
            if (reply["parameters"].get("if_chain") != args.if_chain
                    or ("if_plugin" in reply["parameters"]) != (args.replace_load is not None)
                    or reply["parameters"].get("if_plugin") != args.replace_load):
                raise ValueError("invalid chain SET reply")
            if "error" in reply:
                error = reply["error"]
                if not isinstance(error, str) or not error or "data" in reply:
                    raise ValueError("invalid chain SET refusal")
                # Only a stale precondition guarantees the edit never began.
                # A retirement error can arrive after the new chain has committed.
                if error != "openapollo.stale_chain":
                    raise ValueError(show(reply))
                print(show(reply), file=sys.stderr)
                return 1
            if type(reply["data"]) is not type(args.value) or reply["data"] != args.value:
                raise ValueError("invalid chain SET echo")
            after = chain_snapshot(conn, args, args.tag + 2)
            if after["NativeChainId"] == args.if_chain:
                raise ValueError("unchanged NativeChainId")
            if args.record_tap:
                if after != dict(snapshot, NativeChainId=after["NativeChainId"], RecordPreEffects=args.value):
                    raise ValueError("record tap or chain identities changed unexpectedly")
            elif (after["EffectName"] != args.value
                    or after["PluginLoadId"] == args.replace_load
                    or after["RecordPreEffects"] != snapshot["RecordPreEffects"] or after["Status"]):
                raise ValueError("chain readback did not confirm the requested edit")
            snapshot = after
    except (AttributeError, KeyError, TypeError, ValueError, OSError, KeyboardInterrupt) as e:
        print(f"chain {stage} failed ({e})", file=sys.stderr)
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
SESSION_FIELDS = {"monitoring": ("InputMonitoring", "monitor"), "mute": ("MonitorMute", "imute")}
SESSION_PROPS = tuple(name for name, _ in SESSION_FIELDS.values())
PANEL_INPUT = ("DirectMonitor",) + SESSION_PROPS
PANEL_PREAMP = ("GainTapered",)
PANEL_OUTPUT = ("CRMonitorLevelTapered",)
PANEL_TIMEOUT = 1.0
PANEL_PULSE = "/MeterPulse/value"
DESKTOP_DEFAULTS = ("DefaultSink", "DefaultSource")
OUTPUT_GRANT = " outputs level mute hp dim mono"
MIXER_GRANT = " mixer level mute hp dim mono"
OUTPUT_FIELDS = {
    "level": ("MON level", "Monitor", "CRMonitorLevel", "float"),
    "hp": ("Headphone level", "Headphone", "CRMonitorLevel", "float"),
    "mute": ("MON mute", "Monitor", "Mute", "bool"),
    "dim": ("MON dim", "Monitor", "DimOn", "bool"),
    "mono": ("MON mono", "Monitor", "MixToMono", "bool"),
}
PREAMP_FIELDS = {
    "lowcut": ("LowCut", "low cut"),
    "phase": ("Phase", "phase"),
    "source": ("IOType", "source"),
    "pad": ("Pad", "PAD"),
    "link": ("Stereo", "LINK"),
}
PANEL_EDIT_OPTIONS = ("--mute", "--set-output", "--set-gain", "--set-preamp")
OUTPUT_WINDOW_NS = 2_000_000_000
OUTPUT_QUEUE_NS = 500_000_000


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
                if key in SESSION_PROPS:
                    if "panel_session" not in prop:
                        continue
                    if (prop["panel_session"] is not True or "panel_readback" in prop
                            or prop.get("type") != "bool" or prop.get("readonly") is not True
                            or type(prop.get("value")) is not bool):
                        raise ValueError(f"invalid input monitoring setting at {prefix}/{key}")
                    values[f"{prefix}/{key}/value"] = prop["value"]
                    continue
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


def panel_push(conn, msg, online):
    path = msg.get("path")
    if path == online and ("error" in msg or msg.get("data") is not True):
        raise ValueError("panel device offline")
    if path != PANEL_PULSE:
        return None
    tick = msg.get("data")
    if "error" in msg or type(tick) is not int or tick < 0:
        raise ValueError("invalid panel heartbeat")
    if conn.panel_tick is not None and tick < conn.panel_tick:
        raise ValueError("panel heartbeat restarted")
    conn.panel_tick = tick
    return tick


def panel_snapshots(conn, args, index, keys, *, single_device=False):
    """Prove pulse progress, then re-read values and their current metadata together."""
    base = f"/devices/{index}"
    online = f"{base}/DeviceOnline/value"
    timeout = min(args.timeout, PANEL_TIMEOUT)
    if args.engine_edit:
        timeout = engine_remaining(args, dispatch=True)
    conn.sock.settimeout(timeout if args.engine_edit else args.timeout)
    conn.send(f"subscribe {online}")
    conn.send(f"subscribe {PANEL_PULSE}")
    # Private edits validate every action tag, including those outside the
    # expected device. A filtered GET could silently discard an alias.
    target = "/?recursive=1"
    if not args.engine_edit:
        target += "&propfilter=" + ",".join((*keys, "MeterPulse", "TalkbackOn", *DESKTOP_DEFAULTS))
    conn.panel_tick = None
    pulse = started = None
    tag = 1
    while True:
        if args.engine_edit and tag != 1:
            timeout = engine_remaining(args)
        for msg in conn.messages(None, timeout):
            if not isinstance(msg, dict):
                continue
            tick = panel_push(conn, msg, online)
            if tick is None:
                continue
            if pulse is None:
                pulse = tick
            elif tick > pulse:
                break
        else:
            raise ValueError("panel heartbeat stopped or daemon disconnected")

        if args.engine_edit and tag == 1:
            # The wire timestamp must follow acceptance. Keep the CLI's
            # original dispatch deadline when taking that timestamp.
            started = output_now_ns()
        if args.engine_edit:
            timeout = engine_remaining(args, dispatch=tag == 1)
            conn.sock.settimeout(timeout)
        msg = request(conn, "get", f"{target}&func_id={tag}", timeout)
        if msg is None or "error" in msg:
            raise ValueError("panel snapshot unavailable")
        root = msg["data"]
        devices = root["children"]["devices"]["children"]
        if single_device:
            if set(devices) != {"0"}:
                raise ValueError("expected only device 0")
            tag += 2 if args.engine_edit and tag == 1 else 1  # SET uses tag 2
        tree = devices[index]
        if not panel_read_only(tree):
            raise ValueError("read-only panel marker disappeared")
        pulse = root["properties"]["MeterPulse"]["value"]
        if type(pulse) is not int or pulse < conn.panel_tick:
            raise ValueError("invalid panel snapshot heartbeat")
        conn.panel_tick = pulse
        values = panel_values(tree, base, args.meters, root=root)
        yield root, values, started


def watch_panel_readback(conn, args, index, keys, display):
    before = None
    deadline = time.monotonic() + min(args.timeout, PANEL_TIMEOUT)
    for root, values, _ in panel_snapshots(conn, args, index, keys, single_device=conn.engine):
        # Include software status only in passive displays, after hardware validation.
        app = root["children"].get("openapollo", {})
        props = app.get("children", {}).get("pipewire", {}).get("properties", {})
        pending = False
        for key in DESKTOP_DEFAULTS:
            prop = props.get(key)
            if (isinstance(prop, dict) and prop.get("readonly") is True
                    and prop.get("type") == "string" and "value" in prop
                    and (prop["value"] is None or isinstance(prop["value"], str))):
                values[f"/openapollo/pipewire/{key}/value"] = prop["value"]
                pending |= prop["value"] is None
        # A cold graph poll can finish after the first MeterPulse. Use
        # subsequent heartbeats for a one-shot read only, never for writes.
        if pending and not args.watch and time.monotonic() < deadline:
            continue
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


def engine_actions(root):
    # Check every row before indexed() can skip an alias of a guarded role.
    outputs = root["children"]["devices"]["children"]["0"]["children"]["outputs"]["children"]
    if any(not re.fullmatch(r"0|[1-9][0-9]*", index) for index in outputs):
        raise ValueError("invalid output index")
    # Flattened aliases can shadow a measurement even without an action tag.
    def entries(group):
        for name, entry in group.items():
            if not name or "/" in name:
                raise ValueError("invalid mixer path")
            yield name, entry

    def marked(node, prefix):
        for name, prop in entries(node.get("properties", {})):
            if type(prop.get("panel_readback", False)) is not bool:
                raise ValueError("invalid panel_readback marker")
            if "panel_session" in prop and (name not in SESSION_PROPS or "panel_action" not in prop):
                raise ValueError("invalid input session marker")
            if "panel_action" in prop:
                yield (*prefix, name), prop["panel_action"]
        for name, child in entries(node.get("children", {})):
            yield from marked(child, (*prefix, name))

    actions = {}
    for path, action in marked(root, ()):
        actions["/" + "/".join(path) + "/value"] = action
    return actions


def mute_snapshot(root, values):
    tree = root["children"]["devices"]["children"]["0"]
    grant = tree["properties"]["PanelControls"]
    if (grant.get("type") != "string"
            or grant.get("panel_backend") != "engine-v1"
            or any(grant.get(k) is not True for k in ("panel_control", "panel_mute_only", "readonly"))
            or not re.fullmatch(r"(?:[0-9a-f]{32} mute)?", grant["value"])):
        raise ValueError("invalid MON mute offer")
    actions = engine_actions(root)
    # Bind the marked Mute to the unique physical MON, never HP or a cached value.
    monitor, = (i for i, row in indexed(tree, "outputs")
                if row["properties"]["IOType"]["value"] == "Monitor")
    path = f"/devices/0/outputs/{monitor}/Mute/value"
    output = tree["children"]["outputs"]["children"][monitor]["properties"]
    mute = output["Mute"]
    if (actions != {path: "mute-on"}
            or output["IOType"].get("type") != "string"
            or output["IOType"].get("readonly") is not True
            or mute.get("readonly") is not True):
        raise ValueError("missing guarded MON mute action")
    if mute.get("type") != "bool" or type(values.get(path)) is not bool:
        raise ValueError("missing MON mute readback")
    return grant["value"].partition(" ")[0], path, values[path]


def engine_remaining(args, *, dispatch=False, since=None):
    limit = args.engine_limit_ns
    if dispatch:
        limit = min(limit, args.engine_started_ns + OUTPUT_QUEUE_NS)
    now = output_now_ns()
    if not args.engine_started_ns <= now < limit or (since is not None and now < since):
        raise ValueError("engine output request expired")
    return (limit - now) / 1e9


def cmd_engine_output(conn, args):
    snapshots = panel_snapshots(conn, args, "0", (), single_device=True)
    key = args.panel_key
    preamp_edit = args.set_gain or args.set_preamp
    if args.set_gain:
        label = f"Input {key[4:]} gain"
    elif args.set_preamp:
        channel, field, _ = args.set_preamp[0]
        if field in SESSION_FIELDS:
            setting = "direct monitor mute" if field == "mute" else "direct monitoring"
        else:
            setting = PREAMP_FIELDS[field][1]
        label = f"Input {channel} {setting}"
    else:
        label = OUTPUT_FIELDS[key][0]
    result = "unavailable"
    observed = {}
    try:
        snapshot = next(snapshots)
        root, values, started = snapshot
        tree = root["children"]["devices"]["children"]["0"]
        target = True if args.mute else args.panel_target
        mute_only = "panel_mute_only" in tree["properties"]["PanelControls"]
        if mute_only:
            if not args.mute:
                raise ValueError("output controls unavailable")
            nonce, path, before = mute_snapshot(root, values)
        else:
            offer = output_snapshot(snapshot)
            nonce, readings, _, eligible_preamps, _ = offer
            if preamp_edit and key not in eligible_preamps:
                raise ValueError("no current offer for the requested preamp")
            path, before = readings[key]
        if not nonce or before == target:
            raise ValueError("no current offer or already at the requested setting")

        params = dict(if_panel=nonce, expected=show(before),
                      until_ns=str(started + OUTPUT_WINDOW_NS), func_id=2)
        query = "&".join(f"{k}={v}" for k, v in params.items())
        remaining = engine_remaining(args)
        conn.sock.settimeout(engine_remaining(args, dispatch=True, since=started))
        result = "unknown"
        reply = request(conn, "set", path + "?" + query, remaining, json.dumps(target), tagged_errors_only=True)
        engine_remaining(args)
        if not reply:
            raise ValueError("missing receipt")
        if set(reply) == {"path", "parameters", "error"} and reply["parameters"] == params:
            if reply["error"] == "openapollo.panel_declined":
                result = "declined"
            elif not mute_only and reply["error"] == "openapollo.panel_changed":
                result = "changed"
        else:
            if not mute_only:
                successor = reply["parameters"].get("next_panel")
                if not re.fullmatch("[0-9a-f]{32}", successor) or successor == nonce:
                    raise ValueError("invalid successor")
                params["next_panel"] = successor
            if (set(reply) != {"path", "parameters", "data"} or reply["parameters"] != params
                    or type(reply["data"]) is not type(target) or show(reply["data"]) != show(target)):
                raise ValueError("mismatched receipt")
            if not mute_only:
                current = confirm_output(snapshots, offer, key, target, successor)
                engine_remaining(args)
                observed = current
            result = "confirmed"
    except (AttributeError, KeyError, TypeError, ValueError, OSError, StopIteration, KeyboardInterrupt) as e:
        print(f"{label} request failed ({e})", file=sys.stderr)
    return report_output(args, label, result, observed)


def output_level(db):
    if type(db) not in (int, float) or not -96 <= db <= 0 or int(db * 2) != db * 2:
        raise ValueError("expected a level from -96 to 0 dB in half-dB steps")
    return float(db) or 0.0  # Canonicalize signed zero.


def gain_db(db, *, allow_zero=False):
    if type(db) in (int, float):
        if allow_zero and db == 0:
            return 0.0
        if 10 <= db <= 65 and int(db) == db:
            return float(db)
    raise ValueError("expected a gain from 10 to 65 dB in whole-dB steps")


def link_key(channel):
    return f"link{channel if channel % 2 else channel - 1}"


def stereo_path(channel):
    return f"/devices/0/inputs/{channel - 1}/Stereo/value"


def monitor_routes(inputs, channels, values, readings, eligible_keys):
    sessions = {index for index, row in inputs.items()
                if any("panel_session" in row.get("properties", {}).get(name, {}) for name in SESSION_PROPS)}
    if not sessions:
        return {}

    routes = {}
    # A reported route on a peer without session controls also blocks relays.
    for index, row in inputs.items():
        direct = row.get("properties", {}).get("DirectMonitor", {})
        if not direct.get("panel_readback"):
            continue
        path = f"/devices/0/inputs/{index}/DirectMonitor/value"
        if (not re.fullmatch(r"0|[1-9][0-9]*", index) or direct.get("type") != "string"
                or direct.get("readonly") is not True or values.get(path) not in ("on", "off")):
            raise ValueError("invalid physical direct monitoring route")
        routes[path] = values[path]
    if "on" in routes.values() and any(k.startswith(("source", "pad", "link")) for k in eligible_keys):
        raise ValueError("relay offered during direct monitoring")

    # Session choices survive withdrawn grants. Derive and verify the
    # measured route on every snapshot, even for an unrelated edit.
    for channel, lane in channels.items():
        base = f"/devices/0/inputs/{channel - 1}"
        props = inputs[str(channel - 1)]["properties"]
        if str(channel - 1) not in sessions:
            continue
        for name, prefix in SESSION_FIELDS.values():
            key = f"{prefix}{channel}"
            path = f"{base}/{name}/value"
            readings[key] = (path, values[path])
            lane.append(key)
        monitor = f"monitor{channel}"
        mute = f"imute{channel}"
        active = readings[monitor][1] and not readings[mute][1]
        if routes.get(base + "/DirectMonitor/value") != ("on" if active else "off"):
            raise ValueError("unconfirmed direct monitoring")
        if monitor in eligible_keys or mute in eligible_keys:
            required = {monitor, mute, f"gain{channel}", f"lowcut{channel}", f"phase{channel}"}
            stereo = props["Stereo"]
            if (not required <= eligible_keys or stereo.get("type") != "bool"
                    or stereo.get("readonly") is not True or values.get(stereo_path(channel)) is not False):
                raise ValueError("invalid input monitoring offer")
    return routes


def preamp_snapshot(tree, values, eligible):
    readings, sources = {}, {}
    channels = {}
    eligible_keys = set(eligible)
    inputs = tree["children"]["inputs"]["children"]
    for index, row in inputs.items():
        io = row.get("properties", {}).get("IOType", {})
        preamps = row.get("children", {}).get("preamps", {}).get("children", {})
        observed = {pre_index for pre_index, preamp in preamps.items()
                    if any(preamp.get("properties", {}).get(name, {}).get("panel_readback")
                           for name in PREAMP + PANEL_PREAMP)}
        if not observed and not io.get("panel_readback"):
            continue
        if observed - {"0"} or not re.fullmatch(r"0|[1-9][0-9]*", index):
            raise ValueError("invalid physical preamp path")
        channel = int(index) + 1
        key = f"gain{channel}"
        base = f"/devices/0/inputs/{index}"
        preamp = base + "/preamps/0"
        props = preamps.get("0", {}).get("properties", {})
        path = preamp + "/Gain/value"
        prop = props.get("Gain", {})
        source_path = base + "/IOType/value"
        source = values.get(source_path)
        if (prop.get("type") != "float" or prop.get("readonly") is not True or path not in values
                or io.get("type") != "string" or io.get("readonly") is not True
                or source not in ("Line", "Mic")):
            raise ValueError("missing marked physical preamp readback")
        lane = [key]
        for field, (prop_name, _) in PREAMP_FIELDS.items():
            if field == "link":
                continue  # Validate the pair once both physical preamps are known.
            prop = io if field == "source" else props.get(prop_name, {})
            if "panel_action" not in prop:
                continue
            action = f"{field}{channel}"
            lane.append(action)
            if field == "source":
                readings[action] = (source_path, source)
                continue
            switch_path = f"{preamp}/{prop_name}/value"
            value = values.get(switch_path)
            if prop.get("type") != "bool" or prop.get("readonly") is not True or type(value) is not bool:
                raise ValueError("missing marked physical preamp switch readback")
            if field == "pad" and action in eligible_keys and source != "Mic":
                raise ValueError("PAD requires a Mic source")
            readings[action] = (switch_path, value)
        offered = bool(eligible_keys.intersection(lane)) or link_key(channel) in eligible_keys
        readings[key] = (path, gain_db(values[path], allow_zero=source == "Line" or not offered))
        reported = preamp + "/HiZ/value" in values
        hi_z = None
        if reported:
            sense = props["HiZ"]
            hi_z = sense["value"]
            if (sense.get("type") != "bool" or sense.get("readonly") is not True
                    or (hi_z is not None and type(hi_z) is not bool)
                    or (hi_z is not False and offered)):
                raise ValueError("unconfirmed preamp source")
        sources[channel] = (source, reported, hi_z)
        channels[channel] = lane
    for leader, lane in channels.items():
        if leader % 2 == 0 or "panel_action" not in inputs[str(leader - 1)]["properties"].get("Stereo", {}):
            continue
        key = f"link{leader}"
        linked = values.get(stereo_path(leader))
        for channel in (leader, leader + 1):
            if channel not in channels:
                raise ValueError("missing physical LINK peer")
            stereo = inputs[str(channel - 1)]["properties"]["Stereo"]
            if (stereo.get("type") != "bool" or stereo.get("readonly") is not True
                    or type(linked) is not bool or values.get(stereo_path(channel)) is not linked
                    or (linked and eligible_keys.intersection(channels[channel]))):
                raise ValueError("invalid physical LINK pair")
        readings[key] = (stereo_path(leader), linked)
        lane.append(key)
    routes = monitor_routes(inputs, channels, values, readings, eligible_keys)
    offered = [key for channel in sorted(channels) for key in channels[channel] if key in eligible_keys]
    if not readings or list(eligible) != offered:
        raise ValueError("invalid mixer preamp offer")
    return readings, sources, routes


def output_snapshot(snapshot):
    root, values, _ = snapshot
    tree = root["children"]["devices"]["children"]["0"]
    grant = tree["properties"]["PanelControls"]
    if ("panel_mute_only" in grant
            or grant.get("type") != "string"
            or grant.get("panel_backend") != "engine-v1"
            or grant.get("panel_control") is not True or grant.get("readonly") is not True
            or not re.fullmatch(r"(?:[0-9a-f]{32}(?:" + OUTPUT_GRANT + "|" + MIXER_GRANT
                                + r"(?: (?:gain|lowcut|phase|source|pad|link|monitor|imute)[1-9][0-9]*)*))?", grant["value"])):
        raise ValueError("invalid output offer")
    nonce, _, offer = grant["value"].partition(" ")
    profile, *keys = offer.split(" ")
    mixer = profile == "mixer"

    outputs = {}
    marked_levels = set()
    actions = engine_actions(root)
    for index, row in indexed(tree, "outputs"):
        row_props = row.get("properties", {})
        io = row_props.get("IOType", {})
        role = io.get("value")
        if f"/devices/0/outputs/{index}/CRMonitorLevel/value" in values:
            marked_levels.add(index)
        if role in ("Monitor", "Headphone"):
            if role in outputs or io.get("type") != "string" or io.get("readonly") is not True:
                raise ValueError("invalid output role")
            outputs[role] = (index, row_props)
    if set(outputs) != {"Monitor", "Headphone"} or marked_levels != {i for i, _ in outputs.values()}:
        raise ValueError("expected one observed MON and one observed HP output")

    def marked(role, name, kind):
        index, properties = outputs[role]
        path = f"/devices/0/outputs/{index}/{name}/value"
        prop = properties[name]
        if prop.get("type") != kind or prop.get("readonly") is not True or path not in values:
            raise ValueError(f"missing marked {role} {name} readback")
        return path, values[path]

    readings = {}
    for key, (_, role, name, kind) in OUTPUT_FIELDS.items():
        path, value = marked(role, name, kind)
        if kind == "bool" and type(value) is not bool:
            raise ValueError(f"invalid {role} {name} readback")
        readings[key] = (path, output_level(value) if kind == "float" else value)
    sources = None
    routes = {}
    eligible_preamps = ()
    if mixer:
        eligible_preamps = tuple(keys[len(OUTPUT_FIELDS):])
        preamps, sources, routes = preamp_snapshot(tree, values, eligible_preamps)
        readings.update(preamps)
    expected_actions = {path: key for key, (path, _) in readings.items()}
    if actions != expected_actions:
        raise ValueError("invalid engine output actions")
    return nonce, readings, sources, eligible_preamps, routes


def confirm_output(snapshots, offer, key, target, successor):
    # The receipt is not a measurement. Re-read all measured paths, then
    # require the same grant and readings across a later pulse.
    _, before, sources, eligible_preamps, routes = offer
    expected = before.copy()
    expected[key] = (before[key][0], target)
    snapshot = next(snapshots)
    confirmation = output_snapshot(snapshot)
    # Each snapshot already checks canonical grant order and uniqueness.
    changed = set(eligible_preamps).symmetric_difference(confirmation[3])
    if key.startswith("source"):
        channel = int(key[6:])
        sources = sources.copy()
        sources[channel] = (target, *sources[channel][1:])
        changed.discard(f"pad{channel}")
    elif key.startswith("gain") or key in ("level", "mute", "dim", "mono"):
        # A gain or MON edit can cross the owner's relay eligibility boundary.
        changed = {action for action in changed if not action.startswith(("source", "pad"))}
    observed = {}
    if key.startswith(("monitor", "imute")):
        if ("on" in routes.values()) != ("on" in confirmation[4].values()):
            changed = {action for action in changed if not action.startswith(("source", "pad", "link"))}
        direct = before[key][0].rsplit("/", 2)[0] + "/DirectMonitor/value"
        observed[direct] = confirmation[4][direct]
        routes = {**routes, **observed}
    elif key.startswith("link"):
        leader = int(key[4:])
        # Both snapshots require equal measured Stereo flags on the same pair.
        peer = stereo_path(leader + 1)
        observed[peer] = snapshot[1][peer]
        for channel in (leader, leader + 1):
            changed.difference_update(f"{field}{channel}" for field in ("gain", "monitor", "imute", *PREAMP_FIELDS)
                                      if field != "link")
    elif key not in OUTPUT_FIELDS:
        channel = int(re.search(r"[0-9]+$", key).group())
        changed.discard(link_key(channel))
    if (changed or confirmation[:3] != (successor, expected, sources) or confirmation[4] != routes
            or output_snapshot(next(snapshots)) != confirmation):
        raise ValueError("output readback changed or did not match the receipt")
    path, value = confirmation[1][key]
    return {path: value, **observed}


def output_socket_path(path):
    uid = os.getuid()
    folder_path = os.path.dirname(path)
    folder = os.lstat(folder_path)
    endpoint = os.lstat(path)
    if (uid == 0 or uid != os.geteuid() or os.path.realpath(folder_path) != folder_path
            or folder.st_uid != uid or folder.st_mode != (stat.S_IFDIR | 0o700)
            or endpoint.st_uid != uid or endpoint.st_mode != (stat.S_IFSOCK | 0o600)):
        raise ValueError("expected a private, owned 0600 socket in a 0700 directory")
    return endpoint.st_dev, endpoint.st_ino


def connect_panel_socket(path, timeout):
    identity = output_socket_path(path)
    channel = socket.socket(socket.AF_UNIX)
    try:
        channel.settimeout(timeout)
        channel.connect(path)
        creds = channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        if struct.unpack("3i", creds)[1] != os.getuid() or output_socket_path(path) != identity:
            raise ValueError("socket owner or identity changed")
        return channel
    except BaseException:
        channel.close()
        raise


def output_now_ns():
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


def report_output(args, label, result, observed):
    if args.json:
        print(json.dumps(dict(device="0", result=result, snapshot=observed)))
    if result == "unknown":
        print(f"{label} outcome unknown. Check the hardware. Do not retry.", file=sys.stderr)
    elif result == "declined":
        print(f"{label} declined", file=sys.stderr)
    elif result == "changed":
        print(f"{label} was confirmed and then superseded by a panel change", file=sys.stderr)
    elif result == "confirmed" and not args.json and args.mute:
        print("MON mute confirmed on. HP remains live.")
    elif result == "confirmed" and not args.json:
        value = next(iter(observed.values()))
        if isinstance(value, str):
            setting = value
        elif type(value) is bool:
            setting = "on" if value else "off"
        else:
            setting = f"{value:g} dB"
        print(f"{label} confirmed {setting}.")
    return int(result != "confirmed")


def cmd_panel(conn: Conn, args) -> int:
    if args.engine_edit:
        return cmd_engine_output(conn, args)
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
        if conn.engine and (not observer or index != "0"):
            raise ValueError("expected panel observer at device 0")
        if observer:
            check_panel_online(tree)
        else:
            values = panel_values(tree, base, args.meters)
    except (AttributeError, KeyError, TypeError, ValueError) as e:
        print(f"invalid panel map ({e})", file=sys.stderr)
        return 1

    def display(event, data):
        session = {path: value for path, value in data.items() if path.rsplit("/", 2)[1] in SESSION_PROPS}
        desktop = {path: value for path, value in data.items() if path.startswith("/openapollo/pipewire/")}
        if args.json:
            report = {"device": index, "source": "panel-readback" if observer else "daemon-cache",
                      "hardware_observed": True if observer else None, event: data}
            if session or desktop:
                report[event] = {path: value for path, value in data.items()
                                 if path not in session and path not in desktop}
            if session:
                report["session"] = session
            if desktop:
                report["desktop"] = desktop
            print(json.dumps(report, allow_nan=False), flush=True)
            return
        if event == "snapshot":
            title = ("Read-only hardware panel" if observer else
                     "Cached mixer values (hardware observation unknown)")
            print(f"{base}  {title}")
        rows = {}
        for path, value in data.items():
            parent, key, _ = path.rsplit("/", 2)
            shown = "?" if value is None else json.dumps(value, allow_nan=False)
            if path in session:
                key = "session " + key
            elif path in desktop:
                key = "desktop " + key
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
    argv = sys.argv[1:] if argv is None else list(argv)
    # Capture the gesture before parsing or waiting for the engine connection.
    started_ns = (output_now_ns() if hasattr(time, "CLOCK_BOOTTIME")
                  and any(option in argv for option in PANEL_EDIT_OPTIONS) else None)
    p = argparse.ArgumentParser(
        allow_abbrev=False, description="open-apollo mixer daemon client (set / get / watch / panel)")
    p.add_argument("--engine-socket", action="append", metavar="PATH",
                   help="use a private local engine socket for panel")
    p.add_argument("--host")
    p.add_argument("--port", type=int,
                   help="daemon port (client default 4711, stock mixer 4710)")
    p.add_argument("--timeout", type=float,
                   help="reply timeout in seconds (default 1, 2 for engine edits)")
    p.set_defaults(plugin=False, if_plugin=None, chain=False, if_chain=None, replace_load=None)
    sub = p.add_subparsers(dest="verb", required=True)
    s = sub.add_parser("set", allow_abbrev=False, help="set PATH VALUE")
    set_guard = s.add_mutually_exclusive_group()
    set_guard.add_argument("--if-plugin", action="append", metavar="ID",
                           help="require this PluginLoadId for an input NormalizedValue and print readback")
    set_guard.add_argument("--if-chain", action="append", metavar="ID",
                           help="guard an insert edit or RecordPreEffects (true for MON before inserts, false for REC with inserts)")
    s.add_argument("--replace-load", action="append", metavar="ID",
                   help="with --if-chain, replace this PluginLoadId with a different title")
    s.add_argument("path")
    s.add_argument("value")
    g = sub.add_parser("get", allow_abbrev=False, help="get PATH")
    inspection = g.add_mutually_exclusive_group()
    inspection.add_argument("--plugin", action="store_true",
                            help="inspect a live input NormalizedValue and its PluginLoadId")
    inspection.add_argument("--chain", action="store_true",
                            help="inspect a native input insert, its chain grant and slot identity")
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
    action = panel.add_mutually_exclusive_group()
    action.add_argument("--mute", action="count", default=0,
                        help="request MON mute on the engine socket (HP stays live)")
    action.add_argument("--set-output", action="append", nargs=2, metavar=("FIELD", "VALUE"),
                        help="use engine socket to set level or hp in half-dB steps, or mute, dim or mono on/off")
    action.add_argument("--set-gain", action="append", nargs=2, metavar=("CHANNEL", "DB"),
                        help="set the numbered input on its current source from 10 to 65 dB in whole-dB steps")
    action.add_argument("--set-preamp", action="append", nargs=3, metavar=("CHANNEL", "FIELD", "VALUE"),
                        help="set source mic/line or lowcut, phase, pad, link, monitoring or mute on/off "
                             "(link uses the first input of a pair). Input mute affects only the direct "
                             "monitor path and never the recording.")
    args = p.parse_args(argv)
    args.engine_edit = args.verb == "panel" and bool(args.mute or args.set_output or args.set_gain or args.set_preamp)
    if args.engine_socket is not None:
        if (len(args.engine_socket) != 1 or not os.path.isabs(args.engine_socket[0])
                or args.host is not None or args.port is not None or args.verb != "panel"
                or args.device is not None
                or args.meters or args.mute > 1 or (args.engine_edit and args.watch)):
            p.error("expected --engine-socket PATH panel "
                    "[--mute | --set-output FIELD VALUE | --set-gain CHANNEL DB "
                    "| --set-preamp CHANNEL FIELD VALUE | --watch] [--json]")
        if (not sys.platform.startswith("linux") or not hasattr(time, "CLOCK_BOOTTIME")
                or not hasattr(socket, "SO_PEERCRED")):
            p.error("--engine-socket requires Linux with CLOCK_BOOTTIME and SO_PEERCRED")
        args.engine_socket = args.engine_socket[0]
    else:
        if args.engine_edit:
            p.error("--mute, --set-output, --set-gain and --set-preamp require --engine-socket")
        if args.host is None:
            args.host = os.environ.get("OA_DAEMON_HOST", "127.0.0.1")
        if args.port is None:
            try:
                args.port = int(os.environ.get("OA_DAEMON_PORT", DEFAULT_PORT))
            except ValueError:
                p.error("expected an integer OA_DAEMON_PORT")
    if args.timeout is None:
        args.timeout = OUTPUT_WINDOW_NS / 1e9 if args.engine_edit else 1.0
    if args.verb == "panel":
        args.panel_key = "mute"
    if args.verb == "panel" and args.set_gain:
        if len(args.set_gain) != 1:
            p.error("expected a single --set-gain action")
        channel, value = args.set_gain[0]
        if not re.fullmatch(r"[1-9][0-9]*", channel):
            p.error("expected a positive channel number")
        if not re.fullmatch(r"[1-6][0-9](?:\.0+)?", value):
            p.error("expected a gain from 10 to 65 dB in whole-dB steps")
        try:
            args.panel_target = gain_db(float(value))
        except ValueError as e:
            p.error(str(e))
        args.panel_key = "gain" + channel
    if args.verb == "panel" and args.set_preamp:
        if len(args.set_preamp) != 1:
            p.error("expected a single --set-preamp action")
        channel, field, value = args.set_preamp[0]
        if not re.fullmatch(r"[1-9][0-9]*", channel):
            p.error("expected a positive channel number")
        if field not in PREAMP_FIELDS and field not in SESSION_FIELDS:
            p.error("expected lowcut, phase, source, pad, link, monitoring or mute")
        if field == "link" and channel[-1] in "02468":
            p.error("LINK requires the first input of a pair")
        if field == "source":
            if value not in ("mic", "line"):
                p.error("expected mic or line")
            args.panel_target = value.capitalize()
        else:
            if value not in ("on", "off"):
                p.error("expected on or off")
            args.panel_target = value == "on"
        args.panel_key = (SESSION_FIELDS[field][1] if field in SESSION_FIELDS else field) + channel
    if args.verb == "panel" and args.set_output:
        if len(args.set_output) != 1:
            p.error("expected a single --set-output action")
        args.set_output = args.set_output[0]
        key, value = args.set_output
        if key not in OUTPUT_FIELDS:
            p.error("expected one of level, hp, mute, dim or mono")
        args.panel_key = key
        if OUTPUT_FIELDS[key][3] == "float":
            try:
                if not re.fullmatch(r"-?[0-9]{1,2}(?:\.[05]0*)?", value):
                    raise ValueError("expected a level from -96 to 0 dB in half-dB steps")
                args.panel_target = output_level(float(value))
            except ValueError as e:
                p.error(str(e))
        else:
            if value not in ("on", "off"):
                p.error("expected on or off")
            args.panel_target = value == "on"
    if args.port is not None and not 1 <= args.port <= 65535:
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

        if any(key.lower().replace("-", "_") == "replace_load" for key in params):
            p.error("replacement requires --if-chain and --replace-load")
        if any(key.lower().replace("-", "").replace("_", "").startswith("ifchain")
               and key != "if_chain" for key in params):
            p.error("expected if_chain for a native chain SET")
        if args.verb == "set":
            if args.replace_load is not None:
                if not args.if_chain or len(args.replace_load) != 1 or not args.value:
                    p.error("replacement requires --if-chain, one --replace-load and a new title")
                args.replace_load, = args.replace_load
                if not NATIVE_ID.fullmatch(args.replace_load):
                    p.error("expected a PluginLoadId of 32 lowercase hex digits")
            guards = [(key, value) for key in ("if_plugin", "if_chain")
                      for value in (getattr(args, key) or []) + params.get(key, [])]
            if len(guards) > 1:
                p.error("expected a single SET guard")
            args.if_plugin = args.if_chain = None
            if guards:
                guard, token = guards[0]
                setattr(args, guard, token)
        elif params.keys() & {"if_plugin", "if_chain"}:
            p.error("if_plugin and if_chain apply to SET only")
        if args.chain or args.if_chain is not None:
            handler = cmd_chain
            tap = re.fullmatch(r"/devices/(0)/inputs/(0|[1-9][0-9]?)/RecordPreEffects/value", path)
            args.record_tap = tap is not None
            match = re.fullmatch(r"(/devices/(0)/inputs/(0|[1-9][0-9]?)/effects/([0-3]))"
                                 r"(?:/EffectName(?:/value)?)?", path)
            if tap:
                if (args.verb != "set" or args.replace_load or params.keys() - {"func_id"}
                        or args.value not in ("true", "false")):
                    p.error("use set --if-chain ID /devices/0/inputs/F/RecordPreEffects/value true|false")
                args.path, args.chain_indices = path, (*tap.groups(), None)
                args.value = args.value == "true"
            elif match and not params.keys() - {"func_id", "if_chain"}:
                args.path, *args.chain_indices = match.groups()
            else:
                p.error("expected a device 0 input insert slot or RecordPreEffects/value path")
            if args.verb == "set" and not NATIVE_ID.fullmatch(args.if_chain):
                p.error("expected a NativeChainId of 32 lowercase hex digits")
        if args.plugin or args.if_plugin is not None:
            handler = cmd_plugin
            match = re.fullmatch(r"/devices/([0-9]+)/inputs/([0-9]+)/effects/([0-9]+)/"
                                 r"parameters/([0-9]+)/NormalizedValue(?:/value)?", path)
            if not match or params.keys() - {"func_id", "if_plugin"}:
                p.error("expected an input insert NormalizedValue path")
            args.path, args.plugin_indices = path, match.groups()
            if args.verb == "set":
                if not NATIVE_ID.fullmatch(args.if_plugin):
                    p.error("expected a PluginLoadId of 32 lowercase hex digits")
                try:
                    args.value = float(args.value)
                    if not 0 <= args.value <= 1:
                        raise ValueError
                except ValueError:
                    p.error("expected a normalized number from 0 to 1")

    try:
        if args.engine_socket:
            timeout = args.timeout
            if args.engine_edit:
                args.engine_started_ns = started_ns
                args.engine_limit_ns = started_ns + int(min(args.timeout, OUTPUT_WINDOW_NS / 1e9) * 1e9)
                timeout = min(timeout, OUTPUT_QUEUE_NS / 1e9)
            conn = Conn(None, None, timeout, engine_socket=args.engine_socket)
        else:
            conn = Conn(args.host, args.port, args.timeout)
    except (OSError, OverflowError, ValueError) as e:
        endpoint = args.engine_socket or f"{args.host}:{args.port}"
        print(f"cannot connect to {endpoint}: {e}",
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
