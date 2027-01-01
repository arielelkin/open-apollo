# SPDX-License-Identifier: GPL-2.0-only
"""Desktop owner for one cold Twin MkII DUO connection."""

from __future__ import annotations

from contextlib import contextmanager, ExitStack, nullcontext
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import stat
import struct
import subprocess as sp
import sys
import tempfile
import time

import oa_fx
import oa_strip
from oa_twin_mkii import DESKTOP_ENDPOINTS, grants

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "mixer-engine"
sys.path[:0] = [str(ROOT / "driver/twin-service"), str(ENGINE)]

from twin_service import profile, validation
from twin_service.profile import absent, arrival, need
from twin_service.trusted import trusted
from panel_audio import (BRIDGE, INSERT_BRIDGE, SYSTEM_PATH, Transport, classic_catalog, classic_keys, graph_environment,
                         insert_bridge, four_lane_keys, precision_daw_enabled, require_desktop_runtime, require_runtime)
from panel_control import LINE_PERMISSION, PHANTOM_FAULT, ROUTES, reserve_source
from panel_readback import ASOUND, SOUND, decode

DAEMON = ENGINE / "ua_mixer_daemon.py"
CLI = ROOT / "tools/oa-daemon-client.py"
BOOT = Path("/proc/sys/kernel/random/boot_id")
SND = Path("/dev/snd")


def output(*args, env=None):
    return sp.check_output(args, timeout=3, stdin=sp.DEVNULL, start_new_session=True,
                           text=True, env=env or {"PATH": SYSTEM_PATH, "LANG": "C"})


def check_runtime(prefix):
    # Check the library used by the bridge before consuming a cold start.
    # The user's existing PipeWire server may have a different version.
    server, env = graph_environment(prefix, {"PATH": SYSTEM_PATH, "LANG": "C"})
    version = output(server, "--version", env=env)
    linked = re.findall(r"^Linked with libpipewire (.*)$", version, re.M)
    require_runtime(linked, (1, 0, 5))


def check_tools():
    for name in ("pw-dump", "pw-cli", "pw-link", "setpriv", "udevadm"):
        need(shutil.which(name, path=SYSTEM_PATH), f"missing {name}")


def preference():
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return config / "open-apollo" / "desktop-1176"


def save_insert(key):
    file = preference()
    file.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=file.parent, delete=False) as pending:
        pending.write((("on" if key == "1176" else key) + "\n").encode("ascii"))
    os.replace(pending.name, file)


def installed_bundle(key):
    # The installer records its DAW directory, including custom prefixes.
    directory = ROOT / "vst3" / "directory"
    if not directory.is_file():
        return key == "1176"  # Earlier installations.
    base = Path(os.fsdecode(directory.read_bytes()))
    name = "OpenApollo" + key.upper()
    contents = base / (name + ".vst3") / "Contents"
    return (base.is_absolute() and (contents / ".installed-by-uaconsole").is_file()
            and (contents / "Resources/moduleinfo.json").is_file()
            and (contents / "Resources/VST3-SDK-LICENSE.txt").is_file()
            and any(p.is_file() for p in contents.glob(f"*-linux/{name}.so")))


def live_lanes():
    counts = [n for n in (2, 4) if (profile.ROOT / f"desktop-live-{n}").is_file()]
    need(len(counts) <= 1, "conflicting live lane counts")
    return counts[0] if counts else 1


def input_profile():
    # The worker separately verifies the private module pins and active seat.
    try:
        for marker in ("live-inputs", "live-direct", "live-4", "live", "1176"):
            trusted(profile.ROOT / ("desktop-" + marker))
    except (OSError, RuntimeError):
        return False
    return True


def panel_write_in_progress(text):
    """Distinguish a normal single write from missing or inconsistent counters."""
    rows = [s for s in text.splitlines() if s.startswith("controls ")]
    match = len(rows) == 1 and re.fullmatch(
        r"controls attempted (\d{1,10}) published (\d{1,10}) verified (\d{1,10}) busy 1 invalid 0", rows[0])
    if not match:
        return None
    attempted, published, verified = map(int, match.groups())
    return attempted if attempted == verified + 1 and published in (verified, attempted) else None


class MonitorHold:
    """Nonblocking, one-use conversation with this owner's panel daemon."""

    def __init__(self, monitor, index, line, mode):
        path, pid = monitor
        self.peer = socket.socket(socket.AF_UNIX)
        self.token = secrets.token_hex(16)
        self.resuming = False
        try:
            self.peer.setblocking(False)
            self.peer.connect(str(path))
            credentials = self.peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            if struct.unpack("3i", credentials)[:2] != (pid, os.geteuid()):
                raise OSError("panel owner changed")
            self.send(f"hold {index} {int(line)} {mode}")
        except OSError:
            self.peer.close()
            raise

    def send(self, action):
        line = f"{action} {self.token}\n".encode()
        self.peer.sendall(line)
        self.expected = b"applied " + line
        self.deadline = time.clock_gettime(time.CLOCK_BOOTTIME) + 4

    def resume(self, mode):
        self.resuming = True
        self.send(f"resume {mode}")
        self.peer.shutdown(socket.SHUT_WR)

    def confirmed(self):
        if self.resuming and not self.expected:
            return True
        if self.expected and time.clock_gettime(time.CLOCK_BOOTTIME) >= self.deadline:
            raise OSError("unconfirmed monitor change")
        try:
            data = self.peer.recv(96)
        except BlockingIOError:
            return not self.expected
        if not data or not self.expected.startswith(data):
            raise OSError("lost monitor hold")
        self.expected = self.expected[len(data):]
        return not self.expected


@dataclass
class Rebind:
    """One user action may require release, placement and confirmed restores."""
    ticket: int
    index: int
    target: tuple[oa_strip.Setting, ...]
    step: str
    changed: bool = False
    interrupted: bool = False
    idle_generation: int | None = None
    busy_deadline: float | None = None
    hold: MonitorHold | None = None
    monitored: bool = False
    refusal: str | None = None

    def observe_panel(self, busy_text, generation):
        """Only defer the next step for a healthy in-flight panel write."""
        now = time.clock_gettime(time.CLOCK_BOOTTIME)
        if generation is None or (self.busy_deadline is not None and now >= self.busy_deadline):
            self.interrupted = True
        elif busy_text is None:
            # Wait through one readback after idle, even if the cached
            # generation advanced before the mailbox was released.
            if self.idle_generation is None:
                self.idle_generation = generation
            elif generation > self.idle_generation:
                self.busy_deadline = self.idle_generation = None
        elif panel_write_in_progress(busy_text):
            self.idle_generation = None
            # Match the panel transaction deadline. Never extend it.
            self.busy_deadline = self.busy_deadline or now + 3
        else:
            self.interrupted = True

    def next_setting(self, chain, specs):
        # Apply attenuation across the entire chain before adding drive.
        # Restore section settings while disabled, and lift outputs last.
        def priority(title, name, current, value):
            if name in ("output", "level", "volume") or (
                    name == "gain" and title in ("la2a", "gray", "silver", "la2")):
                return 0 if value < current else 4
            if name in ("eq", "in", "gate", "comp", "hp", "lp", "power"):
                return 3 if value else 1
            if name == "input":
                return 0 if value < current else 3
            return 2

        pending = []
        for slot, (item, target) in enumerate(zip(chain, self.target, strict=True)):
            if target.bypassed or not target.positions:
                continue
            names = specs[target.title].names
            for k, (now, value) in enumerate(zip(item.editor["positions"], target.positions, strict=True)):
                if value != now:
                    pending.append((priority(target.title, names[k], now, value), slot, k, value))
        return min(pending)[1:] if pending else None


