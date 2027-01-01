# SPDX-License-Identifier: GPL-2.0-only
"""Apollo Twin MkII DUO desktop endpoints and local panel control protocol."""
import json
import math
import os
import re
import sys
from typing import NamedTuple

DESKTOP_ENDPOINTS = {
    "sink": ("open_apollo_twin_mkii_mon", "oa_monitor", "Apollo Twin MkII MON L/R"),
    "source": ("open_apollo_twin_mkii_line", "oa_line", "Apollo Twin MkII LINE 1/2"),
}

BACKEND = "twin-mkii-v1"
CONTROL_FIELDS = ("DeviceTypeID,PanelMonitorOffer,PanelControls,FrontPanelFocus,AltMonSelection,"
                  "CRMonitorLevel,Mute,DimOn,MixToMono,Gain,LowCut,Phase,DirectMonitor,"
                  "InputMonitoring,MonitorMute,IOType,Stereo,48V,Pad,HiZ")


def is_twin(props):
    # DeviceName is an editable label in Console, not a model identity.
    return props.get("DeviceTypeID", {}).get("value") == "Apollo Twin MkII"


class PanelLayout(NamedTuple):
    owner: str
    monitor: str
    headphones: str


def control_layout(tree):
    """Resolve the same owner and physical outputs for display, edits and receipts."""
    props = tree.get("properties", {})
    owners = [name for name in ("PanelControls", "PanelMonitorOffer") if name in props]
    if (len(owners) != 1 or not is_twin(props)
            or props.get("PanelReadOnly", {}).get("value") is not True):
        return None
    owner = owners[0]
    prop = props[owner]
    # Older observers omit the version. An explicit unknown version always fails.
    if prop.get("panel_control") is not True or prop.get("panel_backend", BACKEND) != BACKEND:
        return None
    outputs = {}
    for index, row in tree.get("children", {}).get("outputs", {}).get("children", {}).items():
        if not index.isdecimal():
            continue
        fields = row.get("properties", {})
        io = fields.get("IOType", {}).get("value")
        if fields.get("CRMonitorLevel", {}).get("panel_readback") is not True:
            if io == "Headphone":
                return None
            continue
        # MON reports mute and a level. HP reports just a level.
        role = "Monitor" if fields.get("Mute", {}).get("panel_readback") is True else "Headphone"
        if role in outputs or ("IOType" in fields and io != role):
            return None
        outputs[role] = f"/devices/0/outputs/{index}"
    if len(outputs) != 2:
        return None
    return PanelLayout(owner, outputs["Monitor"], outputs["Headphone"])


OUTPUTS = {"level": "CRMonitorLevel", "hp": "CRMonitorLevel", "mute": "Mute",
           "dim": "DimOn", "mono": "MixToMono"}
INPUTS = {"direct": "DirectMonitor", "gain": "preamps/0/Gain", "hpf": "preamps/0/LowCut",
          "phase": "preamps/0/Phase", "48v": "preamps/0/48V",
          "source": "IOType", "pad": "preamps/0/Pad", "link": "Stereo"}
MIX = {"monitor": "InputMonitoring", "mute": "MonitorMute"}
PAIR = ("/devices/0/inputs/0", "/devices/0/inputs/1")


def input_key(op, channel):
    if op == "link":
        return "link"
    return {"source": "micline", "pad": "micpad", "48v": "phantom", "mute": "imute"}.get(op, op) + str(channel)


MIX_KEYS = {input_key(op, n) for op in MIX for n in (1, 2)}
PHANTOM_KEYS = {input_key("48v", n) for n in (1, 2)}
KEYS = set(OUTPUTS) | MIX_KEYS | {input_key(op, n) for op in INPUTS if op != "48v" for n in (1, 2)}
LINE_KEYS = {input_key(op, n) for op in ("gain", "hpf", "phase") for n in (1, 2)}
PREAMP_KEYS = LINE_KEYS | {"micpad1", "micpad2", "micgain1", "micgain2"}
SOURCE_KEYS = {input_key("source", n) for n in (1, 2)}
DESKTOP_KEYS = set(OUTPUTS) | MIX_KEYS | PREAMP_KEYS | SOURCE_KEYS | PHANTOM_KEYS | {"direct1", "direct2", "link"}


