# SPDX-License-Identifier: GPL-2.0-only
"""Local physical strip controls. Console alone owns the broker and polls receipts."""

from contextlib import contextmanager, suppress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import struct
import sys
import time

NAME = "fx.sock"
PARAMS = ("input", "output", "attack", "release", "ratio")
EQ = ("lf", "lmf", "hmf", "hf", "eq")


def parameters(key):
    return PARAMS if key.startswith("1176-") else EQ


def same_user(peer):
    _, uid, _ = struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    return uid == os.geteuid() != 0


def send(peer, state, result):
    packet = json.dumps(dict(state, result=result), separators=(",", ":")).encode()
    if peer.send(packet) != len(packet):
        raise OSError("short FX reply")


@contextmanager
def serve(directory, fx):
    """Called under desktop.lock. Failure of this optional listener is local."""
    if fx is None:
        yield None
        return
    path = directory / NAME
    listener = None
    bound = False
    endpoint = None
    try:
        try:
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            listener.setblocking(False)
            if path.exists() and stat.S_ISSOCK(path.lstat().st_mode):
                path.unlink()  # left by an interrupted session
            listener.bind(str(path))
            bound = True
            listener.listen(2)
            endpoint = Endpoint(listener, fx)
        except OSError as error:
            print(f"Console FX commands unavailable ({error})", file=sys.stderr)
        yield endpoint
    finally:
        if endpoint:
            endpoint.close()
        if listener is not None:
            listener.close()
        if bound:
            with suppress(OSError):
                path.unlink()


class Endpoint:
    """One snapshot and at most one guarded command per connection."""

    def __init__(self, listener, fx):
        self.listener = listener
        self.fx = fx
        self.reader = self.writer = None
        self.previous = None

    def close(self):
        for peer in (self.reader, self.writer):
            if peer:
                peer.close()

    def snapshot(self, online):
        fx = self.fx
        slots = [fx.slot(i, online) for i in range(2)]
        for slot in slots:
            if "editor" in slot:
                editor = slot["editor"]
                del editor["needle"], editor["sample"]
                editor["positions"] = dict(zip(parameters(slot["active"]), editor["positions"]))
        # A fresh session, even with identical slots, starts with a new token.
        # Meter traffic alone must not invalidate an edit.
        identity = (online, slots, tuple(fx.source), fx.receipt)
        if identity != self.previous:
            self.previous = identity
            self.revision = secrets.token_hex(12)
        return dict(revision=self.revision, inputs=slots)

    def poll(self, active):
        fx = self.fx
        online = active and fx.peer.fileno() >= 0
        state = self.snapshot(online)
        if self.writer and (not online or fx.receipt[0] == self.ticket):
            peer, self.writer = self.writer, None
            with peer, suppress(OSError):
                send(peer, state, fx.receipt[1] if online else "unknown")
        try:
            if not self.reader:
                self.reader, _ = self.listener.accept()
                self.reader.setblocking(False)
                if not same_user(self.reader):
                    raise OSError("wrong Console user")
                self.deadline = time.monotonic() + 1
                self.offer = state["revision"]
                send(self.reader, state, "status" if online else "unknown")
                return
            if time.monotonic() >= self.deadline:
                raise OSError("expired FX request")
            # A visible compressor polls at 5 Hz. Let a passive read finish
            # before taking the command, then check the original offer again.
            if fx.pending and fx.pending[0] == 7 and not fx.queued:
                return
            try:
                packet, _, flags, _ = self.reader.recvmsg(128)
            except BlockingIOError:
                return
            if flags or not packet:
                raise OSError("invalid FX request")
            # One request per connection. EOF means the client has already
            # left. Extra data means it sent more than one command.
            try:
                self.reader.recv(1, socket.MSG_PEEK)
            except BlockingIOError:
                pass
            else:
                raise OSError("closed or pipelined FX request")
            result = self.dispatch(packet.decode("ascii"), state) if online else "unknown"
            if result is None:
                self.writer, self.reader = self.reader, None
                self.ticket = fx.sequence
                return
            send(self.reader, self.snapshot(online and fx.peer.fileno() >= 0), result)
        except (OSError, UnicodeError):
            pass
        if self.reader:
            self.reader.close()
            self.reader = None

    def dispatch(self, command, state):
        match = re.fullmatch(r"([0-9a-f]{24}) (load|clear|set|mode|bypass|resume|replace) ([12]) "
                             r"(empty|[a-z0-9]+-(?:mon|rec))(?: ([a-z0-9-]+)(?: ([0-9]{1,5}))?)?", command)
        if not match:
            return "invalid"
        revision, op, channel, key, param, value = match.groups()
        if ((op == "set") != (value is not None)
                or (op in ("set", "mode", "replace")) != (param is not None)
                or (key == "empty" and op != "mode")):
            return "invalid"
        fx = self.fx
        if revision != self.offer or revision != state["revision"]:
            return "stale"
        if self.writer or fx.pending or fx.queued or fx.rebind:
            return "busy"
        index = int(channel) - 1
        slot = state["inputs"][index]
        expected = None if op == "load" or key == "empty" else key
        if slot["active"] != expected or slot["reason"]:
            return "declined"
        if op == "set":
            editor = slot.get("editor")
            if not editor or param not in editor["positions"] or editor["reason"]:
                return "declined"
            if editor["positions"][param] == int(value):
                return "unchanged"
            knob = parameters(key).index(param)
            action = f"input-control {index} {editor['generation']} set {knob} {value}"
        else:
            if op == "mode" and param not in ("mon", "rec"):
                return "invalid"
            if (op == "load" and key not in fx.keys) or (op == "replace" and param not in fx.keys):
                return "invalid"
            target = {"mode": f"mode-{param}", "replace": param, "clear": "off", "load": key}.get(op, op)
            action = f"input-fx {index} {target}"
        local = fx.request(action)
        if local:
            return local
        if not fx.pending:
            return "declined" if fx.peer.fileno() >= 0 else "unknown"