class InputFx:
    """One outstanding transaction for the two physical strips, never retried."""

    packet = struct.Struct("=III")
    codes = profile.INPUT_FX
    names = {"1176": "1176LN Legacy", "neve88legacy": "Neve 88RS Legacy", "neve88": "Neve 88RS"}
    confirmed = 0x10000000

    @staticmethod
    def installed(marker):
        try:
            trusted(profile.ROOT / ("desktop-" + marker))
        except (OSError, RuntimeError):
            return False
        return True

    def __init__(self, peer):
        self.peer = peer
        peer.setblocking(False)
        self.sequence = 0
        self.last_generation = 0
        self.receipt = (0, None)
        self.pending = None
        self.chains = [[], []]
        self.incomplete = [None, None]
        self.mode = ["mon", "mon"]
        self.rebind = None
        self.placement = [None, None]
        self.editable = self.installed("live-controls")
        installed = {"1176", *(key for key in profile.NEVE88 if self.editable and self.installed(key))}
        self.limit = 4 if self.editable and self.installed("live-chains") else 1
        catalog = classic_catalog()
        self.names = dict(self.names)
        if self.limit > 1:
            for title in profile.PHYSICAL_CLASSICS:
                if title in catalog and "ids" in catalog[title] and self.title_enabled(title):
                    installed.add(title)
                    self.names[title] = catalog[title]["title"].removeprefix("UAD ")
        self.keys = profile.input_profiles(installed)
        self.choices = [dict(id=key, name=f"{self.names[title]} · {mode.upper()}")
                        for key in self.keys for title, mode in [key.split("-")]]
        extended = self.installed("live-neve")
        self.specs = {k: oa_strip.controls(k, catalog, extended) for k in installed}
        self.neve_meters = {key for key in installed & profile.NEVE88
                            if len(self.specs[key].names) > 5 and self.installed("neve-meters")}
        # Alerts survive the brief refusal lockout. They never authorize or retry a load.
        self.alert = [None, None]
        self.saved = [oa_strip.read(i, self.specs, self.limit) if self.editable else () for i in range(2)]
        self.saved_generation = [0, 0]
        self.source = [None, None]
        self.loaded_source = [None, None]
        self.queued = None
        self.blocked = ["Waiting for panel"] * 2
        self.panel_write = None
        self.monitor = None
        self.monitored = [False, False]
        self.live_edit = False
        self.relay_guard = self.relay_paths = self.panel_count = None
        self.declined = [(0, None)] * 2

    def poll(self):
        if self.peer.fileno() < 0:
            return
        try:
            data, _, flags, _ = self.peer.recvmsg(self.packet.size)
        except BlockingIOError:
            # A request can still be waiting behind a DAW activation.
            # The broker owns the per-command timeout and closes on fault.
            return
        except OSError:
            self.peer.close()
            return
        if not self.pending or len(data) != self.packet.size or flags & (socket.MSG_TRUNC | socket.MSG_CTRUNC):
            self.peer.close()
            return
        op, index, slot, knob, target = self.pending
        response, seq, result = self.packet.unpack(data)
        if response != op | 0x80000000 or seq != self.sequence:
            self.peer.close()
            return
        if op in (6, 7) and result != 1:
            editor = self.chains[index][slot].editor
            value = result - self.confirmed
            if op == 6 and value == target:
                editor["positions"][knob] = value
                if not self.rebind:
                    self.accept_edit(index, slot, knob, value)
                    self.receipt = (seq, "confirmed")
            elif op == 7 and 0 <= value <= 65536:
                editor.update(needle=None if editor.get("neve_meter") and not value else value, sample=seq)
                self.chains[index][slot].expires = time.monotonic() + .75
            else:
                self.peer.close()
                return
            self.pending = None
            return
        if result not in (0, 1) and not (op in (4, 8) and result == 3):
            # Keep the outstanding target so the UI cannot claim a dry input.
            self.peer.close()
            return
        self.pending = None
        change = self.rebind
        if op == 7:
            self.chains[index][slot].expires = 0.
            return
        if result:
            self.queued = None
            message = "Insufficient DSP capacity" if result == 3 else "Change declined"
            if result == 3:
                self.alert[index] = "DSP capacity exceeded"
            elif op in (4, 5, 8):
                self.alert[index] = "Change declined"
            elif op == 6 and change:
                # This restore failed on a parameter of the live chain.
                # Report its missing settings over an older load refusal.
                self.alert[index] = None
            if change and change.hold and not change.changed and op in (4, 5):
                # The broker positively refused this first operation before
                # publication. Only the original route can be resumed.
                change.refusal = message
                change.step = "resume"
                return
            if change and (change.changed or change.hold):
                self.partial()
                return
            self.rebind = None
            self.receipt = (change.ticket if change else seq, "declined")
            if op == 6:
                self.chains[index][slot].issue = (time.monotonic() + 2, "Change declined")
            else:
                self.declined[index] = (time.monotonic() + 2, message)
            return
        if op == 8:
            change.step = "release"
        elif op == 5:
            # Release alone cannot prove a replacement is active. Retain the
            # previous settings dry until the new placement is acknowledged.
            change.changed = True
            for pos, effect in enumerate(self.chains[index]):
                if self.incomplete[index] and effect.editor:
                    effect.editor["positions"] = list(self.incomplete[index][pos].positions)
                effect.bypassed = True
                effect.clear_meter()
            self.incomplete[index] = None
            if self.live(change.target):
                change.step = "place"
            else:
                self.local(index, change.target)
                self.finish()
        elif op == 4:
            # From here a failed restore is about the new chain, never
            # a previous capacity refusal.
            self.alert[index] = None
            change.changed = True
            self.chains[index] = [self.new_insert(s, factory=not s.bypassed) for s in change.target]
            self.mode[index] = change.target[0].key.split("-")[1]
            change.step = "restore"

    def finish(self):
        if not self.rebind.refusal:
            self.incomplete[self.rebind.index] = None
            self.alert[self.rebind.index] = None
        if self.rebind.hold and not self.rebind.hold.resuming:
            self.rebind.step = "resume"
            return
        self.close_hold()
        if self.rebind.refusal:
            self.declined[self.rebind.index] = (time.monotonic() + 2, self.rebind.refusal)
        self.receipt = (self.rebind.ticket, "declined" if self.rebind.refusal else "confirmed")
        self.rebind = None

    def close_hold(self):
        if self.rebind and self.rebind.hold:
            self.rebind.hold.peer.close()

    def disconnect(self):
        """Stop all pending work on loss of the owner, never restore its send."""
        self.close_hold()
        self.peer.close()
        if self.relay_guard:
            self.relay_guard.close()
            self.relay_guard = None

    @staticmethod
    def live(settings):
        return tuple(s for s in settings if not s.bypassed)

    def settings(self, index):
        return tuple(effect.setting() for effect in self.chains[index])

    def new_insert(self, setting, *, factory=False):
        editor = None
        if self.editable:
            # Even local changes must invalidate gestures from earlier editors.
            self.last_generation = max(self.sequence, self.last_generation + 1)
            positions = self.specs[setting.title].defaults if factory else setting.positions
            editor = dict(generation=self.last_generation, positions=list(positions), needle=None, sample=0)
            if setting.title in self.neve_meters:
                editor["neve_meter"] = True
        return oa_strip.Insert(setting.key, setting.bypassed, editor)

    def local(self, index, target):
        # The ordered live subsequence is unchanged. Keep those editors
        # and their meter state, including for two instances of one title.
        live = iter(self.live(self.chains[index]))
        self.chains[index] = [self.new_insert(s) if s.bypassed else next(live) for s in target]
        self.mode[index] = target[0].key.split("-")[1] if target else "mon"
        if not target:
            self.loaded_source[index] = None

    def remember_missing(self, index, target):
        self.incomplete[index] = target if self.settings(index) != target else None

    def accept_edit(self, index, slot, knob, value):
        # A subsequent explicit edit replaces the saved intention for
        # only this control, even if it matches the current DSP value.
        missing = self.incomplete[index]
        if not missing or missing[slot].positions[knob] == value:
            return "unchanged"
        desired = list(missing)
        positions = list(desired[slot].positions)
        positions[knob] = value
        desired[slot] = replace(desired[slot], positions=tuple(positions))
        self.remember_missing(index, tuple(desired))
        return "updated"

    def partial(self):
        change = self.rebind
        index = change.index
        message = "Input changed" if change.interrupted else "Settings incomplete"
        if self.chains[index] and not self.live(self.chains[index]):
            message = "Still bypassed"
        if change.step == "restore":
            self.remember_missing(index, change.target)
        if change.monitored:
            self.close_hold()
            message = "Check input monitoring"
            if self.mode[index] == "rec" and not self.live(self.chains[index]):
                message = "Recording dry · check input mute"
        self.declined[index] = (time.monotonic() + (5 if change.monitored else 2), message)
        self.receipt = (change.ticket, "partial" if change.changed else "declined")
        self.rebind = None

    def follow_source(self, index, text):
        """Retain the live chain after the driver's verified MIC/LINE change."""
        previous, current = self.loaded_source[index], self.source[index]
        chain = self.chains[index]
        if (previous == current or type(previous) is not bool or type(current) is not bool
                or not self.live(chain) or self.peer.fileno() < 0
                or self.pending and self.pending[1] == index
                or self.rebind and self.rebind.index == index
                or self.last_generation > 0xffffffff - len(chain)):
            return
        if validation.input_edit_source(text, index, self.mode[index], str(int(previous))) != str(int(current)):
            return
        # A drag started on the old source must not reach the new input.
        # Nothing about this change requires a new DSP handle or LOAD.
        self.loaded_source[index] = current
        for item in chain:
            if item.editor:
                self.last_generation += 1
                item.editor["generation"] = self.last_generation
                item.clear_meter()
        if self.queued and self.queued[0][1] == index:
            self.queued = None

    def update(self, panel, text, *, generation=None, drive=True):
        self.poll()
        if self.peer.fileno() < 0:
            self.disconnect()
            return
        self.release_if_idle()
        route = panel["direct_monitor"]
        rows = [s for s in text.splitlines() if s.lstrip().startswith("input_fx_live_edit")]
        self.live_edit = rows == ["input_fx_live_edit 1"]
        try:
            self.panel_count = validation.control_count(text)
        except RuntimeError:
            self.panel_count = None
            busy = "Panel busy"
        else:
            busy = None
        attempt = busy and panel_write_in_progress(text)
        if attempt is None:
            self.panel_write = None
        elif not self.panel_write or self.panel_write[0] != attempt:
            # Show the existing busy caption after the owner's transaction
            # deadline. Neither the deadline nor this hint authorizes a write.
            self.panel_write = (attempt, time.monotonic() + 3)
        for index in range(2):
            self.source[index] = panel[f"preamp_{index}_micline"]
            blocked = "Direct changing" if route not in ROUTES else None
            self.monitored[index] = False
            if not blocked and ROUTES.index(route) & (1 << index):
                if self.monitor and self.editable:
                    self.monitored[index] = True
                else:
                    blocked = "Turn input monitoring off first"
            # A changed source must not trap a live or retained slot. Apply
            # the full placement checks separately before each reload.
            self.blocked[index] = blocked or busy
            if not blocked:
                if panel["preamp_0_link"] or panel["preamp_1_link"]:
                    blocked = "Unlink inputs first"
                elif index == 0 and panel["preamp_0_hiz"]:
                    blocked = "Hi-Z active"
            self.placement[index] = blocked or busy
            if not self.chains[index]:
                self.blocked[index] = self.placement[index]
            elif not self.placement[index]:
                self.follow_source(index, text)
            change = self.rebind
            if change and change.index == index and change.hold and (change.hold.expected or change.hold.resuming):
                # The direct mask and busy flag can change during our own
                # panel command. No DSP work proceeds without its receipt.
                if self.source[index] != self.hold_source:
                    change.interrupted = True
                continue
            if change and change.index == index and (change.monitored or self.live(change.target)):
                # The mailbox can be busy while the input itself changes.
                # Latch that even if the DSP receipt hasn't arrived yet.
                active = change.monitored and not change.hold
                # Removing the last slot clears loaded_source. A monitored
                # removal still binds to the original hold through resume.
                origin = self.hold_source if change.hold else self.loaded_source[index]
                if blocked or self.monitored[index] != active or origin != self.source[index]:
                    change.interrupted = True
                elif busy or change.busy_deadline is not None:
                    change.observe_panel(text if busy else None, generation)
        if self.queued:
            (_, index, *_), action, source, monitored = self.queued
            release = action.endswith((" off", " bypass"))
            if (self.blocked[index] or self.monitored[index] != monitored
                    or ((monitored or not release) and (source != self.source[index] or self.placement[index]))):
                self.queued = None
                self.declined[index] = (time.monotonic() + 2, busy or "Input changed")
        if drive:
            self.advance()

    def advance(self):
        """Continue one confirmed step at a time after a fresh panel sample."""
        if self.peer.fileno() < 0:
            self.close_hold()
            return
        if self.queued and not self.pending:
            (_, action, *_), self.queued = self.queued, None
            self.request(action)
            return
        change = self.rebind
        if not change or self.pending:
            return
        if change.busy_deadline is not None and not change.interrupted:
            return
        index = change.index
        live = self.live(change.target)
        if change.hold:
            try:
                awaiting = bool(change.hold.expected)
                # The last panel sample may precede the socket receipt.
                # Wait for the next owner readback before acting on it.
                if not change.hold.confirmed() or awaiting:
                    return
                if change.hold.resuming:
                    if self.monitored[index] and not change.interrupted:
                        self.finish()
                    else:
                        self.partial()
                    return
                if self.monitored[index] or self.blocked[index] or self.source[index] != self.hold_source:
                    self.partial()
                    return
                if change.step == "resume":
                    if change.interrupted:
                        self.partial()
                    else:
                        change.hold.resume(self.mode[index] if self.live(self.chains[index]) else "none")
                    return
            except OSError:
                self.partial()
                return
        if live and (self.placement[index] or self.loaded_source[index] != self.source[index]):
            change.interrupted = True
        if change.interrupted or (change.step != "restore" and not self.granted(live)):
            self.partial()
        elif change.monitored and not change.hold:
            self.hold_monitor(index)
        elif change.step == "release":
            self.topology(5, index, self.live(self.settings(index)))
        elif change.step == "place":
            self.topology(4, index, live)
        else:
            setting = change.next_setting(self.chains[index], self.specs)
            if setting is None:
                self.finish()
                return
            slot, knob, value = setting
            if (not self.granted(live)
                    or not self.specs[change.target[slot].title].valid(knob, value)):
                self.partial()
            else:
                self.parameter(index, slot, knob, value)

    def title_enabled(self, title):
        return (self.installed(title)
                and (title not in profile.PRECISION or self.installed("precision"))
                and (title not in profile.PHYSICAL_CLASSICS or
                     (title in classic_keys() and self.installed("input-" + title))))

    def granted(self, live):
        return ((len(live) <= 1 or self.installed("live-chains"))
                and (not self.editable or self.installed("live-controls"))
                and all(self.title_enabled(s.title) for s in live))

    def slot(self, index, online):
        """The top level keeps the original first-insert projection for clients."""
        chain = self.chains[index]
        unknown = False
        state = None
        adjusting = False
        # A click accepted behind a passive meter read is already pending.
        change = self.queued[0] if self.queued else self.pending
        if self.rebind:
            change = (5, self.rebind.index)
        if self.peer.fileno() < 0 or not online:
            unknown = bool(chain) or (self.pending is not None and self.pending[1] == index)
            reason = "Insert state unknown" if unknown else "Input inserts unavailable"
        elif change and change[0] in (4, 5, 8):
            reason = "Changing insert…"
            if change[1] == index:
                state = "pending"
        elif time.monotonic() < self.declined[index][0]:
            reason = self.declined[index][1]
            state = "declined"
        elif change and change[0] == 6 and not self.blocked[index]:
            reason = "Adjusting effect…"
            adjusting = True
        else:
            reason = self.blocked[index]
            adjusting = (self.panel_write is not None and reason == "Panel busy"
                         and time.monotonic() < self.panel_write[1])
        strip = dict(active=None, mode=self.mode[index], bypassed=False, choices=self.choices, reason=reason)
        if self.monitored[index]:
            strip["monitored"] = True
        if self.peer.fileno() < 0:
            strip.update(alert="DSP disconnected", signal="Signal unknown")
        elif online and state != "pending":
            live = self.live(chain)
            prior = ""
            if self.alert[index]:
                # A refused change can follow a partial restore. Report
                # the newer refusal and retain the incomplete flag below.
                strip["alert"] = self.alert[index]
                if live:
                    prior = "Prior FX · "
            elif self.incomplete[index]:
                strip["alert"] = "Settings incomplete"
            elif chain and not live:
                strip["alert"] = "Plug-in deactivated"
            # A bypassed slot needs the route of its live neighbours
            # without marking the entire strip as deactivated.
            if "alert" in strip or len(live) < len(chain):
                if self.blocked[index] == "Direct changing":
                    direct = "Direct changing"
                elif self.monitored[index] or self.blocked[index] == "Turn input monitoring off first":
                    direct = "Direct FX" if live else "Direct dry"
                else:
                    direct = "Direct silent"
                record = "REC prints FX" if live and self.mode[index] == "rec" else "Record dry"
                strip["signal"] = f"{prior}{direct} · {record}"
        if unknown:
            strip["unknown"] = True
        elif state is not None:
            strip["state"] = state
        placement = self.placement[index]
        if chain and self.loaded_source[index] != self.source[index]:
            placement = "Input source changed"
        # A stale handle can only be released as a whole. Never let a
        # one-slot edit re-open a different source or a dry fallback.
        if self.monitored[index] and placement and not reason:
            reason = strip["reason"] = "Input changed · turn monitoring off"
        # Keep the busy reason for permission checks. A parameter transaction
        # does not change the confirmed chain or either strip's appearance.
        if adjusting:
            strip["adjusting"] = True
        if chain and placement and (not reason or (adjusting and placement != "Panel busy")):
            strip["placement_reason"] = placement
        slots = []
        for pos, item in enumerate(chain):
            view = dict(active=item.key, bypassed=item.bypassed)
            editor = item.editor
            if editor and not unknown and online and state != "pending":
                editing = change is not None and change[:3] == (6, index, pos)
                why = placement or (None if editing else reason)
                if self.monitored[index] and not self.live_edit and not why:
                    why = "Turn input monitoring off to edit"
                if time.monotonic() < item.issue[0]:
                    why = item.issue[1]
                if item.bypassed:
                    why = "Bypassed"
                view["editor"] = dict(editor, positions=editor["positions"].copy(), pending=editing,
                                      needle=editor["needle"] if time.monotonic() < item.expires else None,
                                      reason=why)
            slots.append(view)
        if slots:
            strip.update(slots[0])
        if self.limit > 1:
            strip.update(limit=self.limit, slots=slots)
        if self.incomplete[index]:
            strip["incomplete"] = True
        if self.saved[index]:
            strip["saved"] = self.saved[index][0].key.split("-")[1]
            strip["saved_generation"] = self.saved_generation[index]
        return strip

    def release_if_idle(self):
        if self.relay_guard and not (self.pending or self.queued or self.rebind):
            self.relay_guard.close()
            self.relay_guard = None

    def request(self, action):
        # A topology change can span several broker calls. Serialize it
        # with MIC/LINE until the last receipt, even when waiting behind
        # a meter. Passive meter reads don't reserve the source.
        if self.relay_paths and not self.relay_guard and not action.endswith(" meter"):
            permission, panel = self.relay_paths
            self.relay_guard = reserve_source(permission)
            if not self.relay_guard:
                return "busy"
            try:
                # Close the gap between the last UI sample and this lock.
                if validation.control_count(panel.read_text()) != self.panel_count:
                    self.release_if_idle()
                    return "declined"
            except (OSError, RuntimeError):
                self.release_if_idle()
                return "declined"
        try:
            return self._request(action)
        finally:
            self.release_if_idle()

    def _request(self, action):
        if self.rebind:
            return
        control = re.fullmatch(r"input-control ([01]) ([1-9][0-9]{0,9}) (?:meter|set ([0-9]{1,2}) ([0-9]{1,5}))", action)
        if control:
            return self.control(action, control)
        match = re.fullmatch(r"input-fx ([01]) (?:([0-3]) )?([a-z0-9-]+)", action)
        if not match:
            return
        index, pos, command = int(match[1]), int(match[2] or 0), match[3]
        strip = self.slot(index, True)
        if strip["reason"]:
            return
        original = self.incomplete[index] or self.settings(index)
        current = original[pos] if pos < len(original) else None
        target = list(original)
        if pos > len(target) or pos >= self.limit:
            return
        if command in ("save", "restore", "recall", "recall-rec", "mode-mon", "mode-rec") and pos:
            return
        if command == "save":
            if not original or not self.editable or self.incomplete[index]:
                return
            try:
                oa_strip.save(index, original, self.specs)
            except OSError:
                self.declined[index] = (time.monotonic() + 2, "Could not save effects")
                return "declined"
            # Replacing a preset in the same mode changes the target of an
            # outstanding recall even when the displayed live strip is identical.
            if self.saved[index] != original:
                self.saved[index] = original
                self.saved_generation[index] += 1
            return "updated"
        if command == "restore":
            return self.restore(index, strip)
        if command in ("recall", "recall-rec"):
            saved = self.saved[index]
            if not saved or strip.get("placement_reason"):
                return
            if command == "recall-rec" and not saved[0].key.endswith("-rec"):
                return
            target = [s.mode("mon") for s in saved] if command == "recall" else list(saved)
        elif command in ("mode-mon", "mode-rec"):
            mode = command[5:]
            if mode == self.mode[index]:
                return "unchanged"
            if strip.get("placement_reason"):
                return
            if not original:
                self.mode[index] = mode
                return "updated"
            target = [s.mode(mode) for s in original]
        elif command == "off":
            if not current:
                return
            target.pop(pos)
        elif command in ("bypass", "resume"):
            if not current or current.bypassed == (command == "bypass"):
                return
            target[pos] = replace(current, bypassed=not current.bypassed)
        elif re.fullmatch("move-[0-3]", command):
            dest = int(command[-1])
            if not current or dest >= len(target):
                return
            target.insert(dest, target.pop(pos))
        else:
            key = command.removeprefix("insert-")
            insert = key != command or not current
            if (key not in self.keys or (original and key.split("-")[1] != self.mode[index])
                    or (insert and len(target) >= self.limit) or (not insert and current.key == key)):
                return
            positions = self.specs[key.split("-")[0]].defaults if self.editable else ()
            if insert:
                target.insert(pos, oa_strip.Setting(key, positions))
            else:
                target[pos] = oa_strip.Setting(key, positions, current.bypassed)

        target = tuple(target)
        if target == original:
            if self.incomplete[index] and command in ("recall", "recall-rec"):
                return self.restore(index, strip)
            return "unchanged"
        before, after = self.live(original), self.live(target)
        if strip.get("placement_reason"):
            if command not in ("off", "bypass"):
                return
            # The physical handle cannot shed just one live insert without a
            # new placement. Release it and keep all remaining settings dry.
            if before != after:
                target = tuple(replace(s, bypassed=True) for s in target)
                after = ()
        if target and self.last_generation > 0xffffffff - len(target):
            return
        # Reject incompatible physical placements before releasing a strip.
        # The broker separately checks all owners, including DAW peers.
        exclusive = {"reve", *profile.PRECISION}
        peer = self.live(self.settings(1 - index))
        if ((len(target) > 1 and any(s.title in exclusive for s in target))
                or (after and peer and any(s.title in exclusive for s in (*after, *peer)))
                or (after and not profile.valid_chain(tuple(self.codes[s.key] for s in after)))):
            self.alert[index] = "Effects do not fit"
            self.declined[index] = (time.monotonic() + 2, "Effects do not fit")
            return
        if self.pending:
            if self.pending[0] == 7 and not self.queued:
                self.queued = ((5 if before else 4, index), action, self.source[index], self.monitored[index])
            return
        if before == after:
            # Switching MON/REC on a bypassed strip tests no DSP capacity.
            if command not in ("mode-mon", "mode-rec") or self.alert[index] != "DSP capacity exceeded":
                self.alert[index] = None
            self.local(index, target)
            self.remember_missing(index, target)
            if not original and target:
                self.loaded_source[index] = self.source[index]
            return "updated"
        if after and (before or self.editable) and not self.granted(after):
            return
        # One DSP handle owns the entire ordered signal path. Ask the broker
        # before replacing the strip. A single new title can also exceed
        # memory together with peer tracks. Older services lack this check.
        check = (before and after and self.limit > 1 and
                 (max(len(before), len(after)) > 1 or before[0].title != after[0].title))
        op = 8 if check else (5 if before else 4)
        self.rebind = Rebind(self.sequence + 1, index, target, "check" if check else ("release" if before else "place"),
                             monitored=self.monitored[index])
        if not before:
            self.loaded_source[index] = self.source[index]
        if self.monitored[index] and not check:
            self.hold_monitor(index)
        else:
            self.topology(op, index, before if op == 5 else after)

    def hold_monitor(self, index):
        self.hold_source = self.source[index]
        mode = self.mode[index] if self.live(self.chains[index]) else "none"
        try:
            self.rebind.hold = MonitorHold(self.monitor, index, self.hold_source, mode)
        except OSError:
            self.partial()

    def topology(self, op, index, live):
        value = profile.pack_input(index, tuple(self.codes[s.key] for s in live))
        self.send((op, index, None, None, None), value)

    def watch_meter(self):
        """Share GUI reads and give the least recently polled insert priority."""
        if self.pending or self.rebind or self.queued:
            return
        now = time.monotonic()
        ready = [(s.next_meter, i, p, s) for i, chain in enumerate(self.chains)
                 for p, s in enumerate(chain) if s.editor and not s.bypassed
                 and (s.key.startswith("1176-") or s.editor.get("neve_meter")) and now >= s.next_meter]
        if ready:
            _, index, _, effect = min(ready)
            self.request(f"input-control {index} {effect.editor['generation']} meter")
            effect.shared_until = effect.next_meter

    def restore(self, index, strip):
        desired = self.incomplete[index]
        if not desired or strip.get("placement_reason") or not self.granted(self.live(desired)):
            return
        if self.pending:
            if self.pending[0] == 7 and not self.queued:
                self.queued = ((5, index), f"input-fx {index} restore", self.source[index], self.monitored[index])
            return
        # Explicitly finish only the edits still missing from a confirmed
        # placement. Never issue another load or automatically retry.
        self.rebind = Rebind(self.sequence + 1, index, desired, "restore", changed=True,
                             monitored=self.monitored[index])
        if self.monitored[index]:
            self.hold_monitor(index)
        else:
            self.advance()

    def control(self, action, match):
        index = int(match[1])
        gen = int(match[2])
        chain = self.chains[index]
        pos = next((p for p, s in enumerate(chain) if s.editor and s.editor["generation"] == gen), None)
        if pos is None or chain[pos].bypassed:
            return
        item = chain[pos]
        strip = self.slot(index, True)
        editor = (strip["slots"][pos] if "slots" in strip else strip).get("editor")
        if not editor:
            return
        key = item.key
        meter = match[3] is None
        if meter:
            now = time.monotonic()
            if self.pending or now < item.shared_until:
                return
            item.next_meter = now + .2
            if not key.startswith("1176-") and not (editor.get("neve_meter") and self.installed("neve-meters")):
                item.expires = 0.
                return
        if not (self.installed("live-controls") and self.title_enabled(key.split("-")[0])):
            item.expires = 0.
            if not meter:
                item.issue = (float("inf"), "Controls unavailable")
            return
        if meter:
            self.parameter(index, pos, 0, 0, op=7)
            return
        knob, target = int(match[3]), int(match[4])
        if editor["reason"] or self.queued or not self.specs[key.split("-")[0]].valid(knob, target):
            return
        if self.pending:
            if self.pending[0] == 7 or self.pending[:4] == (6, index, pos, knob):
                self.queued = ((6, index, pos), action, self.source[index], self.monitored[index])
            return
        if editor["positions"][knob] == target:
            return self.accept_edit(index, pos, knob, target)
        self.parameter(index, pos, knob, target)

    def parameter(self, index, pos, knob, target, *, op=6):
        chain = self.chains[index]
        ordinal = len(self.live(chain[:pos]))
        value = profile.pack_control(index, self.codes[chain[pos].key], ordinal, knob, target)
        self.send((op, index, pos, knob, target), value)

    def send(self, operation, value):
        if self.sequence == 0xffffffff:
            self.peer.close()
            return
        if not input_profile():
            if operation[0] == 7:
                self.chains[operation[1]][operation[2]].expires = 0.
            else:
                self.peer.close()
            return
        message = self.packet.pack(operation[0], self.sequence + 1, value)
        try:
            if self.peer.send(message) != len(message):
                self.peer.close()
                return
        except OSError:
            self.peer.close()
            return
        self.sequence += 1
        self.pending = operation


