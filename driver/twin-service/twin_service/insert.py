# SPDX-License-Identifier: GPL-2.0-only
"""Optional mono effect leases. The device fd never leaves the driver service."""

from contextlib import contextmanager
from dataclasses import dataclass
import os
import select
import socket
import struct
import subprocess
import sys
import time

from . import validation
from .profile import FW, MOD, ROOT, need
from .trusted import STAGE_MARKER, check_conflicts, clear_bills, trusted


def clear_resources():
    """Recover a complete effect stage after power loss, never adopt UA's tree."""
    from desktop_1176 import MODULES

    root = FW.parent / "universal-audio"
    leaf = root / "plugins" / "modules"
    pins = {pin: pin for pin in MODULES}
    if leaf.is_dir() and (ROOT / "desktop_classics.py").is_file():
        from desktop_classics import PROFILES, files
        # Match the entire staged set against an installed profile.
        # clear_bills checks identity, permissions and contents before removal.
        for path in (root, leaf.parent, leaf):
            trusted(path, directory=True)
        names = {path.name for path in leaf.iterdir()}
        for key in PROFILES:
            if not (ROOT / ("desktop-" + key)).is_file():
                continue
            start = ROOT / ("classic-" + key) / "startup.json"
            trusted(start)
            known = {name: pin for name, pin in files(key, start.read_bytes()).items()
                     if name.endswith(".bill")}
            if names == known.keys():
                pins = {pin: pin for pin in known.values()}
                break
    clear_bills(root, ("plugins", "modules"), pins)


class StageUnavailable(RuntimeError):
    """Staging failed before CREATE and all owned temporary files were removed."""


@contextmanager
def resources(modules):
    """Keep the extra compiled modules visible to request_firmware only for CREATE."""
    root = FW.parent / "universal-audio"
    folder = root / "plugins" / "modules"
    created = []
    ready = False
    tracked = True
    try:
        check_conflicts()
        for path in (root, folder.parent, folder):
            path.mkdir(mode=0o700)
            tracked = False
            created.append((path, path.lstat(), True))
            tracked = True
        files = {folder / (pin + ".bill"): data for pin, data in modules.items()}
        files[root / STAGE_MARKER] = (ROOT / "ua_apollo.ko.sha256").read_bytes()
        for path, data in files.items():
            with path.open("xb") as f:
                tracked = False
                created.append((path, os.fstat(f.fileno()), False))
                tracked = True
                os.fchmod(f.fileno(), 0o600)
                f.write(data)
        ready = True
        yield
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        if ready or not tracked:
            raise
        raise StageUnavailable("unable to stage effect modules") from error
    finally:
        # Cleanup failure supersedes any recoverable setup error.
        for path, original, directory in reversed(created):
            need(os.path.samestat(original, path.lstat()), "plug-in staging replaced")
            if directory:
                path.rmdir()
            else:
                path.unlink()


