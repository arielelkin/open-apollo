# SPDX-License-Identifier: GPL-2.0-only
"""Apollo Twin MkII DUO observer and local mode 3 controls."""
import os
import re
import socket
import struct
import sys
import time

FIELDS = ("PanelReadOnly,DeviceOnline,DeviceTypeID,PanelControls,FrontPanelFocus,"
          "CRMonitorLevel,Mute,IOType,DirectMonitor,MeterLevel,Gain,HiZ")
KEYS = ("level", "mute", "direct1", "direct2", "hp")


def add_controls(sub):
    sub.add_parser("panel", help="show current Twin panel readings and digital meters")
    mon = sub.add_parser("monitor", help="adjust MON level, mute or HP level")
    inp = sub.add_parser("input", help="send one input to the monitor mix without changing recording")
    inp.add_argument("input", type=int, choices=(1, 2))
    for control, options in ((mon, ("level", "hp", "mute")), (inp, ("direct",))):
        control.add_argument("--socket", required=True, help="private --panel-controls socket")
        control.add_argument("operation", choices=options)
        control.add_argument("value", help="absolute dB for level or hp, otherwise on or off")


def validate_control(parser, args):
    if args.host != "127.0.0.1" or not os.path.isabs(args.socket):
        parser.error("panel controls require 127.0.0.1 and an absolute socket path")
    if args.operation in ("level", "hp"):
        try:
            args.value = float(args.value)
        except ValueError:
            parser.error("expected a level in dB")
        if not -96 <= args.value <= 0 or not (args.value * 2).is_integer():
            parser.error("expected -96 to 0 dB in half dB increments")
    elif args.value not in ("on", "off"):
        parser.error("expected on or off")


def snapshot(conn, timeout, tag):
    conn.send(f"get /devices/0?recursive=1&func_id={tag}&propfilter={FIELDS}")
    for msg in conn.messages(None, timeout):
        if not isinstance(msg, dict) or msg.get("path") != "/devices/0":
            continue
        params = msg.get("parameters")
        reply = params.get("func_id") if isinstance(params, dict) else None
        if type(reply) is not int or reply != tag:
            continue
        if "error" in msg:
            break
        tree = msg["data"]
        props = tree["properties"]
        if (props["DeviceOnline"]["value"] is True and props["PanelReadOnly"]["value"] is True
                and props["DeviceTypeID"]["value"] == "Apollo Twin MkII"):
            return tree
        break
    raise ValueError("no matching online Twin panel")


def readback(node, path):
    parts = path.split("/")
    for part in parts[:-1]:
        node = node["children"][part]
    prop = node["properties"][parts[-1]]
    if prop.get("panel_readback") is not True:
        raise ValueError("missing hardware readback")
    return prop["value"]


def panel_values(tree):
    outputs = {}
    for index, row in tree["children"]["outputs"]["children"].items():
        fields = row.get("properties", {})
        if fields.get("CRMonitorLevel", {}).get("panel_readback") is not True:
            continue
        role = "Monitor" if fields.get("Mute", {}).get("panel_readback") is True else "Headphone"
        if role in outputs or ("IOType" in fields and fields["IOType"]["value"] != role):
            raise ValueError("unexpected Twin output layout")
        outputs[role] = row
    mon = outputs["Monitor"]
    values = {"level": readback(mon, "CRMonitorLevel"), "mute": readback(mon, "Mute"),
              "hp": readback(outputs["Headphone"], "CRMonitorLevel")}
    for level in (values["level"], values["hp"]):
        if type(level) not in (int, float) or not -96 <= level <= 0 or not (2 * float(level)).is_integer():
            raise ValueError("invalid level readback")
    if type(values["mute"]) is not bool:
        raise ValueError("invalid mute readback")
    for n in (1, 2):
        values[f"direct{n}"] = readback(tree, f"inputs/{n-1}/DirectMonitor")
    return values, mon