def insert_options():
    """Derive the DAW's choices from matched service profiles and user bundles."""
    options = ["off"]
    live = (profile.ROOT / "desktop-live").is_file()
    lanes = live_lanes() if live else 0
    four = four_lane_keys()
    keys = ("1176", *(key for key in classic_keys(precision=lanes == 4) if key not in four or lanes == 4))
    if (ENGINE / "vst3_1176.py").is_file():
        for key in keys:
            if key in profile.PRECISION and not precision_daw_enabled(profile.ROOT):
                continue
            if not (profile.ROOT / ("desktop-" + key)).is_file():
                continue
            helper = insert_bridge("live") if live else (
                INSERT_BRIDGE if key == "1176" else insert_bridge(key))
            if helper.is_file() and os.access(helper, os.X_OK) and installed_bundle(key):
                options.append(key)
    try:
        raw = preference().read_bytes()
    except FileNotFoundError:
        selected = "live" if live else ("1176" if "1176" in options else "off")
    else:
        # A previous fixed title can be absent from the current lane layout.
        # Only the explicit diagnostic preference opts out of a live install.
        if live:
            selected = "off" if raw.strip() == b"off" else "live"
        else:
            selected = "1176" if raw == b"on\n" else next(
                (key for key in classic_catalog() if key not in four and raw == (key + "\n").encode()), "off")
    if live:
        if "1176" not in options:
            return ("off" if selected == "off" else "live"), ["off"]
        options.append("live")
        # A saved Off stays off. The DAW chooses among installed titles.
        if selected != "off":
            selected = "live"
    return selected, options