def arguments(sub):
    fx = sub.add_parser("fx", help="physical input effects in the current local Console",
                        description="Console input effects. MON records dry. REC prints the effect. "
                                    "Use the full ID from status, e.g. 1176-mon or neve88-rec.")
    fx.add_argument("--json", action="store_true", help="return result, revision and both inputs")
    fx.add_argument("--expect", metavar="REVISION", help="require the revision from a previous status")
    verbs = fx.add_subparsers(dest="operation", required=True)
    verbs.add_parser("status", aliases=["list"], help="list installed effects and confirmed controls")
    for verb, help_text in (("load", "load an effect in an empty slot"),
                            ("clear", "remove the named effect"),
                            ("bypass", "release the effect and retain its settings"),
                            ("resume", "reload the bypassed effect and restore its settings"),
                            ("mode", "switch MON or REC for a named effect or empty slot"),
                            ("replace", "load a different title in the same mode"),
                            ("set", "set a position on the named effect")):
        parser = verbs.add_parser(verb, help=help_text)
        parser.add_argument("channel", choices=("1", "2"))
        parser.add_argument("effect", help="effect ID ending in -mon or -rec")
        if verb == "mode":
            parser.add_argument("target", choices=("mon", "rec"), help="use 'empty' for an unoccupied input")
        if verb == "replace":
            parser.add_argument("target", help="new effect ID with the same mode")
        if verb == "set":
            parser.add_argument("parameter", choices=PARAMS + EQ)
            parser.add_argument("position", type=int, help="0..32768 in steps of 64 (1176) or 256 (EQ). "
                                "1176 release uses 21823 for 21824. Ratio 0..4 = 4, 8, 12, 20, ALL. EQ 0 out, 1 in.")


def report(args, state):
    result = state["result"]
    if args.json:
        print(json.dumps(state, separators=(",", ":")))
    else:
        print("FX", result, state.get("revision", ""))
        for channel, slot in enumerate(state.get("inputs", []), 1):
            name = slot["active"] or "empty"
            if slot.get("unknown") or result == "unknown":
                name = "unknown"
            elif slot.get("state") == "pending":
                name = "pending"
            elif slot["bypassed"]:
                name += " (bypassed)"
            elif name == "empty":
                name += " " + slot["mode"].upper()
            print(f"Input {channel}  {name}", slot["reason"] or slot.get("placement_reason", ""))
            if name not in ("unknown", "pending") and "editor" in slot:
                editor = slot["editor"]
                print(" ", *(f"{k}={v}" for k, v in editor["positions"].items()), editor["reason"] or "")
        if result == "status":
            print("Installed", " ".join(c["id"] for c in state["inputs"][0]["choices"]))
    if result == "unknown":
        print("FX result unknown. Check Console. Do not retry.", file=sys.stderr)
    if result == "partial":
        print("FX change incomplete. Check the current effect and settings before recording.", file=sys.stderr)
    return 0 if result in ("status", "confirmed", "updated", "unchanged") else 1


def run(parser, args):
    if args.host != "127.0.0.1" or args.port is not None:
        parser.error("fx only uses the current local Console, without a daemon port")
    write = args.operation not in ("status", "list")
    if args.expect is not None and (not write or not re.fullmatch(r"[a-f0-9]{24}", args.expect)):
        parser.error("--expect requires a revision from status and a write command")
    effect_id = r"[a-z0-9]{1,24}-(?:mon|rec)"
    if write and not (args.operation == "mode" and args.effect == "empty") and not re.fullmatch(effect_id, args.effect):
        parser.error("use the full effect ID ending in -mon or -rec")
    if args.operation == "replace" and not re.fullmatch(effect_id, args.target):
        parser.error("use the replacement effect ID ending in -mon or -rec")
    if args.operation == "set" and not 0 <= args.position <= 32768:
        parser.error("expected a position in 0..32768")
    directory = Path(os.getenv("XDG_RUNTIME_DIR", "")) / "open-apollo"
    attempted = False
    try:
        if not directory.is_absolute() or not os.geteuid():
            raise OSError("use a regular desktop account")
        st = directory.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o700:
            raise OSError("expected a private Console runtime directory")
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as peer:
            peer.settimeout(args.timeout)
            peer.connect(str(directory / NAME))
            if not same_user(peer):
                raise OSError("wrong Console user")
            state = json.loads(peer.recv(8192))
            if state["result"] not in ("status", "unknown"):
                raise ValueError("missing Console FX snapshot")
            if state["result"] == "status" and write:
                command = f"{args.expect or state['revision']} {args.operation} {args.channel} {args.effect}"
                if args.operation == "set":
                    command += f" {args.parameter} {args.position}"
                elif args.operation in ("mode", "replace"):
                    command += f" {args.target}"
                attempted = True
                packet = command.encode("ascii")
                if peer.send(packet) != len(packet):
                    raise OSError("short FX command")
                peer.settimeout(15)
                state = json.loads(peer.recv(8192))
                if state["result"] == "status":
                    raise ValueError("missing receipt")
            return report(args, state)
    except (OSError, ValueError, TypeError, KeyError, IndexError, KeyboardInterrupt) as error:
        if not attempted:
            print(f"Console FX unavailable ({error})", file=sys.stderr)
        return report(args, dict(result="unknown" if attempted else "unavailable"))