class InsertLease:
    """One PCM lifetime, one effect on the Virtual 1 strip, no per-DAW hardware opens."""

    dynamic = False
    lanes = 1

    def __init__(self, key="1176"):
        self.fd = self.host = self.port = None
        self.listening = self.failed = False
        self.key = key
        self.code, self.render_id = 0, 2054
        if not self.dynamic:
            if key != "1176":
                from desktop_classics import PROFILES
                profile = PROFILES[key]
                self.code, self.render_id = profile.code, profile.render_id
            self.bundle = self.load_bundle(key)

    def load_bundle(self, key):
        # Installed alongside serve only by the explicit plug-in option. Import
        # under isolated Python, never from a desktop path or a user bundle.
        from desktop_1176 import load_bundle

        folder = ROOT / ("legacy1176" if key == "1176" else "classic-" + key)
        trusted(folder, directory=True)
        for path in folder.iterdir():
            trusted(path)
        return load_bundle(folder, key=key)

    def counts(self):
        return self.host_counts(self.host)

    @staticmethod
    def host_counts(h):
        if h is None:
            return validation.Insert()
        charge = (validation.Charge(h.render_id, h.uploads, h.fills, h.tx, h.writes)
                  if h.code else None)
        return validation.Insert(h.queries, h.inserts, h.bound, h.edits, h.polls, charge, h.handle)

    def idle_refs(self, raw_id):
        if self.fd is None:
            return "0"
        actual = os.fstat(self.fd)
        need((actual.st_dev, actual.st_ino, actual.st_rdev) == raw_id, "raw device changed")
        return self.refs

    def start(self, device):
        from desktop_1176 import Host

        self.fd = os.open(device.raw, os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW)
        # The cdev and fops may each hold a module reference.
        self.refs = (MOD / "refcnt").read_text().strip()
        need(self.refs in ("1", "2"), "unexpected raw open references")
        device.idle()
        if self.dynamic:
            self.device = device
            return True
        self.host = Host(self.fd, self.bundle)
        licensed = self.host.authorize()
        device.check(live=True)
        if not licensed:
            self.close()
            return False
        with resources(self.bundle.modules):
            need(self.host.start(), "failed to place Virtual 1 insert")
        return True

    def offer(self, client):
        # The only transferred handle is a local control or lifecycle socket.
        self.port, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with peer:
            need(socket.send_fds(client, [b"+"], [peer.fileno()]) == 1, "control fd transfer")

    def activate(self):
        need(self.port is not None and not self.host.bound, "invalid insert binding")
        try:
            self.host.live(self.port)
        except Exception as error:
            self.fault(error)
            return
        if self.key == "bx20" and not self.quiet_return():
            # Wet state was confirmed. A missing audio acknowledgement
            # affects this insert only. Keep the healthy DSP lease for
            # normal teardown, with no second activation or locator.
            print("BX 20 wet return unavailable, stereo continues", file=sys.stderr)
            self.disconnect()
            return
        self.listening = True

    def quiesce(self):
        need(self.host.bound, "insert not active")
        self.listening = False

    def inactive(self):
        return self.host.bound and self.port is None

    def quiet_return(self):
        """Only the PCM owner can observe the tail after wet restoration."""
        try:
            if self.port.send(b"W", socket.MSG_DONTWAIT) != 1:
                return False
            # The PCM owner measures at most 10 seconds of actual samples.
            ready, _, _ = select.select([self.port], [], [], 11)
            return bool(ready) and self.port.recv(2, socket.MSG_DONTWAIT) == b"Q"
        except OSError:
            return False

    def fault(self, error):
        # A DSP operation may have completed. Keep the owner and raw lease
        # alive for verified physical removal, never send a second command.
        self.failed = True
        print(f"Insert service stopped: {error}", file=sys.stderr)
        self.disconnect()

    def disconnect(self):
        self.listening = False
        if self.port is not None:
            self.port.close()
            self.port = None

    def wait(self, client):
        # Serialize requests with lease changes on the owner thread. Give
        # shutdown priority even when a host is automating continuously.
        while self.listening:
            readable, _, _ = select.select([client, self.port], [], [])
            if client in readable:
                return
            try:
                try:
                    packet = self.port.recv(1, socket.MSG_PEEK)
                except ConnectionResetError:
                    packet = b""
                if packet:
                    self.host.service()
                    continue
            except Exception as error:
                self.fault(error)
                return
            self.disconnect()

    def retire(self, started):
        if self.host is not None:
            self.host.destroy(transported=started)

    def close(self):
        self.disconnect()
        if self.fd is not None:
            if self.host is not None:
                self.host.invalidate()
            os.close(self.fd)
            self.fd = None


FRAME = struct.Struct("=III")
LOAD, ACTIVATE, RELEASE = 1, 2, 3
REPLY = 0x80000000


@dataclass
class Lane:
    index: int
    sequence: int = 0
    host: object = None
    control: socket.socket | None = None
    modules: frozenset = frozenset()
    shared_uploads: int = 0

    def disconnect(self):
        if self.control is not None:
            self.control.close()
            self.control = None


