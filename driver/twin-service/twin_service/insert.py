# SPDX-License-Identifier: GPL-2.0-only
"""One optional Virtual 1 lease. The device fd never leaves the driver service."""

from contextlib import contextmanager
import os
import select
import socket
import sys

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


@contextmanager
def resources(modules):
    """Keep the extra compiled modules visible to request_firmware only for CREATE."""
    root = FW.parent / "universal-audio"
    folder = root / "plugins" / "modules"
    created = []
    check_conflicts()
    try:
        for path in (root, folder.parent, folder):
            path.mkdir(mode=0o700)
            created.append((path, path.lstat(), True))
        files = {folder / (pin + ".bill"): data for pin, data in modules.items()}
        files[root / STAGE_MARKER] = (ROOT / "ua_apollo.ko.sha256").read_bytes()
        for path, data in files.items():
            with path.open("xb") as f:
                created.append((path, os.fstat(f.fileno()), False))
                os.fchmod(f.fileno(), 0o600)
                f.write(data)
        yield
    finally:
        for path, original, directory in reversed(created):
            need(os.path.samestat(original, path.lstat()), "plug-in staging replaced")
            if directory:
                path.rmdir()
            else:
                path.unlink()


class InsertLease:
    """One PCM lifetime, one effect on the Virtual 1 strip, no per-DAW hardware opens."""

    def __init__(self, key="1176"):
        # Installed alongside serve only by the explicit plug-in option. Import
        # under isolated Python, never from a desktop path or a user bundle.
        from desktop_1176 import load_bundle

        self.key = key
        self.code, self.render_id = 0, 2054
        if key != "1176":
            from desktop_classics import PROFILES
            profile = PROFILES[key]
            self.code, self.render_id = profile.code, profile.render_id
        folder = ROOT / ("legacy1176" if not self.code else "classic-" + key)
        trusted(folder, directory=True)
        for path in folder.iterdir():
            trusted(path)
        self.bundle = load_bundle(folder, key=key)
        self.fd = self.host = self.port = None
        self.listening = False
        self.failed = False

    def counts(self):
        h = self.host
        if h is None:
            return validation.Insert()
        charge = (validation.Charge(h.render_id, h.uploads, h.fills, h.tx, h.writes)
                  if h.code else None)
        return validation.Insert(h.queries, h.inserts, h.bound, h.edits, h.polls, charge)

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
        # The only transferred handle is a local socket. The audio helper
        # can submit five bounded parameters and receive a confirmed meter.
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
        print(f"Virtual 1 service stopped: {error}", file=sys.stderr)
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

    def close(self):
        self.disconnect()
        if self.fd is not None:
            if self.host is not None:
                self.host.invalidate()
            os.close(self.fd)
            self.fd = None
