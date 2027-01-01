# SPDX-License-Identifier: GPL-2.0-only
"""Optional mono and paired effect leases. The device fd never leaves the driver service."""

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
from .profile import (FW, INPUT_FX, INPUT_FX_CODES, MOD, PAIRED, PAIRED_CODES, PHYSICAL_CLASSICS,
                      PRECISION, PRECISION_DAW, PRECISION_INPUT, ROOT, need, unpack_control, unpack_input, valid_chain)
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
        physical = {"1176": frozenset(MODULES)}
        for key in (*PROFILES, *PAIRED):
            if not (ROOT / ("desktop-" + key)).is_file():
                continue
            start = ROOT / ("classic-" + key) / "startup.json"
            if key in PAIRED:
                # Both pairs use the same set of modules.
                from desktop_1176 import paired_profile
                trusted(start.parent, directory=True)
                trusted(start.parent / "12", directory=True)
                start = start.parent / "12" / start.name
                trusted(start)
                assets = paired_profile(key).files(0, start.read_bytes())
            else:
                trusted(start)
                assets = files(key, start.read_bytes())
            known = {name: pin for name, pin in assets.items()
                     if name.endswith(".bill")}
            if (key + "-mon" in INPUT_FX and
                    (key not in PHYSICAL_CLASSICS or (ROOT / ("desktop-input-" + key)).is_file())):
                physical[key] = frozenset(known.values())
            if names == known.keys():
                pins = {pin: pin for pin in known.values()}
                break
        else:
            # Recover only exact unions of installed physical banks that fit
            # a single CREATE. Repeated titles add no further modules.
            if (ROOT / "desktop-live-chains").is_file():
                from itertools import combinations
                for group in (g for n in range(2, 5) for g in combinations(physical, n)):
                    # MON uses four more words. Only REC consumes recording delay.
                    if not any(valid_chain(tuple(INPUT_FX[key + mode] for key in group))
                               for mode in ("-rec", "-mon")):
                        continue
                    union = {pin for key in group for pin in physical[key]}
                    if names == {pin + ".bill" for pin in union}:
                        pins = {pin: pin for pin in union}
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
                from desktop_classics import LIVE_ONLY, PROFILES
                need(key not in LIVE_ONLY, "title requires live inserts")
                profile = PROFILES[key]
                self.code, self.render_id = profile.code, profile.render_id
            self.bundle = self.load_bundle(key)

    def load_bundle(self, key, *, pair=None):
        # Installed alongside serve only by the explicit plug-in option. Import
        # under isolated Python, never from a desktop path or a user bundle.
        from desktop_1176 import load_bundle

        folder = ROOT / ("legacy1176" if key == "1176" else "classic-" + key)
        trusted(folder, directory=True)
        if key in PAIRED:
            need(self.dynamic and self.lanes == 4 and pair in (0, 1), "invalid stereo pair")
            need({p.name for p in folder.iterdir()} == {"12", "34"}, "unexpected stereo data")
            folder = folder / ("12", "34")[pair]
            trusted(folder, directory=True)
        for path in folder.iterdir():
            trusted(path)
        return load_bundle(folder, key=key, pair=pair)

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


# Stereo BX 20, CS-1 and RealVerb-Pro may keep a decaying lane
# reserved until stopped cleanup. Only BX 20 needs calibration edits.
HOLD_TAIL = frozenset((11, 28, 37, 130, 131, 132, 134, 135, 136, PAIRED["realverbst"].code, PAIRED["cs1st"].code))
FRAME = struct.Struct("=III")
LOAD, ACTIVATE, RELEASE = 1, 2, 3
LOAD_STATUS = 1 << 30  # Unused by both the lane ID and packed physical chain.
_NO_CAPACITY = object()
BX20ST_LOAD = (6 << 8) | 11  # Six positions including Linked Pan. Other operations keep class 11.
INPUT_LOAD, INPUT_RELEASE, INPUT_SET, INPUT_METER, INPUT_CHECK = 4, 5, 6, 7, 8
CONFIRMED = 0x10000000
REPLY = 0x80000000


