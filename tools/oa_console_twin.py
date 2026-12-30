# SPDX-License-Identifier: GPL-2.0-only
"""Desktop owner for one cold Twin MkII DUO connection."""

from contextlib import contextmanager, ExitStack, nullcontext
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

from oa_twin_mkii import DESKTOP_ENDPOINTS, grants

ROOT = Path(__file__).resolve().parents[1]
ENGINE = ROOT / "mixer-engine"
sys.path[:0] = [str(ROOT / "driver/twin-service"), str(ENGINE)]

from twin_service import profile, validation
from twin_service.profile import absent, arrival, need
from twin_service.trusted import trusted
from panel_audio import (BRIDGE, INSERT_BRIDGE, SYSTEM_PATH, Transport, classic_keys, graph_environment,
                         insert_bridge, paired_classic_keys, require_desktop_runtime, require_runtime)
from panel_control import LINE_PERMISSION, ROUTES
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
        self.pending = None
        self.active = [None, None]
        self.editable = self.installed("live-controls")
        installed = {"1176", *(key for key in profile.NEVE88 if self.editable and self.installed(key))}
        self.keys = profile.input_profiles(installed)
        self.choices = [dict(id=key, name=f"{self.names[title]} · {mode.upper()}")
                        for key in self.keys for title, mode in [key.split("-")]]
        self.editors = [None, None]
        self.source = [None, None]
        self.loaded_source = [None, None]
        self.expires = [0., 0.]
        self.control_issue = [(0., None)] * 2
        self.queued = None
        self.blocked = ["Waiting for panel"] * 2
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
        op, index, key, knob, target = self.pending
        response, seq, result = self.packet.unpack(data)
        if response != op | 0x80000000 or seq != self.sequence:
            self.peer.close()
            return
        if op in (6, 7) and result != 1:
            editor = self.editors[index]
            value = result - self.confirmed
            if op == 6 and value == target:
                editor["positions"][knob] = value
            elif op == 7 and 0 <= value <= 65536:
                editor.update(needle=value, sample=seq)
                self.expires[index] = time.monotonic() + .75
            else:
                self.peer.close()
                return
            self.pending = None
            return
        if result not in (0, 1) and not (op == 4 and result == 3):
            # Keep the outstanding target so the UI cannot claim a dry input.
            self.peer.close()
            return
        self.pending = None
        if result == 0:
            self.active[index] = key
            self.editors[index] = None
            self.control_issue[index] = (0., None)
            if key and self.editable:
                positions = ([16384, 20480, 16384, 21823, 0] if key.startswith("1176-")
                             else [16384, 16384, 16384, 16384, 0])
                self.editors[index] = dict(generation=seq, positions=positions, needle=None, sample=0)
        elif op == 7:
            self.expires[index] = 0.
        elif op == 6:
            self.queued = None
            self.control_issue[index] = (time.monotonic() + 2, "Change declined")
        else:
            self.queued = None
            message = "DSP slots full" if result == 3 else "Change declined"
            self.declined[index] = (time.monotonic() + 2, message)

    def update(self, panel, text):
        self.poll()
        route = panel["direct_monitor"]
        try:
            validation.control_count(text)
        except RuntimeError:
            reason = "Panel busy"
        else:
            reason = "Direct changing" if route not in ROUTES else None
        for index in range(2):
            self.source[index] = panel[f"preamp_{index}_micline"]
            blocked = reason
            if not blocked and ROUTES.index(route) & (1 << index):
                blocked = "Turn input monitoring off first"
            # A changed source should not trap an existing insert. The
            # owner checks these same placement rules before a board query.
            if not blocked and self.active[index] is None:
                if panel["preamp_0_link"] or panel["preamp_1_link"]:
                    blocked = "Unlink inputs first"
                elif index == 0 and panel["preamp_0_hiz"]:
                    blocked = "Hi-Z active"
            self.blocked[index] = blocked
        if self.queued and not self.pending:
            (_, action), self.queued = self.queued, None
            self.request(action)

    def slot(self, index, online):
        active = self.active[index]
        unknown = False
        state = None
        # A click accepted behind a passive meter read is already a
        # pending operation, even before the broker takes the request.
        change = self.queued[0] if self.queued else self.pending
        if self.peer.fileno() < 0 or not online:
            unknown = active is not None or (self.pending is not None and self.pending[1] == index)
            reason = "Insert state unknown" if unknown else "Input inserts unavailable"
        elif change and change[0] in (4, 5):
            reason = "Changing insert…"
            if change[1] == index:
                state = "pending"
        elif time.monotonic() < self.declined[index][0]:
            reason = self.declined[index][1]
            state = "declined"
        elif change and change[0] == 6:
            reason = "Adjusting effect…"
        else:
            reason = self.blocked[index]
        slot = dict(active=active, choices=self.choices, reason=reason)
        if unknown:
            slot["unknown"] = True
        elif state is not None:
            slot["state"] = state
        editor = self.editors[index]
        if (editor and not unknown and online and
                not (change and change[:2] == (5, index))):
            # Keep snapshots independent. Replies never rewrite a revision
            # already displayed by the viewer.
            editing = change is not None and change[:2] == (6, index)
            why = None if editing else reason
            if self.loaded_source[index] != self.source[index]:
                why = "Input source changed"
            if time.monotonic() < self.control_issue[index][0]:
                why = self.control_issue[index][1]
            slot["editor"] = dict(editor, positions=editor["positions"].copy(), pending=editing,
                                  needle=editor["needle"] if time.monotonic() < self.expires[index] else None,
                                  reason=why)
        return slot

    def request(self, action):
        control = re.fullmatch(r"input-control ([01]) ([1-9][0-9]{0,9}) (?:meter|set ([0-4]) ([0-9]{1,5}))", action)
        if control:
            self.control(action, control)
            return
        match = re.fullmatch(r"input-fx ([01]) ([a-z0-9-]+)", action)
        if not match:
            return
        index = int(match[1])
        key = None if match[2] == "off" else match[2]
        if key and key not in self.keys:
            return
        current = self.active[index]
        if self.slot(index, True)["reason"] or (key is None) == (current is None):
            return
        op = 4 if key else 5
        if self.pending:
            if self.pending[0] == 7 and not self.queued:
                self.queued = ((op, index), action)
            return
        code = self.codes[key or current]
        if key:
            self.loaded_source[index] = self.source[index]
        self.send((op, index, key, None, None), (index << 16) | code)

    def control(self, action, match):
        index = int(match[1])
        editor = self.slot(index, True).get("editor")
        if not editor or editor["generation"] != int(match[2]):
            return
        key = self.active[index]
        ln = key.startswith("1176-")
        meter = match[3] is None
        if meter and (self.pending or not ln):
            return
        if not (self.installed("live-controls") and self.installed(key.split("-")[0])):
            self.expires[index] = 0.
            if not meter:
                self.control_issue[index] = (float("inf"), "Controls unavailable")
            return
        if meter:
            op, knob, target = 7, 0, 0
        else:
            knob, target = int(match[3]), int(match[4])
            if knob == 4:
                if target > (4 if ln else 1):
                    return
            elif target > 32768 or (target % (64 if ln else 256) and
                                    not (ln and knob == 3 and target == 21823)):
                return
            elif ln and knob == 3 and target == 21824:
                return  # The factory position represents this cell.
            if editor["reason"] or self.queued:
                return
            if self.pending:
                # Never replace a different gesture behind a meter read.
                if self.pending[0] == 7 or self.pending[:4] == (6, index, key, knob):
                    self.queued = ((6, index), action)
                return
            if editor["positions"][knob] == target:
                return
            op = 6
        self.send((op, index, key, knob, target),
                  self.codes[key] << 20 | index << 19 | knob << 16 | target)

    def send(self, operation, value):
        if self.sequence == 0xffffffff:
            self.peer.close()
            return
        if not input_profile():
            if operation[0] == 7:
                self.expires[operation[1]] = 0.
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
    paired = paired_classic_keys()
    keys = ("1176", *(key for key in classic_keys() if key not in paired or lanes == 4))
    if (ENGINE / "vst3_1176.py").is_file():
        for key in keys:
            if ((live and key == "reve") or (lanes > 1 and key == "bx20")
                    or (key in profile.NEVE88 and lanes != 4)):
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
                (key for key in keys[1:] if raw == (key + "\n").encode()), "off")
    if live:
        if "1176" not in options:
            return ("off" if selected == "off" else "live"), ["off"]
        options.append("live")
        # A saved Off stays off. The DAW chooses among installed titles.
        if selected != "off":
            selected = "live"
    return selected, options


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
                            self.input_fx.peer.close()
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
            self.checked = time.monotonic()
        text = (self.proc / "mixer_state").read_text()
        generation, panel, _ = decode(text)
        route = panel["direct_monitor"]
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
            self.input_fx.update(panel, text)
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
            yield
        except BaseException:
            permission.unlink(missing_ok=True)
            raise
        finally:
            if self.input_fx is not None:
                # Close before draining panel edits so an insert still
                # queued behind a DAW client can be abandoned on quit.
                self.input_fx.peer.close()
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