def grants(value):
    """Keep the original supervisor API. Metadata is never an operation."""
    return _parse_grant(value)[:4]


def _parse_grant(value):
    invalid = "", [], 0, {}, False
    parts = value.split(" ") if isinstance(value, str) else []
    if len(parts) < 2 or not re.fullmatch("[0-9a-f]{32}", parts[0]):
        return invalid
    if parts[1] == "desktop3":
        pair = parts[2:3] == ["parked_pair"]
        names = parts[3:] if pair else parts[2:]
        keys = set(names)
        if not names or len(keys) != len(names) or not keys <= DESKTOP_KEYS:
            return invalid
        # A physical insert can reserve MIC/LINE alone. Guarded PAD
        # still needs the dedicated MIC edits, even with a MIC peer.
        for n in (1, 2):
            dedicated = f"micgain{n}" in keys
            if f"phantom{n}" in keys:
                if not pair or "link" in keys:
                    return invalid
                if not dedicated and keys.intersection({f"gain{n}", f"hpf{n}", f"phase{n}"}):
                    return invalid
            if dedicated:
                if f"gain{n}" in keys or (f"hpf{n}" in keys) != (f"phase{n}" in keys):
                    return invalid
            if f"micpad{n}" in keys:
                if pair and not dedicated:
                    return invalid
                required = {f"micgain{n}" if dedicated else f"gain{n}", f"hpf{n}", f"phase{n}"}
                if not required <= keys:
                    return invalid
                peer = 3 - n
                if dedicated and not pair and (f"micline{peer}" in keys or desktop_mic(peer, keys)):
                    return invalid
            if "link" in keys and desktop_mic(n, keys):
                return invalid
        return parts[0], names, 0, {}, True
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
                     or set(names) - LINE_KEYS - MIX_KEYS - {"level", "mute", "direct1", "direct2", "hp"}
                     or ("hp" in names and not 1 <= hp_max <= 12)):
        return invalid
    return parts[0], names, hp_max, line_max, False


def local_controls(value):
    _, names, hp_max, line_max, desktop3 = _parse_grant(value)
    labels = {"hp": f"hp (up to {(hp_max-192)/2:g} dB)" if hp_max else "hp (lower only)",
              "link": "input 1 link"}
    if desktop3:
        labels["hp"] = "hp"
    for n in (1, 2):
        labels[f"monitor{n}"] = f"input {n} monitor"
        labels[f"imute{n}"] = f"input {n} mute"
        labels[f"micline{n}"] = f"input {n} source"
        labels[f"phantom{n}"] = f"input {n} 48v"
        labels[f"micpad{n}"] = f"input {n} pad"
        labels[f"micgain{n}"] = f"input {n} gain"
        labels[f"gain{n}"] = f"input {n} gain" + (f" (up to {line_max[n]} dB)" if line_max else "")
        labels[f"hpf{n}"] = f"input {n} hpf"
        labels[f"phase{n}"] = f"input {n} phase"
    return "Local controls " + (", ".join(labels.get(k, k) for k in names) or "unavailable")


def readback(tree, path):
    node = tree
    parts = path.removeprefix("/devices/0/").split("/")
    for part in parts[:-1]:
        node = node["children"][part]
    prop = node["properties"][parts[-1]]
    if prop.get("panel_readback") is not True:
        raise ValueError("control has no hardware readback")
    return prop["value"]