@dataclass
class Lane:
    index: int
    physical: bool = False
    sequence: int = 0
    host: object = None
    control: socket.socket | None = None
    modules: frozenset = frozenset()
    pool_request: tuple | None = None
    shared_uploads: int = 0
    input_edits: tuple = ()
    input_refusals: int = 0
    additional: tuple = ()  # Active profile codes after the first on this handle.
    other_refusals: tuple = ()
    peak_edit_ms: tuple = ()
    source: str | None = None

    @property
    def label(self):
        return f"{'Input' if self.physical else 'Virtual'} {self.index + 1}"

    def disconnect(self):
        if self.control is not None:
            self.control.close()
            self.control = None

    def pending(self):
        if self.host.bound:
            return False
        if self.host.code not in HOLD_TAIL:
            return True
        # A failed probe can stay noisy long enough to be held
        # before ACTIVATE. The broker closes the effect socket before
        # its next LOAD. Keep counting the strips, but stop waiting for
        # a wet transition that can no longer be requested.
        if self.control is not None:
            try:
                if self.control.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT):
                    return True
            except BlockingIOError:
                return True
            except ConnectionResetError:
                pass
            self.disconnect()
        return False


def pools_fit(requests):
    """Necessary totals for DSP 1. Only the kernel can prove contiguous placement."""
    # Both Mic and all four Virtual strips remain resident. Include their
    # scratch floor and preserve the terminal two words of each even pool.
    used = [994, 320, 32, 20512]
    scratch = [448, 128, 32768]
    limit = (16382, 43446, 8188, 16732590)
    shared = {}
    for modules, rows, claim in requests:
        shared.update(modules)
        for pool, words, _, _ in rows:
            used[pool] += words + (words & 1)
        for i, words in enumerate(claim):
            scratch[i] = max(scratch[i], words + (words & 1))
    for pool, words in shared.values():
        used[pool] += words + (words & 1)
    return all(u + s <= cap for u, s, cap in zip(used, (0, *scratch), limit))


