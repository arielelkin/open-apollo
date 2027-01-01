# SPDX-License-Identifier: GPL-2.0-only
"""Local physical strip controls. Console alone owns the broker and polls receipts."""

from contextlib import contextmanager, suppress
import json
import math
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import struct
import sys
import time

from oa_twin_mkii import control_diagnostic

NAME = "fx.sock"
SESSION = "session.sock"
# Extended Neve control banks and the four positions can exceed 8 KiB.
MAX_STATUS = 128 * 1024


def capabilities(fx):
    """Describe installed titles even before a slot has been loaded."""
    titles = {}
    for key in fx.keys:
        title, mode = key.split("-")
        info = titles.setdefault(title, dict(name=fx.names[title], modes=[], parameters={}, meters=[]))
        info["modes"].append(mode)
        if not fx.editable or info["parameters"]:
            continue
        info["parameters"] = fx.specs[title].parameters()
        if title == "1176":
            info["meters"].append("gain_reduction")
        elif title in fx.neve_meters:
            info["meters"].append("neve_frames")
    return titles


def neve_displays(packet, legacy):
    """Unpack the same one-based frame word used by the panel renderer."""
    bits = packet - 1
    frames = {"compressor": bits & 31, "gate": (bits >> 5) & 31}
    if not legacy:
        frames.update(output=(bits >> 10) & 31, lamp=bits >> 15)
    if bits < 0 or bits >= (1024 if legacy else 65536) or max(frames.values()) > 27:
        return None
    return frames


def same_user(peer):
    _, uid, _ = struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    return uid == os.geteuid() != 0


@contextmanager
def local_client(name, timeout):
    directory = Path(os.getenv("XDG_RUNTIME_DIR", "")) / "open-apollo"
    if not directory.is_absolute() or not os.geteuid():
        raise OSError("use a regular desktop account")
    st = directory.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode) != 0o700:
        raise OSError("expected a private Console runtime directory")
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as peer:
        peer.settimeout(timeout)
        peer.connect(str(directory / name))
        if not same_user(peer):
            raise OSError("wrong Console user")
        yield peer


def local_events(peer, duration):
    """Wait for one snapshot, then report updates until the optional deadline."""
    deadline = None
    while True:
        try:
            packet = peer.recv(MAX_STATUS)
        except ConnectionResetError:
            # Linux reports ECONNRESET first when the owner closed with an
            # unread ack. Only consume data it had already sent before close.
            packet = peer.recv(MAX_STATUS, socket.MSG_DONTWAIT)
        except socket.timeout:
            if deadline is None:
                raise
            packet = None
        if packet is not None:
            if not packet:
                raise EOFError("desktop session disconnected")
            if deadline is None and duration is not None:
                deadline = time.monotonic() + duration
            yield json.loads(packet)
        remaining = None if deadline is None else deadline - time.monotonic()
        if remaining is not None and remaining <= 0:
            return
        peer.settimeout(None if remaining is None else min(remaining, 86400))


def send(peer, state, result):
    packet = json.dumps(dict(state, result=result), separators=(",", ":")).encode()
    if peer.send(packet) != len(packet):
        raise OSError("short FX reply")


@contextmanager
def local_listener(path, kind, label):
    """Called under desktop.lock. Failure of this optional listener is local."""
    listener = None
    bound = False
    try:
        try:
            listener = socket.socket(socket.AF_UNIX, kind)
            listener.setblocking(False)
            if path.exists() and stat.S_ISSOCK(path.lstat().st_mode):
                path.unlink()  # left by an interrupted session
            listener.bind(str(path))
            bound = True
            listener.listen(2)
        except OSError as error:
            control_diagnostic(f"{label} unavailable ({error})")
            yield None
        else:
            yield listener
    finally:
        if listener is not None:
            listener.close()
        if bound:
            with suppress(OSError):
                path.unlink()


@contextmanager
def serve(directory, fx):
    if fx is None:
        yield None
        return
    with local_listener(directory / NAME, socket.SOCK_SEQPACKET, "Console FX commands") as listener:
        endpoint = Endpoint(listener, fx) if listener else None
        try:
            yield endpoint
            if endpoint:
                endpoint.end_subscriptions()
        finally:
            if endpoint:
                endpoint.close()