def daw_preference(request):
    """Report or change the preference for the next cold connection."""
    selected, choices = insert_options()
    dynamic = (profile.ROOT / "desktop-live").is_file()
    if dynamic:
        choices = [key for key in choices if key in ("off", "live")]
    if request != "list":
        if choices == ["off"] and (dynamic or selected == "off"):
            raise ValueError("no DAW insert profile installed")
        if request not in choices:
            raise ValueError(f"unavailable DAW profile {request!r}, choose from {', '.join(choices)}")
        if request != selected:
            # This atomic preference, like the disconnected GUI selector,
            # never claims desktop.lock or changes a running session.
            if not absent(profile.MOD, profile.HOLD) or discover() is not None:
                raise ValueError("disconnect the Twin before changing the DAW preference")
            save_insert(request)
            selected = request
    return dict(selected=selected, choices=choices, available=selected in choices, dynamic=dynamic)


def legacy1176(enable=None):
    """Compatibility for the original two-position preference."""
    selected, options = insert_options()
    if "1176" not in options:
        return None
    if enable is not None:
        save_insert("1176" if enable else "off")
        return enable
    return selected in ("1176", "live")


def choose_insert(window):
    if (profile.ROOT / "desktop-live").is_file():
        window.show("absent")
        window.read(.5)
        return
    selected, options = insert_options()
    if options == ["off", "1176"] and selected in options:
        window.show("absent", legacy1176=selected == "1176")
        if window.read(.5) == "legacy1176":
            save_insert("off" if selected == "1176" else "1176")
    elif len(options) > 1 or selected not in options:
        window.show("absent", daw=selected, unavailable=selected not in options)
        action = window.read(.5)
        if action in ("insert-prev", "insert-next"):
            step = 1 if action == "insert-next" else -1
            index = (options.index(selected) + step) % len(options) if selected in options else 0
            save_insert(options[index])
    else:
        window.show("absent")
        window.read(.5)