def check_panel_route(tree, layout, op, channel, line_max, focus, names, *, pair=False):
    """Require the corresponding physical setup as well as a session grant."""
    mon = layout.monitor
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
    if not pair and (line_max or (op != "hp" and not bench_line)) and readback(
            tree, layout.headphones + "/CRMonitorLevel") != -96:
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

    phantom = op == "48v"
    gain_limit = 65 if phantom else 47
    links, settings = [], []
    for n, base in enumerate(PAIR, 1):
        pre = base + "/preamps/0/"
        if readback(tree, base + "/DirectMonitor") != "off":
            raise ValueError("direct monitoring must be off on both inputs")
        stored = readback(tree, pre + "48V")
        if type(stored) is not bool or (stored and not phantom):
            raise ValueError("check stored MIC 48V on both inputs")
        source = readback(tree, base + "/IOType")
        if n == channel and (op == "pad" or mic_gain or phantom):
            if source != "Mic":
                raise ValueError("expected a MIC input")
        elif pair and (op == "source" or phantom):
            if source not in ("Mic", "Line"):
                raise ValueError(f"input {n} must be rear MIC or LINE")
        elif not (n == channel and op == "source") and source != "Line":
            raise ValueError(f"input {n} must be LINE")
        links.append(readback(tree, base + "/Stereo"))
        gain = readback(tree, pre + "Gain")
        switches = {k: readback(tree, pre + k) for k in ("Pad", "LowCut", "Phase")}
        allow_zero = (op == "hp" and not line_max) or (bench_line and (op != "gain" or n != channel))
        if (type(gain) not in (int, float) or not (10 <= gain <= gain_limit or (allow_zero and gain == 0))
                or int(gain) != gain or any(type(v) is not bool for v in switches.values())):
            raise ValueError("check gain and input switch readings")
        if line_max and gain > line_max[n]:
            raise ValueError(f"input {n} exceeds its LINE gain limit")
        settings.append(dict(switches, Gain=gain))
        if phantom:
            settings[-1]["48V"] = stored
        if pair and n != channel:
            settings[-1]["Source"] = source
    if any(type(link) is not bool for link in links) or links[0] != links[1]:
        raise ValueError("input link readings disagree")
    if op == "link":
        if settings[0] != settings[1]:
            raise ValueError("link requires two matching LINE inputs")
    elif links[0]:
        raise ValueError("input pair must be unlinked")
    return settings


def parked_pair(tree):
    value = tree.get("properties", {}).get("PanelControls", {}).get("value", "")
    return bool(_parse_grant(value)[0] and value.split(" ")[1:3] == ["desktop3", "parked_pair"])


def desktop_source_state(tree, layout, channel, *, phantom=False):
    """Validate the relay conditions and retain the selector and input settings."""
    focus = readback(tree, "/devices/0/FrontPanelFocus")
    alt = readback(tree, "/devices/0/AltMonSelection")
    pair = parked_pair(tree)
    if pair:
        if focus not in ("monitor", "headphone", "input1", "input2") or type(alt) is not int or alt != 0:
            raise ValueError("check the front panel selection and turn off ALT")
    elif focus not in ("monitor", "input1", "input2") or type(alt) is not int or alt != 0:
        raise ValueError("select MON or either preamp with ALT off for a relay change")
    if phantom and not pair:
        raise ValueError("48V requires a parked_pair grant")
    settings = check_panel_route(tree, layout, "48v" if phantom else "source", channel, {}, focus, (), pair=pair)
    hp = readback(tree, layout.headphones + "/CRMonitorLevel")
    if type(hp) not in (int, float) or not -96 <= hp <= 0 or hp * 2 != int(hp * 2):
        raise ValueError("invalid HP level readback")
    return focus, readback(tree, PAIR[channel - 1] + "/IOType"), settings, hp


def desktop_snapshot(conn, args, tag, *, layout, source):
    # Only a relay needs the root talkback property in the same generation.
    path = "/" if source else "/devices/0"
    fields = ("TalkbackOn," if source else "") + "PanelReadOnly,DeviceOnline," + CONTROL_FIELDS
    conn.send(f"get {path}?recursive=1&func_id={tag}&propfilter=" + fields)
    for msg in conn.messages(None, args.timeout):
        if not isinstance(msg, dict) or msg.get("path") != path:
            continue
        params = msg.get("parameters")
        if not isinstance(params, dict) or type(params.get("func_id")) is not int or params["func_id"] != tag:
            continue
        if "error" in msg:
            break
        tree = msg["data"]
        if source:
            if readback(tree, "TalkbackOn") is not False:
                raise ValueError("relay change requires talkback off")
            tree = tree["children"]["devices"]["children"]["0"]
        props = tree["properties"]
        if control_layout(tree) == layout and props["DeviceOnline"]["value"] is True:
            return tree
        break
    raise ValueError("missing desktop readback")