class Watcher:
    """Only one unacknowledged snapshot. Coalesce changes for slow readers."""

    def __init__(self, meters):
        self.meters = meters
        self.last = None
        self.waiting = False

    def publish(self, peer, state, meters):
        try:
            packet = peer.recv(4)
        except BlockingIOError:
            if self.waiting:
                return False
        else:
            if not self.waiting or packet != b"ack":
                raise OSError("closed or invalid FX subscription")
            self.waiting = False
        if self.meters:
            state = dict(state, **meters)
        if state != self.last:
            send(peer, state, "status")
            self.waiting = True
            self.last = state
        return self.meters


class Endpoint:
    """One guarded command or a read-only subscription per connection."""

    def __init__(self, listener, fx):
        self.listener = listener
        self.fx = fx
        self.reader = self.writer = None
        self.previous = None
        self.watchers = {}
        self.capabilities = capabilities(fx)

    def close(self):
        for peer in (self.reader, self.writer, *self.watchers):
            if peer:
                peer.close()

    def end_subscriptions(self):
        # A normal stop withdraws controls before driver shutdown. Never
        # turn an interrupted edit or a broker failure into a clean EOF.
        fx = self.fx
        if (self.writer or fx.peer.fileno() < 0 or fx.rebind or fx.queued
                or (fx.pending and fx.pending[0] != 7)):
            return
        for peer in self.watchers:
            with suppress(OSError):
                send(peer, {}, "closed")

    def snapshot(self, online):
        fx = self.fx
        strips = [fx.slot(i, online) for i in range(2)]
        meters = [[], []]
        for index, strip in enumerate(strips):
            for pos, slot in enumerate(strip.get("slots", [strip])):
                meter = None
                if "editor" in slot:
                    editor = slot["editor"]
                    needle = editor.pop("needle")
                    sample = editor.pop("sample")
                    if needle is not None:
                        meter = dict(sample=sample, expires_monotonic=fx.chains[index][pos].expires)
                        if editor.get("neve_meter"):
                            frames = neve_displays(needle, slot["active"].startswith("neve88legacy-"))
                            if frames is None:
                                meter = None
                            else:
                                meter.update(neve_frames=needle, unit="packed_frames", frames=frames)
                        else:
                            meter.update(gain_reduction=needle / 65536, unit="needle_travel")
                    names = fx.specs[slot["active"].split("-")[0]].names
                    editor["positions"] = dict(zip(names, editor["positions"], strict=True))
                meters[index].append(meter)
        self.meters = dict(meters=[m[0] if m else None for m in meters], slot_meters=meters)
        # A fresh session, even with identical slots, starts with a new token.
        # Meter traffic alone must not invalidate an edit.
        identity = (online, strips, tuple(fx.source), fx.receipt)
        if identity != self.previous:
            self.previous = identity
            self.revision = secrets.token_hex(12)
        return dict(revision=self.revision, inputs=strips, capabilities=self.capabilities)

    def poll(self, active):
        fx = self.fx
        online = active and fx.peer.fileno() >= 0
        self.commands(online)
        if not self.watchers:
            return
        online = online and fx.peer.fileno() >= 0
        state = self.snapshot(online)
        demand = False
        for peer, watcher in list(self.watchers.items()):
            try:
                if online:
                    demand |= watcher.publish(peer, state, self.meters)
                    continue
                send(peer, state, "unknown")
            except OSError:
                pass
            peer.close()
            del self.watchers[peer]
        if demand and not self.reader and not self.writer:
            fx.watch_meter()

    def commands(self, online):
        fx = self.fx
        state = self.snapshot(online)
        if self.writer and (not online or (fx.receipt is not self.previous_receipt and fx.receipt[0] == self.ticket)):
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
            expired = time.monotonic() >= self.deadline
            try:
                # Defer edits until the passive meter read completes. A watch
                # can start immediately, including during DAW activation.
                if not expired and fx.pending and fx.pending[0] == 7 and not fx.queued:
                    if self.reader.recv(128, socket.MSG_PEEK) not in (b"", b"watch", b"watch meters"):
                        return
                packet, _, flags, _ = self.reader.recvmsg(128)
            except BlockingIOError:
                if expired:
                    raise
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
            if online and packet in (b"watch", b"watch meters"):
                if len(self.watchers) < 16:
                    self.watchers[self.reader] = Watcher(packet == b"watch meters")
                    self.reader = None
                    return
                result = "busy"
            else:
                result = self.dispatch(packet.decode("ascii"), state, expired=expired) if online else "unknown"
            if result is None:
                self.writer, self.reader = self.reader, None
                # The owner may be waiting for a confirmed monitor hold
                # before its first broker command consumes a sequence.
                self.previous_receipt = fx.receipt
                self.ticket = fx.rebind.ticket if fx.rebind else fx.sequence
                return
            send(self.reader, self.snapshot(online and fx.peer.fileno() >= 0), result)
        except (OSError, UnicodeError):
            pass
        if self.reader:
            self.reader.close()
            self.reader = None

    def dispatch(self, command, state, *, expired):
        match = re.fullmatch(r"([0-9a-f]{24}) (load|insert|move|clear|set|mode|bypass|resume|replace|save|restore|recall|recall-rec)"
                             r" ([12])(?:\.([1-4]))? (empty|strip|[a-z0-9]+-(?:mon|rec))"
                             r"(?: ([a-z0-9-]+)(?: ([0-9]{1,5}))?)?", command)
        if not match:
            return "invalid"
        revision, op, channel, number, key, param, value = match.groups()
        strip_op = op in ("save", "restore", "recall", "recall-rec")
        if ((op == "set") != (value is not None)
                or (op in ("set", "mode", "replace", "move")) != (param is not None)
                or (op == "move" and param not in ("1", "2", "3", "4"))
                or (op == "mode" and param not in ("mon", "rec"))
                or (strip_op != (key == "strip"))
                or ((strip_op or op == "mode") and number)
                or (key == "empty" and op != "mode")):
            return "invalid"
        if expired:
            return "busy"
        fx = self.fx
        if revision != self.offer or revision != state["revision"]:
            return "stale"
        if self.writer or fx.pending or fx.queued or fx.rebind:
            return "busy"
        index, pos = int(channel) - 1, int(number or "1") - 1
        strip = state["inputs"][index]
        chain = strip.get("slots", [strip] if strip["active"] else [])
        if strip["reason"] or pos >= fx.limit or pos > len(chain):
            return "declined"
        slot = chain[pos] if pos < len(chain) else {}
        expected = None if op == "load" or key == "empty" else key
        if not strip_op and op != "insert" and slot.get("active") != expected:
            return "declined"
        if op == "set":
            editor = slot.get("editor")
            if not editor or param not in editor["positions"] or editor["reason"]:
                return "declined"
            knob = fx.specs[key.split("-")[0]].names.index(param)
            action = f"input-control {index} {editor['generation']} set {knob} {value}"
        else:
            if (op in ("load", "insert") and key not in fx.keys) or (op == "replace" and param not in fx.keys):
                return "invalid"
            target = {"mode": f"mode-{param}", "replace": param, "clear": "off", "load": key,
                      "insert": f"insert-{key}"}.get(op, op)
            if op == "move":
                target = f"move-{int(param)-1}"
            action = f"input-fx {index} {pos} {target}"
        local = fx.request(action)
        if local:
            return local
        if not fx.pending and not fx.rebind:
            return "declined" if fx.peer.fileno() >= 0 else "unknown"


