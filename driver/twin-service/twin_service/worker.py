# SPDX-License-Identifier: GPL-2.0-only
"""One systemd connection for the installed desktop driver. No user paths or commands."""

import os
from pathlib import Path
import re
import signal
import socket
import stat
import struct
import subprocess as sp
import sys
import time

from . import validation
from .profile import (
    BDF, DRIVER, FW, GREETING, HOLD, INPUT_FX, MOD, MODULE, NEVE88, PAIRED, PHYSICAL_CLASSICS, PINS, PRECISION, RATE, ROOT, RULE,
    absent, arrival, check_endpoint, discover, isolation_rules, need, parameters,
)
from .trusted import (
    STAGE_MARKER, check_conflicts, check_module, check_tools, clear_staging, digest,
    locked, run, trusted,
)

LOGINS = Path("/run/systemd/users")
FIRMWARE_PATH = Path("/sys/module/firmware_class/parameters/path")
PRIVATE = ["user::rw-", "group::---", "other::---"]


def identity(path):
    item = path.stat()
    return item.st_dev, item.st_ino, item.st_rdev


def authorized(marker, purpose, module_digest=None):
    if absent(marker):
        return False
    trusted(marker)
    st = marker.lstat()
    if module_digest is None:
        module_digest = digest(MODULE)
    need(st.st_nlink == 1 and stat.S_IMODE(st.st_mode) == 0o600
         and marker.read_text() == module_digest, f"invalid {purpose} authorization")
    return True


def installed_lanes(module_digest=None):
    counts = [n for n in (2, 4)
              if authorized(ROOT / f"desktop-live-{n}", f"{n}-lane insert", module_digest)]
    need(len(counts) <= 1, "conflicting live lane counts")
    return counts[0] if counts else 1


def driver_empty():
    """A loaded module with no clients, PCI binding or dependent module."""
    return (
        (MOD / "initstate").read_text().strip() == "live"
        and (MOD / "refcnt").read_text().strip() == "0"
        and not any((MOD / "holders").iterdir())
        and (DRIVER / "module").resolve(strict=True) == MOD
        and all(p.name == "module" or stat.S_ISREG(p.lstat().st_mode) for p in DRIVER.iterdir())
    )


def unbound(dev):
    need(not os.path.lexists(MOD) and not os.path.lexists(dev / "driver"), "driver present")
    need((dev / "enable").read_text().strip() == "0", "PCI enabled")
    with (dev / "config").open("rb", buffering=0) as src:
        cfg = src.read(64)
    need(
        len(cfg) == 64
        and struct.unpack_from("<HHH", cfg) in ((0x1A00, 2, 0), (0x1A00, 2, 2))
        and struct.unpack_from("<HH", cfg, 44) == (0x1A00, 13)
        and not struct.unpack_from("<H", cfg, 6)[0] & 0xF900,
        "unexpected PCI endpoint",
    )