def receive_control(peer):
    marker, fds, flags, _ = socket.recv_fds(peer, 1, 1)
    try:
        need(marker == b"+" and len(fds) == 1 and not (flags & socket.MSG_CTRUNC),
             "missing DAW insert control connection")
        control = socket.socket(fileno=fds[0])
        fds.clear()
        control.set_inheritable(False)
        return control
    finally:
        for fd in fds:
            os.close(fd)


@contextmanager
def connection(cancelled):
    # A worker retiring the previous attachment holds the lock until
    # removal completes. A new worker can lose that race before greeting.
    # Retry only an unavailable peer, never a request or protocol mismatch.
    for attempt in range(3):
        if attempt:
            time.sleep(2)
            if cancelled():
                yield None
                return
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
            peer.settimeout(30)
            try:
                peer.connect(str(profile.SOCKET))
            except (FileNotFoundError, ConnectionRefusedError):
                if attempt < 2:
                    continue
                raise
            _, uid, _ = struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            need(uid == 0, "unexpected driver service")
            with peer.makefile("rb") as stream, ExitStack() as lease:
                try:
                    greeting = stream.readline(16)
                except ConnectionResetError:
                    greeting = b""
                if not greeting and attempt < 2:
                    continue
                need(greeting == profile.GREETING, "Twin service unavailable")
                # A timeout cannot tell us whether the worker completed a mutation.
                peer.settimeout(None)

                insert = False

                def request(op):
                    nonlocal insert
                    if op.startswith("prepare-"):
                        insert = True
                    control = None
                    line = op.encode("ascii") + b"\n"
                    try:
                        peer.sendall(line)
                        if insert and op == "grant":
                            control = lease.enter_context(receive_control(peer))
                        reply = stream.readline(64)
                    except (BrokenPipeError, EOFError) as error:
                        # The Console pipe closing means quit. A lost
                        # service connection must take the fault path.
                        raise RuntimeError("Twin service lost at " + op) from error
                    if insert and op in ("ping", "activate") and reply == b"inactive " + line:
                        return False
                    if insert and op == "ping" and re.fullmatch(rb"active [a-z0-9]{1,12}(?:,[a-z0-9]{1,12}){0,3}\n", reply):
                        return reply[7:-1].decode("ascii")
                    need(reply == b"ok " + line, "Twin service failed at " + op)
                    return control

                yield request
                return