def arguments(sub):
    fx = sub.add_parser("fx", help="physical input effects in the current local Console",
                        description="Console input effects. MON records dry. REC prints the effect. "
                                    "Use the full ID from status, e.g. 1176-mon or neve88-rec.")
    fx.add_argument("--json", action="store_true", help="return result, revision and both inputs")
    fx.add_argument("--expect", metavar="REVISION", help="require the revision from a previous status")
    verbs = fx.add_subparsers(dest="operation", required=True)
    verbs.add_parser("status", aliases=["list"], help="list installed effects and confirmed controls")
    watch = verbs.add_parser("watch", help="stream initial state and changes (JSON Lines with --json)")
    watch.add_argument("--meters", action="store_true", help="include live 1176 gain reduction and enabled Neve meters")
    watch.add_argument("--for", dest="duration", type=float, metavar="SECONDS", help="stop after this long")
    for op, description in (("save", "save this input's confirmed chain"),
                            ("restore", "finish restoring settings after an interrupted edit"),
                            ("recall", "recall the saved chain on this input, recording dry")):
        p = verbs.add_parser(op, help=description)
        p.add_argument("channel", choices=("1", "2"))
        if op == "recall":
            p.add_argument("--print", action="store_true", dest="print_fx",
                           help="explicitly restore REC on a chain saved in REC")
    for verb, help_text in (("load", "load in slot 1 or specify the next empty position using --slot"),
                            ("insert", "insert before this position"),
                            ("move", "move an effect to another position"),
                            ("clear", "remove the named effect"),
                            ("bypass", "release the effect and retain its settings"),
                            ("resume", "reload the bypassed effect and restore its settings"),
                            ("mode", "switch the entire strip between MON and REC"),
                            ("replace", "load a different title in the same mode"),
                            ("set", "set a position on the named effect")):
        parser = verbs.add_parser(verb, help=help_text)
        parser.add_argument("channel", choices=("1", "2"))
        parser.add_argument("effect", help="effect ID ending in -mon or -rec")
        if verb != "mode":
            parser.add_argument("--slot", choices=("1", "2", "3", "4"), help="position in signal order (default 1)")
        if verb == "mode":
            parser.add_argument("target", choices=("mon", "rec"), help="name the first effect or use empty")
        if verb == "move":
            parser.add_argument("target", choices=("1", "2", "3", "4"), help="new slot number")
        if verb == "replace":
            parser.add_argument("target", help="new effect ID with the same mode")
        if verb == "set":
            parser.add_argument("parameter", help="parameter ID from fx --json status")
            parser.add_argument("position", type=int, help="exact position or index from the parameter description")