class Device:
    """One lease. Only an explicit request can command a live device."""

    def __init__(self, uid):
        self.uid = uid
        self.shared = [PRIVATE[0], f"user:{uid}:rw-", PRIVATE[1], "mask::rw-", PRIVATE[2]]
        self.granted = []
        self.created = []
        self.rule_id = None
        self.hold_id = None
        self.endpoint_arrival = None
        self.card_arrival = None
        self.nodes = {}
        self.phase = "new"
        self.terminating = False
        self.clock = validation.NATIVE
        self.insert = None

    def endpoint(self):
        need(discover() == self.dev, "PCI slot changed")
        need(identity(self.dev / "uevent") == self.endpoint_id, "device replaced")
        need((self.dev / "iommu_group/type").read_text().strip() in ("DMA", "DMA-FQ"), "IOMMU")

    def active_seat(self):
        login = (LOGINS / str(self.uid)).read_text().splitlines()
        seats = [row for row in login if row.startswith("ACTIVE_SEATS=")]
        need(
            "STATE=active" in login and len(seats) == 1
            and re.fullmatch(r"ACTIVE_SEATS=seat[0-9A-Za-z_-]+", seats[0]),
            "inactive or ambiguous local seat",
        )

    def ready(self):
        check_conflicts()
        need(not FIRMWARE_PATH.read_text().strip(), "custom firmware path")
        self.active_seat()
        # A replug between prepare and load can reuse both the address and
        # the sysfs inode. Require the same udev appearance as well.
        stamp = arrival(run("/usr/bin/udevadm", "info", "-q", "property", "-p", self.dev))
        need(stamp and self.endpoint_arrival in (None, stamp), "PCI attachment changed")
        self.endpoint_arrival = stamp
        self.endpoint()
        unbound(self.dev)

    def verify_files(self):
        trusted(MODULE)
        pin = ROOT / "ua_apollo.ko.sha256"
        trusted(pin)
        module_digest = digest(MODULE)
        need(module_digest == pin.read_text(), "driver changed")
        allow_gain = authorized(ROOT / "mic-gain", "MIC gain", module_digest)
        allow_edits = authorized(ROOT / "preamp-edits", "preamp edits", module_digest)
        allow_relays = authorized(ROOT / "preamp-relays", "preamp relays", module_digest)
        insert = self.insert is not None
        live_inserts = bool(insert and self.insert.dynamic)
        live_direct = live_inserts and authorized(ROOT / "desktop-live-direct", "live direct", module_digest)
        live_inputs = live_inserts and authorized(ROOT / "desktop-live-inputs", "live inputs", module_digest)
        if live_inserts:
            self.insert.input_controls = live_inputs and authorized(
                ROOT / "desktop-live-controls", "input controls", module_digest)
            self.insert.input_chains = self.insert.input_controls and authorized(
                ROOT / "desktop-live-chains", "input chains", module_digest)
            self.insert.paired = frozenset(
                key for key in PAIRED
                if authorized(ROOT / ("desktop-" + key), key, module_digest))
            need(installed_lanes(module_digest) == self.insert.lanes, "changed live lane count")
            need(authorized(ROOT / "desktop-1176", "desktop insert", module_digest),
                 "missing base insert installation")
        if insert:
            need(authorized(ROOT / ("desktop-" + self.insert.key), "desktop insert", module_digest),
                 "desktop insert not installed")
        input_reve = live_inputs and authorized(ROOT / "desktop-input-reve", "Rev E input", module_digest)
        reve = live_inserts and authorized(ROOT / "desktop-reve", "Rev E diagnostic", module_digest)
        precision = live_inserts and authorized(ROOT / "desktop-precision", "Precision diagnostic", module_digest)
        if live_inserts:
            # Snapshot precisely the approved class and physical markers.
            # Adding a marker later cannot expand this running session.
            self.insert.precision = frozenset(
                key for key in (*PRECISION, *("input-" + k for k in PRECISION if not k.endswith("st")))
                if (not key.startswith("input-") or live_inputs)
                and authorized(ROOT / ("desktop-" + key), key, module_digest))
            need(bool(self.insert.precision) == precision, "incomplete Precision diagnostic authorization")
            need(all(k[6:] in self.insert.precision for k in self.insert.precision if k.startswith("input-")),
                 "missing matching Precision mono bank")
        ampeg = live_inserts and authorized(ROOT / "desktop-ampeg", "Ampeg insert", module_digest)
        bx20_mono = insert and self.insert.key == "bx20"
        if live_inserts and self.insert.lanes == 1:
            bx20_mono = authorized(ROOT / "desktop-bx20", "mono BX 20", module_digest)
        dependencies, gain, edits = check_module(MODULE, allow_mic_gain=allow_gain,
                                                 allow_preamp_edits=allow_edits,
                                                 allow_preamp_relays=allow_relays, insert=insert,
                                                 classics=bool(insert and self.insert.code),
                                                 live_inserts=live_inserts, live_direct=live_direct,
                                                 live_inputs=live_inputs,
                                                 input_classics=live_inputs and any(
                                                     (ROOT / ("desktop-input-" + k)).is_file()
                                                     for k in PHYSICAL_CLASSICS),
                                                 live_lanes=self.insert.lanes if live_inserts else 1,
                                                 ampeg=ampeg, reve=reve, input_reve=input_reve,
                                                 bx20_mono=bx20_mono,
                                                 precision=precision,
                                                 grid=live_inserts and (ROOT / "grid_table.py").is_file(),
                                                 neve88=live_inserts and (ROOT / "neve_table.py").is_file(),
                                                 paired=self.insert.paired if live_inserts else ())
        params = parameters(self.dev.name, mic_gain=gain, preamp_edits=edits,
                            preamp_relays=allow_relays, insert=insert)
        if live_inserts:
            self.insert.ampeg = ampeg
            self.insert.bx20_mono = bx20_mono
            self.insert.reve = reve
            self.insert.input_reve = input_reve
            params = dict(params, mkii_live_insert="Y", mkii_classic=0,
                          input_strips_virtual=(1 << self.insert.lanes) - 1)
            if self.insert.lanes == 4:
                params["mkii_live_lanes"] = 4
            if live_direct:
                params["mkii_live_direct"] = "Y"
            if live_inputs:
                params["mkii_live_inputs"] = "Y"
        elif insert and self.insert.code:
            params = dict(params, mkii_classic=self.insert.code, mkii_insert_render_id=self.insert.render_id)
        return dependencies, params, module_digest if allow_relays else None

    def prepare(self):
        need(absent(HOLD), "driver lease held")
        check_tools()
        self.dev = discover()
        self.rules = isolation_rules(self.dev.name)
        self.endpoint_id = identity(self.dev / "uevent")
        self.upstream = tuple(
            p.name for p in self.dev.resolve(strict=True).parents if BDF.fullmatch(p.name)
        )
        if (ROOT / "desktop-1176").exists() and os.path.lexists(FW.parent / "universal-audio"):
            from .insert import clear_resources
            clear_resources()
        self.ready()
        _, self.params, self.relay_module_digest = self.verify_files()
        trusted(FW.parent.resolve(strict=True), directory=True)
        clear_staging()
        for folder in (FW, FW / "dsp"):
            folder.mkdir(mode=0o700)
            self.created.append((folder, identity(folder)))
        marker = FW / STAGE_MARKER
        with marker.open("xb") as output:
            self.created.append((marker, identity(marker)))
            os.fchmod(output.fileno(), 0o600)
            output.write((ROOT / "ua_apollo.ko.sha256").read_bytes())
        for key, pin in PINS.items():
            dest = FW / "dsp" / (key + ".bill")
            source = ROOT / "dsp" / dest.name
            trusted(source)
            with dest.open("xb") as output:
                self.created.append((dest, identity(dest)))
                os.fchmod(output.fileno(), 0o600)
                output.write(source.read_bytes())
            need(digest(dest) == pin, "firmware")
        trusted(RULE.parent.parent, directory=True)
        if not RULE.parent.exists():
            RULE.parent.mkdir()
            RULE.parent.chmod(0o755)
        trusted(RULE.parent, directory=True)
        with RULE.open("xb") as rule:
            self.rule_id = identity(RULE)
            rule.write(self.rules)
            os.fchmod(rule.fileno(), 0o644)
        run("/usr/bin/udevadm", "control", "--reload")

    def unstage(self):
        while self.created:
            p, key = self.created[-1]
            need(identity(p) == key and not p.is_symlink(), "firmware path replaced")
            if p in (FW, FW / "dsp"):
                p.rmdir()
            else:
                p.unlink()
            self.created.pop()

    def check_rule(self):
        trusted(RULE)
        need(identity(RULE) == self.rule_id and RULE.read_bytes() == self.rules, "lost isolation")

    def release_rule(self):
        if self.rule_id is not None:
            need(absent(MOD) and identity(RULE) == self.rule_id, "unsafe rule removal")
            RULE.unlink()
            self.rule_id = None
            run("/usr/bin/udevadm", "control", "--reload")

    def load(self):
        dependencies, params, relay_module_digest = self.verify_files()
        need(params == self.params, "driver profile changed")
        need(relay_module_digest == self.relay_module_digest, "relay driver changed")
        self.check_rule()
        for key, pin in PINS.items():
            need(digest(FW / "dsp" / (key + ".bill")) == pin, "staged firmware changed")
        for module in dependencies:
            run("/usr/sbin/modprobe", "--", module)
        self.ready()
        HOLD.touch(mode=0o600, exist_ok=False)
        self.hold_id = identity(HOLD)
        self.started = f"{time.time():.6f}"
        try:
            run("/usr/sbin/insmod", MODULE, *(f"{k}={v}" for k, v in self.params.items()))
        except sp.CalledProcessError:
            # A rejected module (for example Secure Boot) need not leave a
            # stale lease. Keep it if the original device is not demonstrably idle.
            self.endpoint()
            unbound(self.dev)
            need(identity(HOLD) == self.hold_id, "lease changed")
            HOLD.unlink()
            self.hold_id = None
            raise
        self.module_id = identity(MOD)
        self.unstage()
        run("/usr/bin/udevadm", "settle", "--timeout=30")

    def bound(self):
        self.lease()
        self.endpoint()
        self.profile()
        need((self.dev / "driver").resolve(strict=True) == DRIVER, "lost driver")
        # Only the optional host inside this service opens the raw node.
        (raw,) = Path("/dev").glob("ua_apollo[0-9]*")
        st = raw.lstat()
        need(
            stat.S_ISCHR(st.st_mode)
            and st.st_uid == 0
            and stat.S_IMODE(st.st_mode) == 0o600
            and self.dev.resolve(strict=True)
            in (Path("/sys/dev/char") / f"{os.major(st.st_rdev)}:{os.minor(st.st_rdev)}")
            .resolve(strict=True)
            .parents,
            "raw device access",
        )
        with (self.dev / "config").open("rb", buffering=0) as src:
            validation.verify_config(src.read(64))
        (card,) = (self.dev / "sound").glob("card[0-9]*")
        need(re.fullmatch("card[0-9]+", card.name), "sound card")
        n = card.name[4:]
        properties = run("/usr/bin/udevadm", "info", "-q", "property", "-p", card)
        need({"ACP_IGNORE=1", "PULSE_IGNORE=1"} <= set(properties.splitlines()), "udev isolation")
        if not self.nodes:
            self.raw = raw
            self.raw_id = identity(raw)
            self.card_arrival = arrival(properties)
            self.proc = Path("/proc/asound") / card.name
            for name in (f"controlC{n}", f"pcmC{n}D0c", f"pcmC{n}D0p"):
                path = Path("/dev/snd") / name
                self.nodes[path] = identity(path)
        need(self.raw == raw and identity(raw) == self.raw_id, "raw device changed")
        need(
            self.proc.name == card.name and arrival(properties) == self.card_arrival,
            "card changed",
        )

    def acl(self, path):
        st = path.lstat()
        need(
            stat.S_ISCHR(st.st_mode)
            and st.st_uid == 0
            and os.major(st.st_rdev) == 116
            and identity(path) == self.nodes[path],
            "sound device replaced",
        )
        local = Path("/sys/class/sound") / path.name
        need(
            (self.dev / "sound" / self.proc.name).resolve(strict=True)
            in local.resolve(strict=True).parents
            and (local / "dev").read_text().strip() == f"116:{os.minor(st.st_rdev)}",
            "wrong ALSA device",
        )
        result = run("/usr/bin/getfacl", "-cnp", path).strip().splitlines()
        need(result in (PRIVATE, self.shared), "unexpected audio ACL")
        return result

    def idle(self):
        refs = self.insert.idle_refs(self.raw_id) if self.insert else "0"
        need((MOD / "refcnt").read_text().strip() == refs, "driver busy")
        for side in "cp":
            need(
                (self.proc / f"pcm0{side}/sub0/status").read_text().strip() == "closed", "PCM busy"
            )

    def isolate(self):
        self.bound()
        self.idle()
        # Validate all three nodes before clearing any exact per-UID ACL.
        shared = [path for path in self.nodes if self.acl(path) == self.shared]
        if shared:
            run("/usr/bin/setfacl", "-b", *shared)
        self.private()
        self.idle()

    def private(self):
        need(all(self.acl(path) == PRIVATE for path in self.nodes), "ALSA access not private")

    def grant(self):
        self.check(live=True)
        if self.insert:
            if not self.insert.start(self):
                # A definite negative license response made no instance.
                self.gate("stop")
                self.remove()
                raise RuntimeError("selected insert not authorized on this Twin")
            self.bound()
            self.idle()
            self.active_seat()
            validation.idle_panel((self.proc / "mixer_state").read_text(), True, parked=True)
        self.private()
        self.granted = list(self.nodes)
        run("/usr/bin/setfacl", "-m", f"u:{self.uid}:rw-", *self.granted)
        need(all(self.acl(p) == self.shared for p in self.nodes), "grant failed")

    def live_title(self, key):
        """Recheck the original owner and exact installation before each live query."""
        need(self.phase == "revoke" and not self.granted and not self.terminating,
             "live session unavailable")
        self.bound()
        self.private()
        need(self.insert.fd is not None, "lost raw descriptor")
        self.insert.idle_refs(self.raw_id)
        need(authorized(ROOT / "desktop-live", "live inserts", self.relay_module_digest),
             "live insert permission removed")
        need(installed_lanes(self.relay_module_digest) == self.insert.lanes, "changed live lane count")
        need(authorized(ROOT / "desktop-live-direct", "live direct", self.relay_module_digest)
             == (self.params.get("mkii_live_direct") == "Y"), "changed live direct permission")
        return self.title_authorized(key)

    def title_authorized(self, key):
        """Check seat and root-owned markers without running ACL tools per knob event."""
        try:
            self.active_seat()
        except (OSError, RuntimeError, UnicodeError):
            return False
        if key in INPUT_FX:
            if (self.params.get("mkii_live_inputs") != "Y" or self.insert.lanes != 4
                    or self.params.get("mkii_live_direct") != "Y"
                    or not authorized(ROOT / "desktop-live-inputs", "live inputs", self.relay_module_digest)):
                return False
            key = key.split("-")[0]
            if key in PRECISION and "input-" + key not in self.insert.precision:
                return False
            if key == "reve" and not self.insert.input_reve:
                return False
            if key in PHYSICAL_CLASSICS and not (
                    self.insert.input_chains and self.insert.input_controls and
                    authorized(ROOT / ("desktop-input-" + key), "physical insert", self.relay_module_digest)):
                return False
            if self.insert.input_controls:
                if not authorized(ROOT / "desktop-live-controls", "input controls", self.relay_module_digest):
                    return False
                if self.insert.input_chains and not authorized(
                        ROOT / "desktop-live-chains", "input chains", self.relay_module_digest):
                    return False
            elif key != "1176":
                return False
        # A newly added marker cannot enable staging on a running driver.
        if key in PRECISION and (
                self.insert.lanes != 4 or key not in self.insert.precision
                or not authorized(ROOT / "desktop-precision", "Precision diagnostic", self.relay_module_digest)):
            return False
        if key == "reve" and not self.insert.reve:
            return False
        if key == "ampeg" and not self.insert.ampeg:
            return False
        if key == "bx20" and not self.insert.bx20_mono:
            return False
        if key in PAIRED and key not in self.insert.paired:
            return False
        return authorized(ROOT / ("desktop-" + key), "desktop insert", self.relay_module_digest)

    def revoke(self):
        # Also revoke a partial grant or a grant interrupted by client exit.
        pending, self.granted = self.granted, []
        failed = []
        for p in pending:
            try:
                if self.acl(p) == self.shared:
                    run("/usr/bin/setfacl", "-b", p)
                need(self.acl(p) == PRIVATE, "access not restored")
            except Exception:
                failed.append(p.name)
        need(not failed, "failed to restore temporary audio permissions " + repr(failed))

    def messages(self, marker, deadline):
        # Journald may lag a completed kernel operation. Wait for the
        # expected event only. The deadline limits polling, not the time
        # to read a long session. Never repeat a failed command.
        prefix = f"ua_apollo {self.dev.name}: " + marker
        while True:
            need(deadline is None or time.monotonic() < deadline, "journal deadline expired")
            log = run(
                "/usr/bin/journalctl",
                "-k",
                "-b",
                "--since=@" + str(self.started),
                "-o", "cat",
                "--no-pager",
                "-q",
                timeout=30,
            )
            if deadline is None or any(row.startswith(prefix) for row in log.splitlines()):
                return log
            if self.terminating or time.monotonic() + 0.05 >= deadline:
                return log
            time.sleep(0.05)

    def journal(self, stopped=False, finished=False, *, preflight=False, priming=False, retiring=False):
        counts = self.insert.counts() if self.insert else None
        marker = "ua_remove:" if finished else validation.receipt(counts) if stopped else "registered as "
        if finished and retiring:
            marker = validation.REMOVED
        if counts and not (stopped or finished):
            marker = counts.marker()
        if priming:
            marker = validation.VERIFIED
        log = self.messages(marker, time.monotonic() + 2)
        clock = validation.log_check(
            log, self.dev.name, stopped, finished, upstream=self.upstream,
            preflight=preflight or retiring or (finished and self.clock == validation.COLD),
            primed=priming or bool(self.clock.status), insert=counts, retiring=retiring,
        )
        if not (preflight or priming):
            need(clock == self.clock, "clock history changed")
        return clock

    def check(self, live=False, stopped=False, *, shutdown=False, preflight=False, priming=False,
              retiring_after=None):
        """Return the clock and the panel generation that refused a native insert start, if any."""
        retiring = retiring_after is not None
        if preflight or priming:
            need(not (live or stopped or shutdown), "invalid clock phase")
        self.bound()
        self.idle()
        clock = self.journal(stopped, preflight=preflight, priming=priming, retiring=retiring)
        parked = (clock != validation.NATIVE and not (live or stopped)
                  or self.insert is not None and not shutdown)
        self.private()
        mixer = (self.proc / "mixer_state").read_text()
        if retiring:
            # Allow one driver freshness interval for a newer cached page.
            # Reading the same page twice cannot authorize an unload.
            deadline = time.monotonic() + 0.2
            while True:
                current = validation.panel_generation(mixer)
                need(current >= retiring_after and not self.terminating and time.monotonic() < deadline,
                     "stale panel during idle retirement")
                if current > retiring_after:
                    break
                time.sleep(0.01)
                mixer = (self.proc / "mixer_state").read_text()
        started = validation.idle_periods((self.proc / "period_irq").read_text(), pristine=parked)
        need(shutdown or not started, "unexpected earlier transport")
        validation.control_count(mixer, started=started)
        validation.desktop_layout((self.proc / "io_map").read_text(), insert=self.insert is not None,
                                  lanes=self.insert.lanes if self.insert else 1)
        if shutdown:
            need(live != stopped, "invalid shutdown phase")
        else:
            self.active_seat()
        # A valid panel may disallow a native insert start. Finish every
        # health check before distinguishing that from a broken readback.
        native_insert = preflight and clock == validation.NATIVE and self.insert is not None
        ready, generation = validation.idle_panel(mixer, live, parked=parked and not native_insert,
                                                  insert=native_insert)
        refused = native_insert and not ready
        if refused or retiring:
            need(self.insert.fd is None and not self.granted and not self.insert.failed
                 and not self.insert.listening, "insert already in use")
            effects = [line for line in mixer.splitlines() if line.startswith("input_fx")]
            need(effects == (["input_fx 1 none", "input_fx 2 none"]
                             if self.params.get("mkii_live_inputs") == "Y" else []),
                 "unexpected input effects")
        validation.state(
            *((self.proc / name).read_text() for name in ("clock", "dsp_state", "plugin_host")),
            live, stopped, pristine=refused or retiring,
            expected=clock, insert=self.insert.counts() if self.insert else None,
        )
        self.lease()
        self.endpoint()
        self.profile()
        self.idle()
        return clock, generation if refused else None

    def profile(self):
        need(identity(MOD) == self.module_id, "driver replaced")
        for key, value in self.params.items():
            need((MOD / "parameters" / key).read_text().strip() == str(value), "driver profile")

    def prepare_clock(self):
        self.clock, refused_at = self.check(preflight=True)
        if refused_at is not None:
            # There has been no gate write. Never retry a start, even if
            # the user parks the panel during the second observation.
            self.check(preflight=True, retiring_after=refused_at)
            need(self.phase == "starting" and not self.terminating, "insert start interrupted")
            self.unload(stopped=False, retiring=True)
            raise RuntimeError(f"insert start refused, idle driver removed. {validation.PARK_PANEL}. "
                               "Turn off ALT. Power-cycle the Twin before reconnecting.")
        if self.clock == validation.NATIVE:
            return
        need(self.clock == validation.COLD and self.params["mkii_controls"] == 3,
             "unsupported cold clock")
        allow_clock = self.insert is None and authorized(ROOT / "idle-clock", "clock")
        need(self.check(preflight=True) == (self.clock, None), "unstable cold clock")
        if not allow_clock:
            self.unload(stopped=False)
            raise RuntimeError("cold 44100 Hz clock, change disabled, idle driver removed")
        fd = os.open(self.dev / "mkii_clock_48k", os.O_WRONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "wb", buffering=0) as out:
            need(not self.terminating, "worker terminating")
            need(out.write(b"48000") == 5, "short clock write")
        self.clock, _ = self.check(priming=True)
        need(self.clock.rate == RATE and self.clock.status, "unverified clock change")

    def retire_insert(self):
        # The daemon has drained its workers and closed both PCMs. No live
        # control call may race the final idle check or the destroy fence.
        need(not self.insert.listening, "insert controls still active")
        self.bound()
        self.private()
        self.idle()
        self.journal()
        started = validation.idle_periods((self.proc / "period_irq").read_text())
        mixer = (self.proc / "mixer_state").read_text()
        validation.control_count(mixer, started=started)
        validation.idle_panel(mixer, True)
        validation.healthy_transport((self.proc / "clock").read_text(),
                                     (self.proc / "dsp_state").read_text())
        self.insert.retire(started)
        self.insert.close()

    def gate(self, command):
        if command == "start":
            self.prepare_clock()
        else:
            if self.insert and self.insert.fd is not None:
                self.retire_insert()
            self.check(live=True, shutdown=True)
        payload = b"stop" if command == "stop" else "".join(PINS.values()).encode()
        with (self.dev / ("mkii_strips_" + command)).open("wb", buffering=0) as out:
            if command == "start":
                need(not self.terminating, "worker terminating")
            need(out.write(payload) == len(payload), "short gate write")

    def remove(self):
        self.check(stopped=True, shutdown=True)
        self.unload(stopped=True)

    def unload(self, *, stopped, retiring=False):
        run("/usr/sbin/rmmod", "ua_apollo")
        self.endpoint()
        unbound(self.dev)
        self.journal(stopped, True, retiring=retiring)
        self.lease()
        self.release_rule()
        need(identity(HOLD) == self.hold_id, "lease changed")
        HOLD.unlink()

    def removal_event(self, deadline=None):
        messages = self.messages("ua_remove:", deadline)
        need(
            validation.surprise_removal(messages, self.dev.name, self.raw.name),
            "no matching physical removal",
        )

    def lease(self):
        trusted(HOLD)
        self.check_rule()
        need(identity(HOLD) == self.hold_id and absent(FW), "lost driver lease")

    def replacement(self):
        """Return None if absent, False while removing, or a fresh unbound Twin.

        A consumed probe in this pinned driver refuses all later attachments
        before PCI enable. A later udev arrival proves a new appearance even
        when sysfs reuses the inode. Never access a register or bind it here.
        """
        if absent(self.dev):
            return None
        try:
            event = self.dev / "uevent"
            key = identity(event)
            if not self.card_arrival:
                need(key == self.endpoint_id, "another attachment")
                return False
            if not absent(self.dev / "driver") or (self.dev / "enable").read_text().strip() != "0":
                return False
            props = run("/usr/bin/udevadm", "info", "-q", "property", "-p", self.dev)
            stamp = arrival(props)
            if not stamp or stamp <= self.card_arrival:
                return False
            check_endpoint(self.dev, event.read_text())
            need(identity(event) == key and absent(self.dev / "driver"), "another attachment")
            return key, stamp
        except (OSError, sp.CalledProcessError):
            # A sysfs read of a disappearing attribute can return ENODEV.
            return False

    def detach(self):
        """Retire only our empty module after the kernel removed the PCI function.

        The removal log is written at entry to ua_remove(). Wait for the
        old nodes and binding to disappear before unloading.
        No strip command or register access is possible on this path.
        """
        need(not self.granted and len(self.nodes) == 3 and not self.created, "incomplete session")
        pending = (self.proc, self.raw, *self.nodes)
        deadline = time.monotonic() + 3
        self.removal_event(deadline)
        if self.insert:
            self.insert.close()
        while not absent(*pending) or (following := self.replacement()) is False:
            need(not self.terminating and time.monotonic() < deadline, "device removal incomplete")
            time.sleep(0.05)

        # ALSA can remove the nodes before the last closing descriptor
        # drops its module reference. Share the original removal deadline.
        while (MOD / "refcnt").read_text().strip() != "0":
            need(not self.terminating and time.monotonic() < deadline, "driver still in use")
            time.sleep(0.05)

        self.lease()
        self.profile()
        need(driver_empty(), "driver still in use")
        need(absent(*pending) and self.replacement() == following, "another attachment")
        need(not self.terminating, "worker terminating")
        run("/usr/sbin/rmmod", "ua_apollo")
        self.removal_event()
        self.lease()
        need(absent(MOD, DRIVER, *pending) and self.replacement() == following, "device changed")
        self.release_rule()
        need(
            identity(HOLD) == self.hold_id and absent(RULE, FW, MOD, DRIVER, *pending)
            and self.replacement() == following,
            "lease changed",
        )
        HOLD.unlink()

    def request(self, op):
        # A failed command ends the connection. In particular there is no
        # implicit stop, reattach, forced removal or retry on transport loss.
        def start():
            self.phase = "starting"
            self.gate("start")

        def stop():
            self.gate("stop")

        if self.phase == "new" and re.fullmatch("prepare-[a-z0-9]{1,12}", op):
            key = op.removeprefix("prepare-")
            need(key not in PAIRED, "stereo insert requires live inserts")
            need(key not in NEVE88, "88RS requires live inserts")
            need(key not in PRECISION, "Precision requires live inserts")
            need(key != "reve", "Rev E requires live inserts")
            need(authorized(ROOT / ("desktop-" + key), "desktop insert"), "insert not installed")
            from .insert import InsertLease, LiveInsertLease
            if key == "live":
                self.insert = LiveInsertLease(lanes=installed_lanes())
            else:
                self.insert = InsertLease(key)
            op = "prepare"
        if self.phase == "revoke" and self.insert:
            if op == "abort":
                # Calibration can fail before activation, or publishing the
                # user locator can fail after a successful bind and quiesce.
                need(self.insert.fd is not None and not self.insert.failed
                     and not self.insert.listening, "insert not quiescent")
                self.gate("stop")
                self.remove()
                self.phase = "remove"
                return
            if op == "activate":
                self.insert.activate()
                return
            if op == "quiesce":
                self.insert.quiesce()
                return
        allowed = {
            "new": {"prepare": self.prepare},
            "prepare": {"load": self.load},
            "load": {"isolate": self.isolate, "start": start},
            "isolate": {"start": start},
            "start": {"grant": self.grant, "stop": stop},
            "grant": {"revoke": self.revoke},
            "revoke": {"ping": None, "stop": stop, "detach": self.detach},
            "stop": {"remove": self.remove},
        }.get(self.phase, {})
        need(op in allowed, "out-of-order request")
        action = allowed[op]
        if action is not None:
            action()
            self.phase = op

    def terminate(self, sock):
        # Finish any in-flight operation and interrupt a blocked read. No
        # queued command can start after shutdown, even if already buffered.
        self.terminating = True
        try:
            sock.shutdown(socket.SHUT_RD)
        except OSError:
            pass

    def owner_lost(self):
        # A completed revoke is the only phase in which the owner can
        # disappear during playback. Hold the lock and only watch for the
        # old nodes to vanish. Never query live state or issue a stop.
        if self.phase != "revoke" or self.granted or len(self.nodes) != 3:
            return
        if self.insert:
            # Wake the audio worker now. Keep the raw lease until verified removal.
            self.insert.disconnect()
        while not self.terminating:
            if absent(self.proc, self.raw, *self.nodes):
                self.detach()
                return
            time.sleep(0.5)

    def receive(self, sock, deadline):
        # A socket timeout alone applies to each read, so a partial line
        # could otherwise leave temporary access open indefinitely.
        line = bytearray()
        while len(line) < 24:
            if deadline is not None:
                remaining = deadline - time.monotonic()
                need(remaining > 0, "temporary access expired")
                sock.settimeout(remaining)
            try:
                byte = sock.recv(1)
            except ConnectionError:
                byte = b""
            if not byte:
                need(not line, "incomplete driver message")
                return None
            line.extend(byte)
            if byte == b"\n":
                return bytes(line)
        raise RuntimeError("invalid driver message")

    def serve(self, sock):
        try:
            sock.sendall(GREETING)
            deadline = None
            while not self.terminating:
                if self.insert and self.insert.listening:
                    self.insert.wait(sock)
                line = self.receive(sock, deadline)
                if self.terminating:
                    return
                if line is None:
                    return self.owner_lost()
                if not (self.insert and self.insert.failed) or line == b"detach\n":
                    self.request(line[:-1].decode("ascii"))
                deadline = time.monotonic() + 15 if self.phase == "grant" else None
                sock.settimeout(15 if deadline is not None else None)
                try:
                    # A failed bind can outlive its client. Treat a broken
                    # fault reply like any other loss of the desktop owner.
                    if self.insert and self.insert.failed and line != b"detach\n":
                        sock.sendall((b"ok " if line == b"quiesce\n" else b"fault ") + line)
                        continue
                    if self.insert and self.phase == "grant":
                        self.insert.offer(sock)
                    inactive = (line in (b"ping\n", b"activate\n") and self.insert
                                and self.insert.inactive())
                    if (line == b"ping\n" and self.insert and self.insert.dynamic
                            and (key := self.insert.active_key())):
                        sock.sendall(b"active " + key.encode("ascii") + b"\n")
                    else:
                        sock.sendall((b"inactive " if inactive else b"ok ") + line)
                except ConnectionError:
                    return self.owner_lost()
                if self.phase in ("remove", "detach"):
                    return
        finally:
            try:
                self.revoke()
            finally:
                if self.insert:
                    self.insert.close()
                self.unstage()
                if self.hold_id is None and not HOLD.exists():
                    self.release_rule()


def main():
    need(
        os.geteuid() == 0 and Path(__file__).resolve().parent.parent == ROOT,
        "installed worker only",
    )
    os.umask(0o077)
    trusted(ROOT / "uid")
    uid = int((ROOT / "uid").read_text())
    with socket.socket(fileno=0) as sock, locked():
        _, peer, _ = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        need(peer == uid and uid > 0, "unauthorized peer")
        session = Device(uid)
        signal.signal(signal.SIGTERM, lambda *_: session.terminate(sock))
        try:
            session.serve(sock)
        except sp.CalledProcessError as error:
            if error.stderr:
                print(error.stderr.rstrip(), file=sys.stderr)
            raise