def display(tree, values, mon):
    def meter(node, lane):
        value = readback(node, f"meters/{lane}/MeterLevel")
        return "unavailable" if value is None else f"{value:.1f} dBFS"

    print("Focus", readback(tree, "FrontPanelFocus"))
    print(f"MON {values['level']:g} dB  mute {'on' if values['mute'] else 'off'}"
          f"  L {meter(mon, 0)}  R {meter(mon, 1)}")
    print(f"HP {values['hp']:g} dB  meter unavailable")
    for n in (1, 2):
        row = tree["children"]["inputs"]["children"][str(n - 1)]
        source = readback(row, "IOType")
        if n == 1:
            hiz = readback(row, "preamps/0/HiZ")
            if type(hiz) is not bool:
                raise ValueError("invalid Hi-Z readback")
            if hiz:
                source = "Hi-Z"
        print(f"Input {n} {source}  gain {readback(row, 'preamps/0/Gain'):g} dB"
              f"  direct {values[f'direct{n}']}  {meter(row, 0)}")


def grant(tree, key=None):
    prop = tree["properties"]["PanelControls"]
    nonce, policy, *names = prop["value"].split(" ")
    if (prop.get("panel_control") is not True or prop.get("panel_backend") != "twin-mkii-v1"
            or policy != "desktop3" or not re.fullmatch("[0-9a-f]{32}", nonce)
            or names != [k for k in KEYS if k in names] or not {"level", "mute", "hp"} <= set(names)
            or (key is not None and key not in names)):
        raise ValueError("no current panel grant")
    return nonce


def accept_offer(args, offer):
    with socket.socket(socket.AF_UNIX) as channel:
        channel.settimeout(args.timeout)
        channel.connect(args.socket)
        _, uid, _ = struct.unpack("3i", channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        if uid != os.getuid() or uid == 0:
            raise ValueError("wrong local panel owner")
        line = (offer + "\n").encode()
        deadline = time.monotonic() + 5
        channel.sendall(line)
        channel.shutdown(socket.SHUT_WR)
        reply = b""
        while len(reply) <= 96 and time.monotonic() < deadline:
            channel.settimeout(max(.001, deadline - time.monotonic()))
            data = channel.recv(97 - len(reply))
            if not data:
                for status in ("applied", "declined", "changed"):
                    if reply == status.encode() + b" " + line:
                        return status
                break
            reply += data
    raise ValueError("missing or ambiguous receipt")


def command(conn, args):
    pending = False
    try:
        tree = snapshot(conn, args.timeout, 1)
        values, mon = panel_values(tree)
        if args.verb == "panel":
            display(tree, values, mon)
            return 0
        key = args.operation
        if key == "direct":
            key += str(args.input)
        nonce = grant(tree, key)
        if any(values[k] not in ("on", "off") for k in ("direct1", "direct2")):
            raise ValueError("unknown direct monitoring state")
        if key in ("level", "hp"):
            expected = args.value
            target = int(192 + 2 * expected)
        else:
            target = int(args.value == "on")
            expected = bool(target) if key == "mute" else args.value
        if values[key] == expected:
            raise ValueError("already at requested value")
        pending = True
        status = accept_offer(args, f"{nonce} {key} {target}")
        if status != "applied":
            pending = status != "declined"
            raise ValueError("request declined" if not pending else "panel changed again")
        after = snapshot(conn, args.timeout, 2)
        actual, _ = panel_values(after)
        if grant(after) == nonce or actual[key] != expected:
            raise ValueError("missing fresh confirmation")
        if key.startswith("direct"):
            other = "direct2" if key == "direct1" else "direct1"
            if values[other] != actual[other]:
                raise ValueError("other send changed")
        print(f"Panel confirmed {key} {args.value}")
        return 0
    except (OSError, ValueError, KeyError, TypeError, AttributeError, KeyboardInterrupt) as error:
        print(f"Panel unavailable ({error})", file=sys.stderr)
        if pending:
            print("Check the hardware. Direct sends may still be on. Do not retry.", file=sys.stderr)
        return 1