def monitor_mix(tree, channel):
    """Return both mixer choices only with a matching measured send."""
    props = tree["children"]["inputs"]["children"][str(channel - 1)]["properties"]
    mix = {}
    for op, name in MIX.items():
        prop = props[name]
        if prop.get("panel_session") is not True or type(prop["value"]) is not bool:
            raise ValueError("input mixer unavailable")
        mix[op] = prop["value"]
    effective = "on" if mix["monitor"] and not mix["mute"] else "off"
    if readback(tree, PAIR[channel - 1] + "/DirectMonitor") != effective:
        raise ValueError("input monitoring has not settled")
    return mix


def desktop_mic(channel, names):
    return f"micgain{channel}" in names or f"micpad{channel}" in names


def check_desktop_preamp(tree, channel, names):
    base = PAIR[channel - 1]
    pre = base + "/preamps/0/"
    mic = desktop_mic(channel, names)
    source = "Mic" if mic else "Line"
    if (readback(tree, base + "/IOType") != source
            or any(readback(tree, p + "/Stereo") is not False for p in PAIR)
            or (channel == 1 and readback(tree, pre + "HiZ") is not False)):
        raise ValueError(f"input {channel} must be an unlinked {source.upper()} input")
    if mic and readback(tree, pre + "48V") is not False:
        raise ValueError(f"input {channel} must have 48V off")
    gain = readback(tree, pre + "Gain")
    if (type(gain) not in (int, float) or not ((not mic and gain == 0) or 10 <= gain <= 65)
            or int(gain) != gain):
        raise ValueError("invalid input gain readback")


def desktop_link_state(tree, *, unlinking=False):
    """Require a matched rear LINE pair until both bits confirm unlink."""
    pair = []
    for base in PAIR:
        pre = base + "/preamps/0/"
        gain = readback(tree, pre + "Gain")
        flags = tuple(readback(tree, pre + name) for name in ("Pad", "LowCut", "Phase"))
        linked = readback(tree, base + "/Stereo")
        if (readback(tree, base + "/IOType") != "Line"
                or readback(tree, pre + "48V") is not False
                or (base == PAIR[0] and readback(tree, pre + "HiZ") is not False)
                or type(gain) not in (int, float) or not 10 <= gain <= 65 or int(gain) != gain
                or type(linked) is not bool or any(type(v) is not bool for v in flags)):
            raise ValueError("link requires rear LINE inputs with 48V and Hi-Z off and valid readings")
        pair.append((linked, gain, *flags))
    linked = pair[0][0]
    if pair[1][0] != linked:
        raise ValueError("input link readings disagree")
    if not (unlinking and not linked):
        fields = ("gain", "stored MIC PAD", "low cut", "polarity")
        for field, a, b in zip(fields, pair[0][1:], pair[1][1:], strict=True):
            if a != b:
                raise ValueError(f"link requires matching {field} on both LINE inputs")
    return linked