def emit_event(state, *, sort_keys=False):
    """Keep the CLI output pipe separate from the owner's reply socket."""
    try:
        print(json.dumps(state, separators=(",", ":"), allow_nan=False, sort_keys=sort_keys), flush=True)
    except BrokenPipeError:
        # A consumer such as head -1 has gone. Prevent a second failed flush
        # at interpreter exit without changing the owner's signal handling.
        with open(os.devnull, "wb") as sink:
            os.dup2(sink.fileno(), sys.stdout.fileno())
        return False
    return True


def report(args, state):
    try:
        return display(args, state)
    except BrokenPipeError:
        # A text consumer disappearing cannot change an owner receipt.
        with open(os.devnull, "wb") as sink:
            os.dup2(sink.fileno(), sys.stdout.fileno())
        if state["result"] in ("confirmed", "updated", "unchanged"):
            control_diagnostic(f"FX {state['result']}, but the output reader closed. Do not retry.")
        return 1


def display(args, state):
    result = state["result"]
    hints = {
        "busy": "Wait for pending edits to finish or close an unused subscription.",
        "invalid": "Use installed effect IDs and parameters from fx --json status.",
        "stale": "Read fx --json status again and review the changed inputs before editing.",
        "declined": "Check the active ID, mode, bypass, input reasons and supported parameter positions.",
        "unavailable": "Check that the local Console session has physical input effects enabled.",
        "unknown": "FX state unknown. Check the session before continuing. Do not retry automatically.",
        "partial": "FX change incomplete. Check the current effect and settings before recording.",
    }
    if result in hints:
        # A lost write receipt retains the original minimal unknown result.
        if "inputs" in state or args.operation == "watch" or result == "unavailable":
            state["message"] = hints[result]
        control_diagnostic(hints[result])
    if args.json:
        if not emit_event(state):
            if result in ("confirmed", "updated", "unchanged"):
                control_diagnostic(f"FX {result}, but the output reader closed. Do not retry.")
            return 1
    else:
        print("FX", result, state.get("revision", ""))
        for channel, strip in enumerate(state.get("inputs", []), 1):
            if strip.get("alert"):
                print(f"Input {channel}  {strip['alert']} · {strip['signal']}")
            elif strip.get("signal"):
                print(f"Input {channel}  {strip['signal']}")
            if strip.get("incomplete"):
                prefix = "" if strip.get("alert") == "Settings incomplete" else f"Input {channel} settings incomplete. "
                print(f"{prefix}Use fx restore {channel} to finish.")
            for pos, slot in enumerate(strip.get("slots") or [strip], 1):
                name = slot["active"] or "empty"
                if strip.get("unknown") or result == "unknown":
                    name = "unknown"
                elif strip.get("state") == "pending":
                    name = "pending"
                elif slot["bypassed"]:
                    name += " (bypassed)"
                elif name == "empty":
                    name += " " + strip["mode"].upper()
                label = f"Input {channel}" if pos == 1 else f"  Slot {pos}"
                print(f"{label}  {name}", strip["reason"] or strip.get("placement_reason", ""))
                if name not in ("unknown", "pending") and "editor" in slot:
                    editor = slot["editor"]
                    print(" ", *(f"{k}={v}" for k, v in editor["positions"].items()), editor["reason"] or "")
                if "meters" in state and slot["active"]:
                    meter = (state["slot_meters"][channel - 1][pos - 1] if "slot_meters" in state
                             else state["meters"][channel - 1])
                    if slot["active"].startswith("1176-"):
                        print("  GR needle", f"{meter['gain_reduction']:.1%}" if meter else "unavailable")
                    elif slot.get("editor", {}).get("neve_meter"):
                        frames = meter.get("frames") if meter else None
                        print("  Neve frames", " ".join(f"{k}={v}" for k, v in frames.items())
                              if frames else "unavailable")
        if result == "status" and args.operation != "watch":
            for title, info in state["capabilities"].items():
                ids = "  ".join(f"{title}-{mode}" for mode in sorted(info["modes"]))
                print(f"  {info['name']}  {ids}")
        sys.stdout.flush()
    return 0 if result in ("status", "confirmed", "updated", "unchanged", "closed") else 1