class LiveInsertLease(InsertLease):
    """One raw owner for Virtual channels and optional physical input overlays."""

    dynamic = True

    def __init__(self, lanes=1):
        super().__init__("live")
        need(lanes in (1, 2, 4), "unsupported lane count")
        self.lanes = lanes
        self.slots = [Lane(i) for i in range(lanes)]
        self.inputs = [Lane(i, physical=True) for i in range(2)]
        self.owners = (*self.slots, *self.inputs)
        self.events = []
        self.history = []
        self.sequence = 0
        self.activated = False
        self.wet_deadline = self.wet_slot = None
        self.paired = frozenset()
        self.ampeg = False
        self.bx20_mono = False
        self.reve = False
        self.input_reve = False
        self.precision = frozenset()
        self.neve_meters = {}
        self.input_controls = False
        self.input_chains = False

    def peers(self, slot):
        return [s for s in self.owners if s is not slot and s.host is not None]

    def peer_occupancy(self, slot):
        # CAPS reports handles. CREATE also counts the second unit of a pair.
        peers = self.peers(slot)
        return len(peers), sum(2 if s.host.code in PAIRED_CODES else 1 + len(s.additional) for s in peers)

    def shared(self, slot):
        # A module shared by three or four clients still uploads once and
        # is released by its last user, irrespective of retirement order.
        resident = frozenset().union(*(s.modules for s in self.peers(slot)))
        return len(slot.modules & resident)

    def counts(self):
        if self.lanes == 1:
            return self.snapshot(self.slots[0])._replace(previous=tuple(self.history))
        active = [self.snapshot(s) for s in self.owners if s.host is not None]
        return validation.Insert(lanes=self.lanes, previous=(*self.history, *active), events=tuple(self.events))

    def snapshot(self, slot):
        item = self.host_counts(slot.host)
        if slot.host is None:
            return item
        if slot.host.quota is True:
            return validation.Insert(queries=item.queries, sequence=slot.sequence, key=slot.host.key,
                                     lane=slot.index, quota=True, additional=slot.additional)
        return item._replace(sequence=slot.sequence, key=slot.host.key, lane=slot.index,
                             input_edits=slot.input_edits, input_refusals=slot.input_refusals,
                             additional=slot.additional, other_refusals=slot.other_refusals,
                             canceled=slot.host.canceled is True, shared_uploads=slot.shared_uploads,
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
        if self.listening:
            return ",".join(s.host.key for s in self.slots
                            if s is not self.wet_slot and s.control is not None and s.host.bound) or None

    def inactive(self):
        return self.activated and self.port is None

    def disconnect(self):
        for slot in self.owners:
            slot.disconnect()
        self.wet_deadline = self.wet_slot = None
        super().disconnect()

    def close(self):
        for slot in self.owners:
            if slot.host is not None:
                slot.host.invalidate()
        super().close()

    def retire(self, started):
        for slot in reversed(self.owners):
            if slot.host is not None:
                slot.host.destroy(transported=started)
                if self.lanes > 1:
                    self.archive(slot)

    def archive(self, slot):
        receipt = self.snapshot(slot)
        if slot.physical:
            receipt.check_input(self.lanes)
            need(not receipt.bound or receipt.inserts == 1, "unconfirmed input retirement")
        if receipt.canceled:
            receipt.check_cancellation(self.lanes)
            self.events.append((slot.sequence, True))
        self.history.append(receipt)
        if self.lanes > 1 and receipt.inserts:
            self.events.append((slot.sequence, False))
        usage = receipt.usage() if receipt.inserts else None
        titles = ",".join((receipt.key, *(INPUT_FX_CODES[c] for c in receipt.additional)))
        print(f"{slot.label} seq={receipt.sequence} key={titles} handle={receipt.handle} "
              f"queries={receipt.queries} bound={receipt.bound} destroyed={receipt.inserts} "
              f"tx={usage.transactions - receipt.shared_uploads if usage else 0} "
              f"releases={usage.modules - receipt.shared_releases if usage else 0}"
              + (f" peak_edit_ms={slot.peak_edit_ms} refused={slot.input_refusals}" if slot.peak_edit_ms else "")
              + (" canceled=True" if receipt.canceled else ""), file=sys.stderr)
        slot.host.invalidate()
        slot.host = None
        slot.modules = frozenset()
        slot.pool_request = None
        slot.shared_uploads = 0
        slot.input_edits = ()
        slot.input_refusals = 0
        slot.additional = slot.other_refusals = ()
        slot.peak_edit_ms = ()
        slot.source = None

    def fits(self, slot, code, additional=(), *, replacing=False):
        # Each paired effect takes one handle on two aligned strips. Its second
        # channel never gets a separate sequence, control port or receipt.
        if code in PAIRED_CODES and (self.lanes != 4 or slot.index not in (0, 2)):
            return False
        units = 2 if code in PAIRED_CODES else 1 + len(additional)
        if (slot.host is not None and not replacing) or self.peer_occupancy(slot)[1] + units > self.lanes:
            return False
        active = self.peers(slot)
        if not slot.physical:
            wanted = {slot.index, slot.index + 1} if code in PAIRED_CODES else {slot.index}
            if any(s.index in wanted or (s.host.code in PAIRED_CODES and s.index + 1 in wanted)
                   for s in active if not s.physical):
                return False
        # Match the diagnostic driver's pre-query exclusions in either
        # load order, including physical overlays and held wet returns.
        codes = [code, *additional, *(c for s in active for c in (s.host.code, *s.additional))]
        if 11 in codes:
            return codes == [11] and self.lanes == 4 and slot is self.slots[0]
        if 9 in codes:
            return codes == [9] and self.lanes == 1 and slot is self.slots[0]
        if any(c in PRECISION_DAW or c in PRECISION_INPUT for c in codes):
            if len(codes) != 1 or self.lanes != 4:
                return False
            if slot.physical:
                return code in PRECISION_INPUT and slot.index in (0, 1)
            return code in PRECISION_DAW and slot.index == 0
        if 103 in codes or 104 in codes:
            return len(codes) == 1 and self.lanes == 4 and slot.physical and slot.index in (0, 1)
        if 8 in codes:
            return codes == [8] and self.lanes == 4 and slot.index == 0 and not slot.physical
        return True

    def prepare_load(self, slot, code, additional, permitted):
        from desktop_1176 import Host
        from desktop_classics import PROFILES

        keys = INPUT_FX_CODES if slot.physical else {
            0: "1176", **PAIRED_CODES, **{profile.code: key for key, profile in PROFILES.items()}}
        need(code in keys, "unsupported live insert class")
        key = keys[code]
        titles = (key, *(keys[c] for c in additional))
        if (self.lanes > 1 and key == "bx20") or not all(permitted(k) for k in dict.fromkeys(titles)):
            print(f"{slot.label} seq={slot.sequence} key={key} unavailable", file=sys.stderr)
            return None
        # Only local bundle parsing is recoverable here. Device identity,
        # capabilities and board I/O stay outside the refusal handler.
        try:
            bundle = self.load_bundle(key, pair=slot.index // 2) if code in PAIRED_CODES else self.load_bundle(key)
            peers = (lambda: self.peer_occupancy(slot)) if self.lanes > 1 else None
            opts = {}
            if self.neve_meters:
                opts["neve_meters"] = self.neve_meters
            if slot.physical and self.input_controls:
                opts["input_bank"] = self.load_bundle(key.split("-")[0])
            modules = dict(bundle.modules)
            if additional:
                opts["additional"] = [(self.load_bundle(k), self.load_bundle(k.split("-")[0])) for k in titles[1:]]
                for effect, _ in opts["additional"]:
                    modules.update(effect.modules)
            host = Host(self.fd, bundle, streaming=True, lane=slot.index, peers=peers,
                        capacity=self.lanes, **opts)
            need(host.key == key and host.code == code
                 and (key not in PAIRED or host.render_id == PAIRED[key].render_id)
                 and (not slot.physical or (host.physical is True and
                      host.render_id == validation.INPUT_COST[key.split("-")[0]].startup.render_id)),
                 "unexpected profile identity")
            title = key.split("-")[0]
            if title in PRECISION:
                expected_code, descriptor = PRECISION[title]
                need((slot.physical or code == expected_code) and host.render_ids == (descriptor,)
                     and host.board_ids == (2064,), "unexpected Precision title or registry")
            request = host.pool_request(modules) if self.lanes == 4 else None
        except (OSError, ValueError, RuntimeError, KeyError) as error:
            print(f"{slot.label} seq={slot.sequence} key={key} bundle rejected: {error}",
                  file=sys.stderr)
            return None
        return host, request, modules, titles

    def memory_fits(self, slot, request):
        return self.lanes != 4 or pools_fit([request, *(s.pool_request for s in self.peers(slot))])

    def check_replacement(self, slot, seq, codes):
        # The old strip stays bound. Parse the proposed resources locally,
        # without touching the board, consuming a generation or reserving RAM.
        if (not self.input_chains or not self.input_controls or self.lanes != 4
                or slot.host is None or not slot.host.bound or seq != slot.sequence
                or not self.fits(slot, codes[0], codes[1:], replacing=True)
                or any(s.pending() for s in self.peers(slot))):
            return 1
        proposal = self.prepare_load(slot, codes[0], codes[1:], self.device.title_authorized)
        if proposal is None:
            return 1
        host, request, _, _ = proposal
        host.invalidate()
        return 0 if self.memory_fits(slot, request) else 3

    def load(self, slot, code, additional=()):
        proposal = self.prepare_load(slot, code, additional, self.device.live_title)
        if proposal is None:
            return False
        host, request, modules, titles = proposal
        key = titles[0]
        if not self.memory_fits(slot, request):
            host.invalidate()
            print(f"{slot.label} seq={slot.sequence} key={key} exceeds DSP memory", file=sys.stderr)
            return _NO_CAPACITY
        slot.pool_request = request
        slot.host = host
        slot.additional = additional
        slot.other_refusals = (0,) * len(additional)
        if slot.physical and self.input_controls:
            width = sum(len(validation.INPUT_COST[t.split("-")[0]].edits) for t in titles)
            slot.input_edits = slot.peak_edit_ms = (0,) * width
        if not host.authorize():
            self.archive(slot)
            return False
        slot.modules = frozenset(modules)
        slot.shared_uploads = self.shared(slot)
        try:
            with resources(modules):
                need(not self.device.terminating, "failed to place live effect")
                placed = host.start()
        except StageUnavailable:
            self.archive(slot)  # The successful board query still counts.
            return False
        if not placed:
            need((slot.physical and self.lanes == 4 and host.conflict is True and host.queries == 1
                  and host.handle is None and not (host.quota or host.canceled or host.inserts or host.bound))
                 or (host.canceled is True and host.quota is False)
                 or (self.lanes == 4 and host.quota is True and host.queries == 2 and host.handle is None
                     and not (host.canceled or host.inserts or host.bound)), "unconfirmed placement failure")
            # Physical EDQUOT also covers a source conflict after admission.
            # Archive both queries, but only diagnose memory on Virtual lanes.
            capacity = host.quota is True and not slot.physical
            self.archive(slot)
            return _NO_CAPACITY if capacity else False
        if slot.physical:
            need(host.bound and not host.inserts, "unconfirmed input activation")
            self.snapshot(slot).check_input(self.lanes)
        if self.lanes > 1:
            self.events.append((slot.sequence, True))
        return True

    def transition(self, slot, op, seq, code, additional=()):
        need((code in INPUT_FX_CODES) == slot.physical, "wrong insert target")
        if slot.physical:
            if op == INPUT_LOAD:
                need(seq == self.sequence + 1, "invalid input LOAD generation")
                self.sequence = seq
                if (self.lanes != 4 or self.device.params.get("mkii_live_inputs") != "Y"
                        or (additional and not (self.input_chains and self.input_controls))
                        or not self.fits(slot, code, additional)
                        or any(s.pending() for s in self.peers(slot))):
                    return False
            else:
                need(op == INPUT_RELEASE and slot.host is not None and slot.host.bound
                     and seq == slot.sequence and code == slot.host.code and additional == slot.additional,
                     "stale input generation")
            # Avoid any board traffic on a known conflict. Only the kernel
            # can recheck under the routing lock at CREATE/START/DESTROY.
            panel = (self.device.proc / "mixer_state").read_text()
            if not validation.input_ready(panel, slot.index, loading=op == INPUT_LOAD):
                return False
            if op == INPUT_LOAD:
                slot.sequence = seq
                slot.source = validation.input_source(panel, slot.index)
                return self.load(slot, code, additional)
            active = self.snapshot(slot)
            if slot.host.destroy(running=True) is False:
                # The direct send became active before the first command.
                # Preserve the assignment and all accounting for this generation.
                active.check_input(self.lanes)
                need(self.snapshot(slot) == active, "changed input after refused retirement")
                return False
            self.archive(slot)
            return True

        if op == LOAD:
            # Deny a five-control helper before staging. Consume its request
            # generation without changing the generation of any active lane.
            legacy_bx20 = code == 11
            if code == BX20ST_LOAD:
                code = 11
            need(code <= 0xff, "unsupported LOAD class")
            # A request intersecting either strip of a pair is a clean
            # refusal. Keep the existing mono generation checks otherwise.
            need(seq == self.sequence + 1 and (slot.host is None or code in PAIRED_CODES
                                              or slot.host.code in PAIRED_CODES),
                 "invalid LOAD generation")
            if legacy_bx20 or not self.fits(slot, code):
                self.sequence = seq
                return False
            need(not any(s.pending() for s in self.peers(slot)), "another activation pending")
            self.sequence = slot.sequence = seq
            return self.load(slot, code)

        need(slot.host is not None and seq == slot.sequence and code == slot.host.code,
             "stale effect generation")
        if op == ACTIVATE:
            need(not slot.host.bound and slot.control is not None, "invalid live activation")
            slot.host.live(slot.control)
        elif op == RELEASE:
            # One owner thread. A queued edit belongs only to the old socket.
            need(code not in HOLD_TAIL or slot.control is not None, "effect return held until stop")
            slot.disconnect()
            slot.host.destroy(running=True)
            self.archive(slot)
        else:
            raise RuntimeError("invalid effect operation")
        return True

    def input_control(self, op, seq, packed):
        # The broker owns the generation. The desktop supplies a logical
        # control only, never a DSP address, payload or command length.
        index, code, effect, knob, raw = unpack_control(packed)
        slot = self.inputs[index]
        host = slot.host
        if (not self.input_controls or not slot.input_edits or host is None or not host.bound
                or seq != slot.sequence or effect > len(slot.additional)
                or code != (host.code, *slot.additional)[effect] or self.device.terminating
                or not self.device.title_authorized(INPUT_FX_CODES[code])):
            return 1
        target = {"effect": effect} if slot.additional else {}
        if op == INPUT_METER:
            name = INPUT_FX_CODES[code].split("-")[0]
            render_id = validation.INPUT_COST[name].startup.render_id
            if knob or raw or (name != "1176" and render_id not in self.neve_meters):
                return 1
            value = host.input_meter(**target)
            need(value is None or (type(value) is int and 0 <= value <= 65536), "invalid meter receipt")
        else:
            # Reject an out-of-range knob on this member even when the
            # combined strip contains many more controls.
            name = INPUT_FX_CODES[code].split("-")[0]
            if knob >= len(validation.INPUT_COST[name].edits):
                return 1
            if name in validation.INPUT_MAXIMA:
                limit = validation.INPUT_MAXIMA[name][knob]
            else:
                limit = 1 if knob in (4, 5, 8, 10, 12, 14, 16, 18, 20, 22, 24, 25, 26, 29, 30, 36, 37) else 32768
            if raw > limit:
                return 1
            panel = (self.device.proc / "mixer_state").read_text()
            mode = INPUT_FX_CODES[code].rsplit("-", 1)[1]
            source = validation.input_edit_source(panel, index, mode, slot.source)
            if source is None:
                return 1
            slot.source = source
            before = host.edits
            begin = time.monotonic()
            try:
                value = host.input_set(knob, raw, **target)
            except Exception:
                elapsed = (time.monotonic() - begin) * 1000
                print(f"{slot.label} {INPUT_FX_CODES[code]} position={effect} control={knob} failed after {elapsed:.1f} ms "
                      f"peak_edit_ms={slot.peak_edit_ms}", file=sys.stderr)
                raise
            if value is None:
                # The driver explicitly declined this WRITE before publication.
                # Account for the pre-checks and leave the confirmed bank alone.
                need(host.edits == before, "conflicting control receipt")
                if effect:
                    slot.other_refusals = tuple(n + (i == effect) for i, n in enumerate(slot.other_refusals, 1))
                else:
                    slot.input_refusals += 1
            else:
                need(type(value) is int and 0 <= value <= limit and host.edits - before in (0, 1),
                     "invalid control receipt")
            if host.edits > before:
                elapsed = round(1000 * (time.monotonic() - begin), 1)
                preceding = (host.code, *slot.additional)[:effect]
                knob += sum(len(validation.INPUT_COST[INPUT_FX_CODES[c].split("-")[0]].edits) for c in preceding)
                slot.peak_edit_ms = tuple(max(n, elapsed) if i == knob else n for i, n in enumerate(slot.peak_edit_ms))
                slot.input_edits = tuple(n + (i == knob) for i, n in enumerate(slot.input_edits))
        self.snapshot(slot).check_input(self.lanes)
        return 1 if value is None else CONFIRMED | value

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
        load_status = op in (LOAD, INPUT_LOAD) and self.lanes == 4 and bool(code & LOAD_STATUS)
        if load_status:
            code &= ~LOAD_STATUS
        try:
            if op in (INPUT_SET, INPUT_METER):
                result = self.input_control(op, seq, code)
                self.reply(op, seq, result)
                return
            if op in (INPUT_LOAD, INPUT_RELEASE, INPUT_CHECK):
                try:
                    index, codes = unpack_input(code)
                except ValueError as error:
                    raise RuntimeError("unsupported physical placement") from error
                slot = self.inputs[index]
                if op == INPUT_CHECK:
                    self.reply(op, seq, self.check_replacement(slot, seq, codes))
                    return
                ok = self.transition(slot, op, seq, codes[0], codes[1:])
            else:
                index, code = divmod(code, 1 << 16)
                need(index < len(self.slots), "unsupported lane")
                slot = self.slots[index]
                ok = self.transition(slot, op, seq, code)
        except Exception:
            self.reply(op, seq, 2)
            raise
        # All DSP work is confirmed. Losing the broker now disables the
        # lane and retains any healthy effect for stopped retirement.
        if ok is _NO_CAPACITY:
            self.reply(op, seq, 3 if load_status else 1)
            return
        if op == ACTIVATE and (code in HOLD_TAIL or slot.host.key == "bx20"):
            self.wet_slot = slot
            try:
                if slot.control.send(b"W", socket.MSG_DONTWAIT) == 1:
                    # Include the PCM settle bound (14 s for Delay Mod L,
                    # 10 s for other held titles) and up to two peer tickets
                    # before the next select. A ticket can end in a 1 s ioctl.
                    seconds = 19 if code in (131, 135) else 15 if code in HOLD_TAIL else 11
                    self.wet_deadline = time.monotonic() + seconds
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
        # The Console connection stays responsive throughout effect decay.
        slot = self.wet_slot
        control = slot.control
        receipt = None
        try:
            if control in readable and self.port not in readable and time.monotonic() < self.wet_deadline:
                receipt = control.recv(2, socket.MSG_DONTWAIT)
        except OSError:
            pass
        self.wet_deadline = self.wet_slot = None
        if receipt == b"T" and slot.host.code in HOLD_TAIL:
            # Only the PCM owner can report continued signal on the
            # effect. Keep the handle and its strips reserved
            # without blocking edits or retirement of other processors.
            slot.disconnect()
            self.reply(ACTIVATE, slot.sequence, 3)
            return
        self.reply(ACTIVATE, slot.sequence, 0 if receipt == b"Q" else 2)
        if receipt != b"Q":
            print(f"{slot.host.key} wet return unavailable, stereo continues", file=sys.stderr)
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
                if self.wet_slot is not None and (
                        self.wet_slot.control in readable or self.port in readable
                        or not readable or time.monotonic() >= self.wet_deadline):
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