def missing_preamp_control(tree, layout, op, channel, names):
    """Explain visible prerequisites only. An absent key never authorizes a request."""
    pair = parked_pair(tree)
    if readback(tree, PAIR[0] + "/preamps/0/HiZ") is True:
        return "Hi-Z is active. Use the rear inputs"
    for n, base in enumerate(PAIR, 1):
        if readback(tree, base + "/preamps/0/48V") is True:
            return f"input {n} has MIC 48V stored as ON. Check the Apollo front panel"
        if op != "link" and readback(tree, base + "/Stereo") is True:
            return "unlink the stereo pair first"
        source = readback(tree, base + "/IOType")
        if source == "Mic":
            # A profile with no MIC controls may never offer relays.
            if not desktop_mic(n, names):
                return None
            if op == "link" or (not pair and n != channel):
                return f"input {n} is on MIC. Select LINE there first"
        if n == channel and op == "pad" and source == "Line":
            return f"select MIC on input {n} first"
        gain = readback(tree, base + "/preamps/0/Gain")
        limit = 65 if op == "link" else 47
        if type(gain) in (float, int) and not 10 <= gain <= limit:
            return f"input {n} gain must be 10 to {limit} dB"
    if op == "link":
        desktop_link_state(tree)
        return None
    if (readback(tree, layout.monitor + "/Mute") is not True
            or readback(tree, layout.monitor + "/CRMonitorLevel") != -96):
        return "guarded changes require MON muted at minimum (-96 dB)"
    hp = readback(tree, layout.headphones + "/CRMonitorLevel")
    selected = not pair and readback(tree, "/devices/0/FrontPanelFocus") == "headphone"
    if not pair and type(hp) in (float, int) and -96 < hp <= 0:
        step = ". Then select MON on the Apollo" if selected else ""
        return f"guarded changes require HP at minimum. Lower HP from {hp:g} dB to -96 dB{step}"
    if selected:
        return "HP is selected. Select MON on the Apollo"
    for n, base in enumerate(PAIR, 1):
        if readback(tree, base + "/DirectMonitor") == "on":
            return f"turn off monitoring on input {n} first"
    for field, name in (("DimOn", "DIM"), ("MixToMono", "MONO")):
        if readback(tree, layout.monitor + "/" + field) is True:
            return f"turn off {name} first"
    desktop_source_state(tree, layout, channel)
    return None


def panel_target(tree, layout, args, hp_max=0, line_max=None, names=(), desktop3=False):
    """Match one actual readback path, never a default slot in the map."""
    op = "direct" if args.verb == "direct" else args.operation
    if args.verb == "input" and op in MIX:
        expected = monitor_mix(tree, args.input)
        if expected[op] == (args.value == "on"):
            raise ValueError("input already at requested value")
        expected[op] = args.value == "on"
        return input_key(op, args.input), int(expected[op]), "/devices/0", expected
    mon = layout.monitor
    level = readback(tree, mon + "/CRMonitorLevel")
    if type(level) not in (int, float) or not -96 <= level <= 0 or not (2 * float(level)).is_integer():
        raise ValueError("invalid MON level readback")
    if not desktop3 and level > -22 and op != "level" and not (op == "mute" and args.value == "on"):
        raise ValueError("above -22 dB, only lowering MON or muting is available")
    if op in INPUTS:
        key = input_key(op, args.input)
        if desktop3 and op == "gain" and f"micgain{args.input}" in names:
            key = f"micgain{args.input}"
        path = PAIR[args.input - 1] + "/" + INPUTS[op]
        if desktop3 and op != "direct" and key not in names:
            if op in ("source", "pad", "link"):
                old = readback(tree, path)
                if ((op == "source" and old == args.value.capitalize())
                        or (op == "pad" and old is (args.value == "on"))):
                    raise ValueError("panel already at requested value")
                reason = missing_preamp_control(tree, layout, op, args.input, names)
                if reason:
                    raise ValueError(f"input {args.input} {op} unavailable. {reason}")
            raise ValueError(f"input {args.input} {op} unavailable here. Check the Twin's front panel")
    else:
        key = op
        path = (layout.headphones if op == "hp" else mon) + "/" + OUTPUTS[op]

    old = readback(tree, path)
    focus = readback(tree, "/devices/0/FrontPanelFocus")
    if focus not in ("monitor", "headphone", "input1", "input2"):
        raise ValueError("unknown physical focus")
    if desktop3 and key == "link":
        desktop_link_state(tree)
    if desktop3 and key in PREAMP_KEYS:
        check_desktop_preamp(tree, args.input, names)
    if desktop3 and key in SOURCE_KEYS:
        desktop_source_state(tree, layout, args.input)
    if not desktop3 and op == "direct":
        if (level != -96 or readback(tree, mon + "/Mute") is not True
                or readback(tree, mon + "/DimOn") is not False or readback(tree, mon + "/MixToMono") is not False):
            raise ValueError("direct monitoring requires MON muted at minimum with DIM and MONO off")
        # Only the bench offers a level edit with MON muted at minimum.
        if (args.value == "on" and not ("level" in names and focus == "monitor" and not line_max)
                and readback(tree, layout.headphones + "/CRMonitorLevel") != -96):
            raise ValueError("set HP to minimum before enabling direct monitoring")
    if not desktop3 and (line_max or op == "hp" or (op in INPUTS and op != "direct")):
        check_panel_route(tree, layout, op, getattr(args, "input", None), line_max, focus, names)
    if op in ("level", "hp", "gain"):
        if type(old) not in (int, float) or not math.isfinite(old):
            raise ValueError("missing level readback")
        expected = args.value
        if op == "gain":
            if not desktop3 and (expected > 47 or abs(old - expected) != 1):
                raise ValueError("change input gain by exactly 1 dB")
            if line_max and expected > line_max[args.input]:
                raise ValueError(f"input {args.input} gain limited to {line_max[args.input]} dB")
            target = int(expected)
        else:
            if not desktop3 and (expected > -22 or expected > old + 6):
                raise ValueError("maximum -22 dB, increase up to 6 dB")
            target = int(192 + 2 * expected)
            if op == "hp":
                if not -96 <= old <= 0 or not (2 * float(old)).is_integer():
                    raise ValueError("invalid HP level readback")
                if not desktop3 and expected > old and target > hp_max:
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


