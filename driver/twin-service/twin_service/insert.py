# SPDX-License-Identifier: GPL-2.0-only
"""Optional 1176LN Legacy lease. The device fd never leaves the driver service."""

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

    clear_bills(FW.parent / "universal-audio", ("plugins", "modules"),
                {pin: pin for pin in MODULES})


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

    def __init__(self):
        # Installed alongside serve only by the explicit plug-in option. Import
        # under isolated Python, never from a desktop path or a user bundle.
        from desktop_1176 import FILES, load_bundle

        folder = ROOT / "legacy1176"
        trusted(folder, directory=True)
        for name in FILES:
            trusted(folder / name)
        self.bundle = load_bundle(folder)
        self.fd = self.host = self.port = None
        self.listening = False
        self.failed = False

    def counts(self):
        h = self.host
        if h is None:
            return validation.Insert()
        return validation.Insert(h.queries, h.inserts, h.bound, h.edits, h.polls)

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
            need(self.host.start(), "failed to place 1176")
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
        self.listening = True

    def fault(self, error):
        # A DSP operation may have completed. Keep the owner and raw lease
        # alive for verified physical removal, never send a second command.
        self.failed = True
        print(f"1176 service stopped: {error}", file=sys.stderr)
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