class LiveInsertLease(InsertLease):
    """One raw owner serializes lifecycle operations on the reserved Virtual channels."""

    dynamic = True

    def __init__(self, lanes=1):
        super().__init__("live")
        need(lanes in (1, 2, 4), "unsupported lane count")
        self.lanes = lanes
        self.slots = [Lane(i) for i in range(lanes)]
        self.events = []
        self.history = []
        self.sequence = 0
        self.activated = False
        self.wet_deadline = None

    def peers(self, slot):
        return [s for s in self.slots if s is not slot and s.host is not None]

    def shared(self, slot):
        # A module shared by three or four clients still uploads once and
        # is released by its last user, irrespective of retirement order.
        resident = frozenset().union(*(s.modules for s in self.peers(slot)))
        return len(slot.modules & resident)

    def counts(self):
        if self.lanes == 1:
            return self.snapshot(self.slots[0])._replace(previous=tuple(self.history))
        active = [self.snapshot(s) for s in self.slots if s.host is not None]
        return validation.Insert(lanes=self.lanes, previous=(*self.history, *active), events=tuple(self.events))

    def snapshot(self, slot):
        item = self.host_counts(slot.host)
        if slot.host is None:
            return item
        return item._replace(sequence=slot.sequence, key=slot.host.key, lane=slot.index,
                             shared_uploads=slot.shared_uploads,
                             shared_releases=self.shared(slot) if item.inserts else 0)

    def activate(self):
        need(self.port is not None and not self.activated, "invalid live binding")
        self.port.setblocking(False)
        self.activated = self.listening = True
        # The unprocessed Virtual lane may already have failed calibration.
        try:
            if not self.port.recv(1, socket.MSG_PEEK):
                self.disconnect()
        except BlockingIOError:
            pass
        except ConnectionResetError:
            self.disconnect()

    def quiesce(self):
        need(self.activated, "live worker not active")
        # Wake the broker even if it is waiting on a queued request or wet
        # acknowledgement. Retain the raw fd and lease for stopped retirement.
        self.disconnect()

    def active_key(self):
        if self.listening and self.wet_deadline is None:
            return ",".join(s.host.key for s in self.slots if s.control is not None and s.host.bound) or None

    def inactive(self):
        return self.activated and self.port is None

    def disconnect(self):
        for slot in self.slots:
            slot.disconnect()
        self.wet_deadline = None
        super().disconnect()

    def close(self):
        for slot in self.slots:
            if slot.host is not None:
                slot.host.invalidate()
        super().close()

    def retire(self, started):
        for slot in reversed(self.slots):
            if slot.host is not None:
                slot.host.destroy(transported=started)
                if self.lanes > 1:
                    self.archive(slot)

    def archive(self, slot):
        receipt = self.snapshot(slot)
        self.history.append(receipt)
        if self.lanes > 1 and receipt.inserts:
            self.events.append((slot.sequence, False))
        usage = receipt.usage() if receipt.inserts else None
        print(f"Virtual {slot.index + 1} seq={receipt.sequence} key={receipt.key} handle={receipt.handle} "
              f"queries={receipt.queries} bound={receipt.bound} destroyed={receipt.inserts} "
              f"tx={usage.transactions - receipt.shared_uploads if usage else 0} "
              f"releases={usage.modules - receipt.shared_releases if usage else 0}", file=sys.stderr)
        slot.host.invalidate()
        slot.host = None
        slot.modules = frozenset()
        slot.shared_uploads = 0

    def load(self, slot, code):
        from desktop_1176 import Host
        from desktop_classics import PROFILES

        keys = {0: "1176", **{profile.code: key for key, profile in PROFILES.items()}}
        need(code in keys, "unsupported live insert class")
        key = keys[code]
        if (self.lanes > 1 and key == "bx20") or not self.device.live_title(key):
            print(f"Virtual {slot.index + 1} seq={slot.sequence} key={key} unavailable", file=sys.stderr)
            return False
        # Only local bundle parsing is recoverable here. Device identity,
        # capabilities and board I/O stay outside the refusal handler.
        try:
            bundle = self.load_bundle(key)
            peers = (lambda: len(self.peers(slot))) if self.lanes > 1 else None
            host = Host(self.fd, bundle, streaming=True, lane=slot.index, peers=peers, capacity=self.lanes)
            need(host.code == code, "unexpected profile identity")
        except (OSError, ValueError, RuntimeError, KeyError) as error:
            print(f"Virtual {slot.index + 1} seq={slot.sequence} key={key} bundle rejected: {error}",
                  file=sys.stderr)
            return False
        slot.host = host
        if not host.authorize():
            self.archive(slot)
            return False
        slot.modules = frozenset(bundle.modules)
        slot.shared_uploads = self.shared(slot)
        try:
            with resources(bundle.modules):
                need(not self.device.terminating and host.start(), "failed to place live effect")
        except StageUnavailable:
            self.archive(slot)  # The successful board query still counts.
            return False
        if self.lanes > 1:
            self.events.append((slot.sequence, True))
        return True

    def transition(self, slot, op, seq, code):
        if op == LOAD:
            need(slot.host is None and seq == self.sequence + 1, "invalid LOAD generation")
            need(all(s.host.bound for s in self.peers(slot)), "another activation pending")
            self.sequence = slot.sequence = seq
            return self.load(slot, code)

        need(slot.host is not None and seq == slot.sequence and code == slot.host.code,
             "stale effect generation")
        if op == ACTIVATE:
            need(not slot.host.bound and slot.control is not None, "invalid live activation")
            slot.host.live(slot.control)
        elif op == RELEASE:
            # One owner thread. A queued edit belongs only to the old socket.
            slot.disconnect()
            slot.host.destroy(running=True)
            self.archive(slot)
        else:
            raise RuntimeError("invalid effect operation")
        return True

    def packet(self):
        try:
            data, _, flags, _ = self.port.recvmsg(FRAME.size, 0, socket.MSG_DONTWAIT)
        except ConnectionResetError:
            self.disconnect()
            return
        if not data:
            self.disconnect()
            return
        need(not flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC) and len(data) == FRAME.size,
             "malformed lifecycle request")
        op, seq, code = FRAME.unpack(data)
        try:
            index, code = divmod(code, 1 << 16)
            need(index < self.lanes, "unsupported lane")
            slot = self.slots[index]
            ok = self.transition(slot, op, seq, code)
        except Exception:
            self.reply(op, seq, 2)
            raise
        # All DSP work is confirmed. Losing the broker now disables the
        # lane and retains any healthy effect for stopped retirement.
        if op == ACTIVATE and slot.host.key == "bx20":
            try:
                if slot.control.send(b"W", socket.MSG_DONTWAIT) == 1:
                    self.wet_deadline = time.monotonic() + 11
                    return
            except OSError:
                pass
            self.wet_reply([])
            return
        self.reply(op, seq, int(not ok), slot)

    def reply(self, op, seq, result, slot=None):
        reply = FRAME.pack(op | REPLY, seq, result)
        try:
            if not result and op == LOAD:
                slot.control, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
                with peer:
                    sent = socket.send_fds(self.port, [reply], [peer.fileno()], socket.MSG_DONTWAIT)
            else:
                sent = self.port.send(reply, socket.MSG_DONTWAIT)
            if sent == len(reply):
                return
        except OSError:
            pass
        self.disconnect()

    def wet_reply(self, readable):
        # The Console connection stays responsive throughout spring decay.
        control = self.slots[0].control
        try:
            ok = (control in readable and self.port not in readable
                  and control.recv(2, socket.MSG_DONTWAIT) == b"Q")
        except OSError:
            ok = False
        self.wet_deadline = None
        self.reply(ACTIVATE, self.sequence, 0 if ok else 2)
        if not ok:
            print("BX 20 wet return unavailable, stereo continues", file=sys.stderr)
            self.disconnect()

    def wait(self, client):
        while self.listening:
            controls = [s for s in self.slots if s.control is not None and s.host.bound]
            sockets = [client, self.port, *(s.control for s in controls)]
            timeout = None if self.wet_deadline is None else max(0, self.wet_deadline - time.monotonic())
            readable, _, _ = select.select(sockets, [], [], timeout)
            if client in readable or self.device.terminating:
                return
            try:
                if self.wet_deadline is not None:
                    self.wet_reply(readable)
                    continue
                # One ticket per ready lane before any placement. Recheck
                # shutdown between bounded operations, even under automation.
                for slot in controls:
                    if slot.control not in readable:
                        continue
                    try:
                        packet = slot.control.recv(1, socket.MSG_PEEK)
                    except ConnectionResetError:
                        packet = b""
                    if packet:
                        slot.host.service()
                    else:
                        slot.disconnect()
                    if self.device.terminating or select.select([client], [], [], 0)[0]:
                        return
                if self.port in readable:
                    self.packet()
            except Exception as error:
                self.fault(error)