def json_control(args):
    return args.verb in ("input", "monitor") and getattr(args, "json", False)


def control_diagnostic(message):
    # A closed diagnostics pipe must not be mistaken for a transport
    # error and replace or duplicate a hardware receipt on stdout.
    if sys.stderr is not None:
        try:
            print(message, file=sys.stderr)
        except OSError:
            pass


def control_result(args, result, message, *, status=1):
    confirmed = result == "confirmed"
    as_json = json_control(args)
    if as_json:
        response = dict(result=result, control=args.verb, operation=args.operation, requested=args.value)
        if args.verb == "input":
            response["input"] = args.input
        print(json.dumps(response, separators=(",", ":"), allow_nan=False), flush=True)
    if args.verb == "input" and args.operation == "48v":
        if result == "unknown":
            message = (f"Input {args.input} 48V may be on. Check the physical Apollo front panel. "
                       "Do not retry.")
        elif result in ("declined", "unavailable") and args.value == "off":
            message += " 48V may still be on. Check the physical Apollo front panel."
    if not confirmed:
        control_diagnostic(message)
    elif not as_json:
        print(message)
    return 0 if confirmed else status


def runtime_request(conn, tree, layout, args, accept_offer, direct_label):
    try:
        prop = tree["properties"]["PanelControls"]
        nonce, names, hp_max, line_max, desktop3 = _parse_grant(prop["value"])
        if not nonce:
            raise ValueError("local panel controls unavailable")
        if getattr(args, "discover_socket", False) and "panel_socket" in prop:
            name = prop["panel_socket"]
            if not isinstance(name, str) or not re.fullmatch(r"m-[a-f0-9]{12}\.sock", name):
                raise ValueError("invalid desktop control socket")
            args.socket = os.path.join(os.path.dirname(args.socket), name)
        key, target, path, expected = panel_target(tree, layout, args, hp_max, line_max, names, desktop3)
        if key not in names:
            raise ValueError(f"{key} unavailable in this panel state")
        preamp = desktop3 and key in PREAMP_KEYS
        link = desktop3 and key == "link"
        source = desktop3 and key in SOURCE_KEYS
        guarded_pad = (preamp and args.operation == "pad" and f"micgain{args.input}" in names)
        phantom = key in PHANTOM_KEYS
        if phantom and prop.get("panel_backend") != BACKEND:
            raise ValueError(f"48V requires an explicit {BACKEND} panel backend")
        relay = source or guarded_pad or phantom
        args.allow_changed = (preamp and not relay) or (desktop3 and key in OUTPUTS)
        if relay:
            before = desktop_snapshot(conn, args, 2, layout=layout, source=True)
            if before != tree:
                raise ValueError("panel or relay grant changed")
            focus, original, settings, hp = desktop_source_state(before, layout, args.input, phantom=phantom)
            if phantom:
                settings[args.input - 1]["48V"] = expected
            elif guarded_pad:
                if original != "Mic":
                    raise ValueError("expected a MIC input")
                settings[args.input - 1]["Pad"] = expected
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        return control_result(args, "declined", f"No change sent ({error})")
    if accept_offer(args, f"{nonce} {key} {target}", None):
        return 1
    args.panel_dispatched = True
    # The receipt is bound to the exact local operation. Also require a
    # tagged native readback from the same observer connection.
    if relay or preamp or link:
        try:
            after = desktop_snapshot(conn, args, 3 if relay else 2, layout=layout, source=relay)
            updated = after["properties"]["PanelControls"]
            fresh, keys, _, _, mode3 = _parse_grant(updated["value"])
            # A turn after unlink can withdraw the next link grant.
            unlinking = link and not expected
            if (not mode3 or fresh == nonce or (key not in keys and not unlinking)
                    or updated.get("panel_socket") != prop.get("panel_socket")):
                raise ValueError("missing fresh grant")
            if phantom and updated.get("panel_backend") != BACKEND:
                raise ValueError("missing explicit Twin 48V backend")
            if relay:
                expected_source = expected if source else "Mic"
                now_focus, now_source, now_settings, now_hp = desktop_source_state(
                    after, layout, args.input, phantom=phantom)
                pair = parked_pair(before)
                confirmed = (parked_pair(after) == pair and now_source == expected_source
                             and now_settings == settings and (pair or (now_focus, now_hp) == (focus, hp))
                             and (not guarded_pad or f"micgain{args.input}" in keys))
            elif link:
                confirmed = desktop_link_state(after, unlinking=unlinking) is expected
            else:
                if desktop_mic(args.input, names) != desktop_mic(args.input, keys):
                    raise ValueError("input source changed")
                check_desktop_preamp(after, args.input, keys)
                value = readback(after, path.removesuffix("/value"))
                confirmed = value == expected and isinstance(value, bool) == isinstance(expected, bool)
            if confirmed:
                return control_result(args, "confirmed", f"Panel confirmed {key} {args.value}")
        except (KeyError, ValueError, TypeError, AttributeError):
            pass
        except KeyboardInterrupt:
            if not phantom:
                raise
        return control_result(args, "unknown", "Panel readback changed or missing. Check the hardware. Do not retry.")
    if key in MIX_KEYS:
        conn.send(f"get {path}?recursive=1&func_id=2&propfilter=InputMonitoring,MonitorMute,DirectMonitor")
    elif key == "link":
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
        if key in MIX_KEYS:
            try:
                if "error" in msg or monitor_mix(value, args.input) != expected:
                    break
            except (KeyError, ValueError, TypeError, AttributeError):
                break
            return control_result(args, "confirmed", f"Input {args.input} {args.operation} {args.value.upper()}")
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
                message = direct_label(value, args.input)
            else:
                message = f"Panel confirmed {key} {args.value}"
            return control_result(args, "confirmed", message)
        break
    return control_result(args, "unknown", "Panel readback changed or missing. Check the hardware. Do not retry.")