def discover():
    try:
        return Twin(profile.discover())
    except (OSError, RuntimeError, UnicodeError):
        return None


def identity(dev):
    st = (dev / "uevent").stat()
    return dev.name, st.st_dev, st.st_ino


def initialized(dev):
    stamp = arrival(output("udevadm", "info", "--wait-for-initialization", "-q", "property", "-p", dev))
    need(stamp, "missing PCI arrival time")
    return stamp


class Twin:
    rate = profile.RATE
    endpoints = DESKTOP_ENDPOINTS

    def __init__(self, dev):
        self.dev = dev
        self.identity = identity(dev)
        self.detached = self.revoked = False
        self.daemon = None
        self.native = None
        self.generation = 0
        self.changing = None
        self.checked = None
        self.insert = None
        self.insert_key = "off"
        self.insert_lanes = 1
        self.insert_titles = ()
        self.active_title = None
        self.input_fx = None
        self.publication = None
        self.monitor_uncertain = False
        self.last_send = False
        self.last_phantom = False
        self.phantom_fault = False

    @property
    def legacy1176_active(self):
        # A stopped insert and an ordinary stereo session look identical
        # at the PCM level. Only report an outage when the user opted in.
        return None if self.insert is None else self.publication is not None

    @property
    def daw_status(self):
        if self.insert_key == "off":
            return {}
        if self.insert_key == "1176" and self.insert:
            return {"legacy1176": self.legacy1176_active}
        status = {"daw": self.active_title or self.insert_key, "active": self.publication is not None,
                  "unavailable": self.insert is None}
        if self.insert_key == "live":
            status["daw_dynamic"] = True
            if self.input_fx is not None:
                status["input_fx"] = [self.input_fx.slot(i, status["active"]) for i in range(2)]
        return status

    def advance_input(self):
        if self.input_fx is not None and self.publication is not None:
            self.input_fx.advance()

    def input_action(self, action):
        if self.input_fx is not None and self.publication is not None:
            self.input_fx.request(action)

    def present(self):
        try:
            return identity(self.dev) == self.identity
        except FileNotFoundError:
            return False

    def in_use(self):
        return any(os.path.lexists(p) for p in (profile.MOD, profile.HOLD, self.dev / "driver"))

    @property
    def phantom_uncertain(self):
        """A failed 48V confirmation can originate in another owner client."""
        if self.last_phantom or self.phantom_fault:
            return True
        proc = getattr(self, "proc", None)
        if proc is None:
            return False
        try:
            text = (proc / "mixer_state").read_text()
        except (OSError, UnicodeError):
            return False
        if any(line.startswith("phantom failure ") for line in text.splitlines()):
            return True
        try:
            _, panel, _ = decode(text)
        except ValueError:
            return False
        return bool(panel["preamp_0_48v"] or panel["preamp_1_48v"])

    def available(self):
        try:
            uid = profile.ROOT / "uid"
            protocol = profile.ROOT / "protocol"
            trusted(uid)
            trusted(protocol)
            st = profile.SOCKET.lstat()
            return (os.getuid() == os.geteuid() == st.st_uid > 0
                    and uid.read_text() == str(st.st_uid)
                    and protocol.read_text() == profile.PROTOCOL
                    and stat.S_ISSOCK(st.st_mode) and stat.S_IMODE(st.st_mode) == 0o600
                    and BRIDGE.is_file() and os.access(BRIDGE, os.X_OK))
        except (OSError, RuntimeError, UnicodeError):
            return False

    def used(self, runtime):
        self.stamp = initialized(self.dev)
        self.token = f"{BOOT.read_text().strip()} {self.dev.name} {self.stamp}\n"
        self.marker = runtime / "last-activation"
        return self.marker.exists() and self.marker.read_text() == self.token

    def claim(self):
        # The shared desktop lock serializes launches. An aborted load consumes
        # this appearance too. Only the kernel can establish a cold boot.
        need(not self.in_use() and self.present() and initialized(self.dev) == self.stamp,
             "PCI connection changed")
        need(not self.marker.exists() or self.marker.read_text() != self.token, "already attempted")
        with tempfile.NamedTemporaryFile(dir=self.marker.parent, delete=False) as pending:
            pending.write(self.token.encode())
        os.replace(pending.name, self.marker)

    def bind(self):
        need(self.present() and (self.dev / "driver").resolve(strict=True) == profile.DRIVER,
             "unexpected driver binding")
        card, = (self.dev / "sound").glob("card[0-9]*")
        need(re.fullmatch("card[0-9]+", card.name), "invalid Twin card")
        props = output("udevadm", "info", "-q", "property", "-p", card)
        for key in ("ACP_IGNORE", "PULSE_IGNORE"):
            need(profile.property_value(props, key) == "1", "missing desktop isolation")
        self.card = card.name[4:]
        self.proc = ASOUND / card.name
        self.raw, = SND.parent.glob("ua_apollo[0-9]*")
        self.nodes = (SND / f"controlC{self.card}", SND / f"pcmC{self.card}D0c", SND / f"pcmC{self.card}D0p")
        # The worker checks all three nodes and removes only its user's ACL.
        self.request("isolate")
        validation.desktop_layout((self.proc / "io_map").read_text(),
                                  insert=self.insert is not None, lanes=self.insert_lanes)
        self.generation = decode((self.proc / "mixer_state").read_text())[0]
        time.sleep(.25)
        self.idle_panel(False)

    def idle_panel(self, live, *, closing=False):
        """Check advancing readback and idle sends at both ends of a session."""
        text = (self.proc / "mixer_state").read_text()
        if closing:
            validation.control_count(text, started=self.revoked)
        validation.idle_panel(text, live)
        generation, _, _ = decode(text)
        need(generation > self.generation, "stale Twin panel")
        self.generation = generation
        self.changed = time.monotonic()

    @contextmanager
    def open(self, runtime, prefix, port, stopping, monitor):
        self.quiescing = False

        def cancelled():
            try:
                return stopping()
            except (BrokenPipeError, EOFError):
                return True

        prefix = prefix or Path("/usr")
        check_tools()
        check_runtime(prefix)
        require_desktop_runtime(runtime.parent)
        self.monitor = monitor
        self.cli = [sys.executable, "-BEs", CLI, "--host", "127.0.0.1", "--port", str(port)]
        need(not os.path.lexists(self.monitor), "monitor socket in use")
        with socket.socket() as test:
            test.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            test.bind(("127.0.0.1", port))
        with connection(cancelled) as self.request:
            if self.request is None:
                yield None
                return
            # Only a paired, explicitly provisioned service and app advertise
            # this optional profile. The ordinary audio install is unchanged.
            self.insert_key, options = insert_options()
            if self.insert_key == "off" and "live" in options:
                print("Insert host disabled by desktop-1176 preference", file=sys.stderr)
            if self.insert_key != "off" and self.insert_key in options:
                if self.insert_key == "live":
                    self.insert_lanes = live_lanes()
                self.insert_titles = (tuple(k for k in options if k not in ("live", "off"))
                                      if self.insert_key == "live" else (self.insert_key,))
                for key in self.insert_titles:
                    locator = runtime / f"{key}.active"
                    need(not os.path.lexists(locator), f"existing {key} locator at {locator}")
                self.insert = "insert-" + secrets.token_hex(12)
            self.request(f"prepare-{self.insert_key}" if self.insert else "prepare")
            if cancelled():
                yield None
                return
            self.claim()
            self.request("load")
            time.sleep(1)
            self.bind()
            # At the gates the worker checks idle PCMs, PCI config, the DSP
            # snapshot, counters, isolation and journal before any write.
            self.request("start")
            time.sleep(3)
            self.idle_panel(True)
            if cancelled():
                yield None
                time.sleep(.25)
                self.idle_panel(True, closing=True)
            else:
                entered = False
                try:
                    with self.bridge(runtime, prefix, port):
                        audio = None if cancelled() else self
                        entered = True
                        yield audio
                    self.closed()
                except Exception:
                    if not self.revoked or (self.daemon is not None and self.daemon.poll() is None):
                        raise
                    if not self.removed(wait=True):
                        if self.insert and not entered and self.present():
                            # A calibration failure precedes publication. The
                            # service verifies the idle PCMs, raw lease and
                            # healthy DSP before any cleanup command.
                            self.request("abort")
                        raise
                    self.request("detach")
                    self.detached = True
                    # The bus can disappear with the Apollo still powered.
                    # Preserve a known active or changing send, but a missing
                    # proc file alone is normal on a clean power-off.
                    self.monitor_uncertain = self.last_send
                    if not entered:
                        yield None
                    return
            self.request("stop")
            time.sleep(.5)
            self.idle_panel(False, closing=True)
            self.request("remove")

    @contextmanager
    def bridge(self, runtime, prefix, port):
        with tempfile.TemporaryDirectory(dir=runtime, prefix="pw-") as home, ExitStack() as lease:
            env = dict(PATH=SYSTEM_PATH, HOME=home, XDG_RUNTIME_DIR=home, LANG="C.UTF-8")
            # The daemon and owner use the same counter parser. The owner
            # also requires this to be the first PCM start of this probe.
            self.transport = Transport(self.card)
            need(self.transport.generation == 0, "unexpected earlier transport")
            control = self.request("grant")
            try:
                try:
                    self.native, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
                    lease.enter_context(self.native)
                    with peer, control if self.insert else nullcontext(), ExitStack() as launch:
                        env.update(OA_DESKTOP_FD=str(peer.fileno()), OA_DESKTOP_RUNTIME=str(runtime.parent))
                        inherited = (peer.fileno(),)
                        if self.insert:
                            if self.insert_key == "1176":
                                env["OA_1176_CONTROL"] = str(control.fileno())
                            else:
                                env.update(OA_INSERT_KEY=self.insert_key, OA_INSERT_CONTROL=str(control.fileno()))
                                if self.insert_key == "live":
                                    env["OA_LIVE_KEYS"] = ",".join(self.insert_titles)
                                    env["OA_LIVE_LANES"] = str(self.insert_lanes)
                            env[f"OPEN_APOLLO_{self.insert_key.upper()}_SESSION"] = self.insert
                            inherited += (control.fileno(),)
                            if (self.insert_key == "live" and self.insert_lanes == 4
                                    and "1176" in self.insert_titles and input_profile()):
                                owner, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
                                launch.enter_context(child)
                                self.input_fx = InputFx(lease.enter_context(owner))
                                env["OA_INPUT_FX_FD"] = str(child.fileno())
                                inherited += (child.fileno(),)
                        self.daemon = sp.Popen([
                            "setpriv", "--pdeathsig=TERM", "--no-new-privs", "--", sys.executable, "-Bu", DAEMON,
                            "--stereo-session", self.card, "--stereo-owner", "desktop", "--desktop-controls",
                            "--desktop-unity", "--port", str(port), "--monitor-socket", self.monitor,
                            "--stereo-pipewire-prefix", prefix,
                        ], cwd=home, env=env, stdin=sp.PIPE, start_new_session=True, pass_fds=inherited)
                    if self.input_fx is not None:
                        self.input_fx.monitor = (self.monitor, self.daemon.pid)
                    end = time.monotonic() + 8
                    while True:
                        need(self.daemon.poll() is None and time.monotonic() < end, "stereo startup failed")
                        markers = list(Path(home).glob("oa-stereo-*/ready"))
                        if markers:
                            marker, = markers
                            self.folder = marker.parent
                            self.owners = self.pcm_owners()
                            break
                        time.sleep(.05)
                finally:
                    self.request("revoke")
                    self.revoked = True
                self.check(starting=True)
                if self.insert:
                    from vst3_1176 import published_session

                    active = self.request("activate") is not False
                    try:
                        with ExitStack() as publication:
                            if active:
                                for key in self.insert_titles:
                                    publication.enter_context(published_session(
                                        runtime.parent, self.insert, os.geteuid(), key=key))
                                self.publication = publication
                            yield
                    finally:
                        self.publication = None
                        if self.input_fx is not None:
                            self.input_fx.disconnect()
                        if not self.quiescing:
                            self.request("quiesce")
                else:
                    yield
                self.check()
                need(self.pcm_owners() == self.owners, "PCM owner changed")
            finally:
                if self.daemon is not None:
                    try:
                        if self.daemon.poll() is None:
                            self.daemon.terminate()
                        code = self.daemon.wait(timeout=7)
                    finally:
                        self.daemon.stdin.close()
                        # The child has a private temporary runtime. Read its
                        # failure marker before the directory is removed.
                        self.phantom_fault = (Path(home) / PHANTOM_FAULT).is_file()
            need(code == 0 and not self.folder.exists(), "unclean stereo shutdown")

    def pcm_owners(self):
        def worker(pid, executable=BRIDGE):
            process = Path("/proc") / pid
            need((process / "exe").resolve(strict=True) == executable
                 and re.search(rf"^PPid:\s+{self.daemon.pid}$", (process / "status").read_text(), re.M),
                 "unexpected audio worker")
            return process, (process / "cmdline").read_bytes().split(b"\0")[1:]

        owners = []
        for side, arg in (("c", b"--desktop-capture"), ("p", b"--desktop-playback")):
            text = (self.proc / f"pcm0{side}/sub0/status").read_text()
            pid, = re.findall(r"^owner_pid\s*:\s*([1-9][0-9]*)$", text, re.M)
            process, args = worker(pid, insert_bridge(self.insert_key) if self.insert else BRIDGE)
            need(re.search(r"^state:\s+RUNNING$", text, re.M), "PCM not running")
            if self.insert:
                need(len(args) == 4 and args[0] == self.card.encode() and args[-1] == b""
                     and args[1] != args[2] and all(x.isdigit() and int(x) >= 3 for x in args[1:3])
                     and (not owners or owners[0] == process), "unexpected DAW insert PCM owner")
            else:
                need(args == [arg, b""], "unexpected PCM worker")
            owners.append(process)
        # The public links target internal nodes named after this PID.
        pid = (self.folder / "ready").read_text()
        need(re.fullmatch(r"[1-9][0-9]*", pid), "invalid desktop bridge PID")
        process, args = worker(pid)
        need(len(args) == 5 and args[1:3] == [b"--unity", b"--desktop"] and args[-1] == b""
             and args[0] != args[3] and all(fd.isdigit() and int(fd) >= 3 for fd in (args[0], args[3])),
             "unexpected desktop bridge")
        owners.append(process)
        return owners

    def closed(self):
        time.sleep(.25)
        # The worker owns the raw handle until it confirms DESTROY. It
        # separately checks the original refcount and then zero before STOP.
        refs = ("1", "2") if self.insert else ("0",)
        need(absent(*self.owners) and (profile.MOD / "refcnt").read_text().strip() in refs,
             "audio helpers still active")
        for side in "cp":
            need((self.proc / f"pcm0{side}/sub0/status").read_text().strip() == "closed", "PCM busy")
        need(validation.idle_periods((self.proc / "period_irq").read_text()), "no completed transport")
        self.idle_panel(True, closing=True)

    def removed(self, wait=False):
        # No register reads here. Only the worker can confirm surprise removal.
        deadline = time.monotonic() + (1 if wait else 0)
        while self.revoked:
            try:
                if (absent(self.proc, SOUND / self.proc.name, self.raw, *self.nodes) and
                        (absent(self.dev) or (absent(self.dev / "driver")
                                              and initialized(self.dev) > self.stamp))):
                    return True
            except (OSError, RuntimeError, sp.SubprocessError):
                pass
            if time.monotonic() >= deadline:
                break
            time.sleep(.05)
        return False

    def check(self, starting=False):
        # A send may have changed since the last off sample. Only fresh
        # telemetry can establish silence if the live owner disappears.
        if self.insert and self.insert_key == "live":
            self.monitor_uncertain = True
        need(self.daemon.poll() is None and (self.folder / "ready").is_file(), "lost stereo session")
        if self.checked is None or time.monotonic() - self.checked >= 3:
            need(self.present() and self.pcm_owners() == self.owners, "lost Twin or PCM owner")
            self.transport.advance()
            title = self.request("ping")
            self.active_title = None
            if isinstance(title, str):
                keys = title.split(",")
                need(self.insert_key == "live" and len(keys) <= self.insert_lanes and
                     all(k in self.insert_titles for k in keys), "unknown live insert")
                self.active_title = title
            if title is False and self.publication is not None:
                # The PCM owner dropped the insert, but stereo can continue.
                self.publication.close()
                self.publication = None
                if self.input_fx is not None:
                    self.input_fx.disconnect()
            self.checked = time.monotonic()
        text = (self.proc / "mixer_state").read_text()
        generation, panel, _ = decode(text)
        route = panel["direct_monitor"]
        self.last_phantom = bool(panel["preamp_0_48v"] or panel["preamp_1_48v"])
        # The driver reports DSP send state independently of the cached
        # mixer generation. A stale sample can raise a warning, never clear it.
        if route != "off":
            self.last_send = self.monitor_uncertain = True
        now = time.monotonic()
        need(generation > self.generation or (generation == self.generation and now - self.changed < .5),
             "stale Twin readback")
        if generation > self.generation:
            self.generation, self.changed = generation, now
        if route == "off":
            self.last_send = self.monitor_uncertain = False
        need(panel["front_panel_input"] in (0, 1) and route in (*ROUTES, "changing"), "unknown panel state")
        if route == "changing":
            self.changing = self.changing or now
            need(now - self.changing < 3, "direct monitor change stalled")
        else:
            self.changing = None
        if starting:
            need(route == "off", "unexpected startup send")
        if self.input_fx is not None:
            self.input_fx.update(panel, text, generation=generation, drive=False)
        return panel, text

    def check_links(self):
        # Desktop.check verifies the native links in the user's graph.
        # The Twin must still have idle sends before opening the audio gate.
        need(self.pcm_owners() == self.owners, "audio worker changed before activation")
        self.check(starting=True)

    @contextmanager
    def controls(self):
        permission = self.folder / LINE_PERMISSION
        closing = self.folder / "controls-closing"
        idle = self.folder / "controls-idle"
        need(absent(closing, idle), "control session already closed")
        permission.touch(mode=0o600, exist_ok=False)
        try:
            if self.input_fx is not None:
                self.input_fx.relay_paths = (permission, self.proc / "mixer_state")
            with oa_fx.serve(self.monitor.parent, self.input_fx) as endpoint:
                yield endpoint
        except BaseException:
            permission.unlink(missing_ok=True)
            raise
        finally:
            if self.input_fx is not None:
                # Close before draining panel edits so an insert still
                # queued behind a DAW client can be abandoned on quit.
                self.input_fx.disconnect()
            # A send could have been enabled between the last poll and
            # an exception in the window or desktop audio policy. The
            # idle readback below resolves this on ordinary shutdown.
            if self.insert and self.insert_key == "live":
                self.monitor_uncertain = True
        # Withdraw all app edits atomically, even for an immediate stop.
        # Wait for the daemon to finish any previously accepted operation.
        permission.rename(closing)
        deadline = time.monotonic() + 5
        while not idle.is_file():
            self.check()
            need(time.monotonic() < deadline, "panel command still in progress")
            time.sleep(.05)
        validation.control_count(self.check()[1])

    def clear_sends(self):
        """After withdrawing edits, clear each confirmed send exactly once."""
        try:
            self._clear_sends()
        except Exception as error:
            if self.insert and self.insert_key == "live" and (self.monitor_uncertain or self.quiescing):
                self.monitor_uncertain = True
                raise RuntimeError("Physical monitoring may still be on. Lower headphone and "
                                   "monitor levels on the Apollo.") from error
            raise

    def _clear_sends(self):
        panel, text = self.check()
        route = panel["direct_monitor"]
        need(route in ROUTES, "send change still in progress")
        if route != "off" and self.insert and self.insert_key == "live":
            # Stop the service from submitting another DSP transaction
            # while we clear the sends. Keep both PCM owners running.
            if self.publication is not None:
                self.publication.close()
                self.publication = None
            self.quiescing = True
            self.request("quiesce")
        count = validation.control_count(text)

        def confirm():
            old = self.generation
            while True:
                current, snapshot = self.check()
                need(current["direct_monitor"] == route
                     and validation.control_count(snapshot) == count, "panel changed during shutdown")
                if self.generation > old:
                    return
                time.sleep(.02)

        for channel in (1, 2):
            if route not in ("on", f"input{channel}"):
                continue
            deadline = time.monotonic() + 4
            while True:
                confirm()
                offer = json.loads(output(*self.cli, "get", "/devices/0/PanelControls/value"))
                need(isinstance(offer, str) and time.monotonic() < deadline, "direct controls unavailable")
                if f"direct{channel}" in grants(offer)[1]:
                    break
            need(self.present() and self.pcm_owners() == self.owners, "lost Twin or PCM owner")
            confirm()
            sp.run([*self.cli, "input", str(channel), "direct", "off", "--socket", self.monitor],
                   stdin=sp.DEVNULL, start_new_session=True, timeout=17, check=True)
            route = "input2" if route == "on" else "off"
            confirm()