def watch(peer, args):
    peer.sendall(b"watch meters" if args.meters else b"watch")
    for state in local_events(peer, args.duration):
        for series in (state.get("meters", []), *state.get("slot_meters", [])):
            for i, meter in enumerate(series):
                if meter and time.monotonic() >= meter["expires_monotonic"]:
                    series[i] = None
        if state["result"] == "closed":
            return report(args, state)
        if report(args, state):
            return 1
        # The owner may already have queued the terminal event and closed
        # while we consumed the last snapshot. Require the explicit event.
        try:
            peer.sendall(b"ack")
        except (BrokenPipeError, ConnectionResetError):
            terminal = json.loads(peer.recv(MAX_STATUS, socket.MSG_DONTWAIT))
            if terminal != {"result": "closed"}:
                raise
            return report(args, terminal)
    return 0


def run(parser, args):
    if args.host != "127.0.0.1" or args.port is not None:
        parser.error("fx only uses the current local Console, without a daemon port")
    watching = args.operation == "watch"
    if watching and args.duration is not None and (not math.isfinite(args.duration) or args.duration <= 0):
        parser.error("--for requires a positive finite duration")
    write = args.operation not in ("status", "list", "watch")
    if args.expect is not None and (not write or not re.fullmatch(r"[a-f0-9]{24}", args.expect)):
        parser.error("--expect requires a revision from status and a write command")
    effect_id = r"[a-z0-9]{1,24}-(?:mon|rec)"
    strip_op = args.operation in ("save", "restore", "recall")
    if write and not strip_op and not (args.operation == "mode" and args.effect == "empty") and not re.fullmatch(effect_id, args.effect):
        parser.error("use the full effect ID ending in -mon or -rec")
    if args.operation == "replace" and not re.fullmatch(effect_id, args.target):
        parser.error("use the replacement effect ID ending in -mon or -rec")
    if args.operation == "set" and not re.fullmatch(r"[a-z0-9-]{1,32}", args.parameter):
        parser.error("use the parameter ID from fx --json status")
    if args.operation == "set" and not 0 <= args.position <= 32768:
        parser.error("expected a position in 0..32768")
    attempted = False
    try:
        with local_client(NAME, args.timeout) as peer:
            state = json.loads(peer.recv(MAX_STATUS))
            if state["result"] not in ("status", "unknown"):
                raise ValueError("missing Console FX snapshot")
            if state["result"] == "status" and watching:
                attempted = True
                try:
                    return watch(peer, args)
                except KeyboardInterrupt:
                    return 0
            if state["result"] == "status" and write:
                op = "recall-rec" if getattr(args, "print_fx", False) else args.operation
                effect = "strip" if strip_op else args.effect
                address = args.channel + (f".{args.slot}" if getattr(args, "slot", None) else "")
                command = f"{args.expect or state['revision']} {op} {address} {effect}"
                if args.operation == "set":
                    command += f" {args.parameter} {args.position}"
                elif args.operation in ("mode", "replace", "move"):
                    command += f" {args.target}"
                attempted = True
                packet = command.encode("ascii")
                if peer.send(packet) != len(packet):
                    raise OSError("short FX command")
                peer.settimeout(15)
                state = json.loads(peer.recv(MAX_STATUS))
                if state["result"] in ("status", "closed"):
                    raise ValueError("missing receipt")
            return report(args, state)
    except (OSError, EOFError, ValueError, TypeError, KeyError, IndexError, KeyboardInterrupt) as error:
        if not attempted:
            control_diagnostic(f"Console FX unavailable ({error})")
        return report(args, dict(result="unknown" if attempted else "unavailable"))