def supervised_request(args, offer, accept_offer, direct_label):
    if args.verb == "input" or (args.verb == "monitor" and args.operation not in ("level", "mute")):
        return control_result(args, "declined", "No local panel control available")
    if args.verb == "direct":
        requested = f"direct {args.input} {args.value}"
        if not isinstance(offer, str) or not re.fullmatch(r"[a-f0-9]{32} " + requested, offer):
            return control_result(args, "declined", "No matching direct monitor change offered")
        return accept_offer(args, offer, direct_label(args.value, args.input))
    if not isinstance(offer, str) or not re.fullmatch(r"[a-f0-9]{32} [0-9]{1,3} [01] [0-9]{1,3} [01]", offer):
        return control_result(args, "declined", "No supervised monitor change available")
    old, muted, new, target = map(int, offer.split()[1:])
    if (max(old, new) > 192 or
            (args.operation == "level" and (old == new or muted != target or args.value != (new-192)/2)) or
            (args.operation == "mute" and (old != new or muted == target or args.value != ("on" if target else "off")))):
        return control_result(args, "declined", "Requested change does not match the offered MON transition")
    return accept_offer(args, offer, f"Verified MON {(new-192)/2:.1f} dB, mute {'on' if target else 'off'}")


def add_controls(sub):
    mon = sub.add_parser("monitor", help="local MON level, mute, DIM and MONO, or independent HP level",
                         description="Desktop MON and HP each accept −96 to 0 dB in half dB increments. "
                                     "Legacy and bench sessions have additional limits. "
                                     "MON mute does not silence HP.")
    phantom_help = ("Use input N 48v on or off only with a dedicated parked_pair grant on rear MIC. "
                    "Check microphone compatibility first. Park MON muted at minimum, turn off both sends, "
                    "DIM, MONO, ALT, talkback, link and Hi-Z, and remove physical input inserts. "
                    "Both gains must be 10 to 65 dB. The peer may keep 48V on. "
                    "Readback shows the stored MIC setting. Voltage is not measured.")
    inp = sub.add_parser("input", help="local input monitoring, source and preamp controls",
                         description="Monitor sends this input to the monitor mix. MON mute leaves HP live. "
                                     "Mute silences the input send "
                                     "without changing monitoring or recording. "
                                     "On an unlinked LINE input, set gain (10 to 65 dB in whole dB), "
                                     "switch low cut (hpf) or invert polarity (phase). "
                                     "Legacy and bench sessions have additional limits. "
                                     "Desktop MIC/LINE switching and guarded MIC PAD require a source "
                                     "grant, MON muted at minimum, sends, DIM, "
                                     "MONO, ALT, talkback, Hi-Z, link and both stored 48V settings off, "
                                     "and both gains at 10 to 47 dB. Older profiles require HP at minimum, a LINE peer "
                                     "and MON or a supported PREAMP selection. The parked_pair profile "
                                     "accepts any HP level, HP selection and a MIC peer. Leave the controls still until confirmed. "
                                     "Desktop MIC gain (10 to 65 dB) requires an unlinked MIC input with "
                                     "48V and Hi-Z off. Low cut and polarity may be granted with MIC gain "
                                     "independently of pad. Desktop link requires matched rear LINE inputs "
                                     "at 10 to 65 dB with 48V and Hi-Z off. Bench link requires MON selected. "
                                     f"Either input number controls the same link. {phantom_help}")

    inp.add_argument("input", type=int, choices=(1, 2))
    for control, options, value_help in (
            (mon, OUTPUTS, "absolute dB for level or hp, otherwise on or off"),
            (inp, INPUTS | MIX, "mic or line for source, whole dB for gain, otherwise on or off")):
        control.add_argument("--socket", help="private session socket (default current desktop session or monitor.sock)")
        control.add_argument("--json", action="store_true", help="print one JSON control result")
        control.add_argument("operation", choices=tuple(options))
        control.add_argument("value", help=value_help)


def validate_control(p, args):
    if args.verb == "direct" and args.socket is not None:
        if (args.host != "127.0.0.1" or not os.path.isabs(args.socket)
                or args.value == "status" or args.input not in (1, 2)):
            p.error("supervised direct needs --input 1 or 2, on or off, 127.0.0.1 and an absolute socket path")
    if args.verb in ("monitor", "input"):
        args.discover_socket = args.socket is None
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
                if not 10 <= args.value <= 65 or not args.value.is_integer():
                    p.error("gain expects 10 to 65 dB in whole dB increments")
            elif not -96 <= args.value <= 0 or not (args.value * 2).is_integer():
                p.error("level expects -96 to 0 dB in half dB increments")
        elif args.operation == "source":
            if args.value not in ("mic", "line"):
                p.error("source expects mic or line")
        elif args.value not in ("on", "off"):
            p.error(f"{args.operation} expects on or off")
