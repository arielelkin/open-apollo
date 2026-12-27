# SPDX-License-Identifier: GPL-2.0-only
"""Desktop owner for one cold Twin MkII DUO connection."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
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
from panel_audio import BRIDGE, SYSTEM_PATH, Transport, graph_environment, policy_version, require_async_runtime
from panel_control import LINE_PERMISSION, LINE_PAIR, ROUTES, connections, effects
from panel_readback import ASOUND, SOUND, decode

DAEMON = ENGINE / "ua_mixer_daemon.py"
CLI = ROOT / "tools/oa-daemon-client.py"
BOOT = Path("/proc/sys/kernel/random/boot_id")
SND = Path("/dev/snd")


def output(*args, env=None):
    return sp.check_output(args, timeout=3, stdin=sp.DEVNULL, start_new_session=True,
                           text=True, env=env or {"PATH": SYSTEM_PATH, "LANG": "C"})


def check_runtime(prefix):
    # Fail before consuming a cold start. The daemon checks the actual
    # private server and the asynchronous endpoints again after launch.
    server, env = graph_environment(prefix, {"PATH": SYSTEM_PATH, "LANG": "C"})
    version = output(server, "--version", env=env)
    require_async_runtime(re.findall(r"^Linked with libpipewire (.*)$", version, re.M))
    policy_version(output("wireplumber", "--version"))


def check_tools():
    for name in ("pw-dump", "pw-cli", "pw-link", "pw-metadata", "wireplumber", "setpriv", "udevadm"):
        need(shutil.which(name, path=SYSTEM_PATH), f"missing {name}")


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
            with peer.makefile("rb") as stream:
                try:
                    greeting = stream.readline(16)
                except ConnectionResetError:
                    greeting = b""
                if not greeting and attempt < 2:
                    continue
                need(greeting == profile.GREETING, "Twin service unavailable")
                # A timeout cannot tell us whether the worker completed a mutation.
                peer.settimeout(None)

                def request(op):
                    line = op.encode("ascii") + b"\n"
                    peer.sendall(line)
                    need(stream.readline(24) == b"ok " + line, "Twin service failed at " + op)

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


def line_pair(panel):
    return (connections(panel) == LINE_PAIR and not panel["altmon_selection"]
            and not panel["preamp_0_hiz"] and not any(panel[f"preamp_{n}_48v"] for n in (0, 1)))


def shutdown_issue(panel):
    if panel["direct_monitor"] == "changing":
        return "monitor_focus"
    if not panel["monitor_mute"]:
        return "monitor_live"
    if panel["talkback_active"]:
        return "monitor_talkback"
    # Clearing a send is the only shutdown operation requiring parked controls.
    if panel["direct_monitor"] == "off":
        return None
    # A physical gain above the command ceiling is valid for audio.
    if not line_pair(panel) or any(panel[f"preamp_{n}_gain"] > 47 for n in (0, 1)):
        return "monitor_inputs"
    if panel["monitor_level_raw"]:
        return "monitor_level"
    if effects(panel):
        return "monitor_effects"
    return None


class Twin:
    rate = profile.RATE
    endpoints = DESKTOP_ENDPOINTS

    def __init__(self, dev):
        self.dev = dev
        self.identity = identity(dev)
        self.detached = self.revoked = False
        self.daemon = None
        self.generation = 0
        self.changing = None
        self.checked = None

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
        validation.desktop_layout((self.proc / "io_map").read_text())
        self.generation = decode((self.proc / "mixer_state").read_text())[0]
        time.sleep(.25)
        self.parked(False)

    def parked(self, live):
        text = (self.proc / "mixer_state").read_text()
        validation.parked(text, live)
        generation, panel, _ = decode(text)
        need(generation > self.generation and line_pair(panel), "stale or unsafe Twin panel")
        self.generation = generation
        self.changed = time.monotonic()

    @contextmanager
    def open(self, runtime, prefix, port, stopping, monitor):
        def cancelled():
            # A lost window before publication is also a cancellation. Once
            # published it cannot stand in for a power-off confirmation.
            try:
                return stopping()
            except (BrokenPipeError, EOFError):
                return True

        prefix = prefix or Path("/usr")
        check_tools()
        check_runtime(prefix)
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
            self.request("prepare")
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
            self.parked(True)
            if cancelled():
                yield None
                time.sleep(.25)
                self.quiet(True)
            else:
                entered = False
                try:
                    with self.bridge(runtime, prefix, port):
                        audio = None if cancelled() else self
                        entered = True
                        yield audio
                    self.closed()
                except Exception:
                    if not (self.revoked and (self.daemon is None or self.daemon.poll() is not None)
                            and self.removed(wait=True)):
                        raise
                    self.request("detach")
                    self.detached = True
                    if not entered:
                        yield None
                    return
            self.request("stop")
            time.sleep(.5)
            self.quiet(False)
            self.request("remove")

    @contextmanager
    def bridge(self, runtime, prefix, port):
        with tempfile.TemporaryDirectory(dir=runtime, prefix="pw-") as home:
            env = dict(PATH=SYSTEM_PATH, HOME=home, XDG_RUNTIME_DIR=home, LANG="C.UTF-8")
            # The daemon and owner use the same counter parser. The owner
            # also requires this to be the first PCM start of this probe.
            self.transport = Transport(self.card)
            need(self.transport.generation == 0, "unexpected earlier transport")
            self.request("grant")
            try:
                try:
                    self.daemon = sp.Popen([
                        "setpriv", "--pdeathsig=TERM", "--no-new-privs", "--", sys.executable, "-Bu", DAEMON,
                        "--stereo-session", self.card, "--stereo-owner", "desktop", "--desktop-controls",
                        "--port", str(port), "--monitor-socket", self.monitor,
                        "--stereo-pipewire-prefix", prefix,
                    ], cwd=home, env=env, stdin=sp.PIPE, start_new_session=True)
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
        owners = []
        for side, role in (("c", b"--capture"), ("p", b"--playback")):
            text = (self.proc / f"pcm0{side}/sub0/status").read_text()
            pid, = re.findall(r"^owner_pid\s*:\s*([1-9][0-9]*)$", text, re.M)
            process = Path("/proc") / pid
            need(re.search(r"^state:\s+RUNNING$", text, re.M)
                 and (process / "exe").resolve(strict=True) == BRIDGE
                 and re.search(rf"^PPid:\s+{self.daemon.pid}$", (process / "status").read_text(), re.M)
                 and (process / "cmdline").read_bytes().split(b"\0")[1:] == [role, b""],
                 "unexpected PCM worker")
            owners.append(process)
        return owners

    def closed(self):
        time.sleep(.25)
        need(absent(*self.owners) and (profile.MOD / "refcnt").read_text().strip() == "0",
             "audio helpers still active")
        for side in "cp":
            need((self.proc / f"pcm0{side}/sub0/status").read_text().strip() == "closed", "PCM busy")
        need(validation.idle_periods((self.proc / "period_irq").read_text()), "no completed transport")
        self.quiet(True)

    def quiet(self, live):
        """Check advancing cached readback before either shutdown request."""
        text = (self.proc / "mixer_state").read_text()
        validation.control_count(text, started=self.revoked)
        validation.quiet_for_shutdown(text, live)
        generation, _, _ = decode(text)
        need(generation > self.generation, "stale Twin at shutdown")
        self.generation = generation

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
        need(self.daemon.poll() is None and (self.folder / "ready").is_file(), "lost stereo session")
        if self.checked is None or time.monotonic() - self.checked >= 3:
            need(self.present() and self.pcm_owners() == self.owners, "lost Twin or PCM owner")
            self.transport.advance()
            self.request("ping")
            self.checked = time.monotonic()
        text = (self.proc / "mixer_state").read_text()
        generation, panel, _ = decode(text)
        now = time.monotonic()
        need(generation > self.generation or (generation == self.generation and now - self.changed < .5),
             "stale Twin readback")
        if generation > self.generation:
            self.generation, self.changed = generation, now
        route = panel["direct_monitor"]
        need(panel["front_panel_input"] in (0, 1) and route in (*ROUTES, "changing"), "unknown panel state")
        if route == "changing":
            self.changing = self.changing or now
            need(now - self.changing < 3, "direct monitor change stalled")
        else:
            self.changing = None
        if starting or self.changing is not None:
            need(panel["monitor_mute"] and not panel["monitor_level_raw"] and not effects(panel),
                 "mute MON at minimum with DIM and MONO off")
        if starting:
            need(route == "off" and line_pair(panel) and not panel["talkback_active"],
                 "unexpected startup settings")
        return panel, text

    def check_links(self):
        env = dict(PATH=SYSTEM_PATH, HOME=str(self.folder), XDG_RUNTIME_DIR=str(self.folder),
                   PIPEWIRE_RUNTIME_DIR=str(self.folder), PIPEWIRE_REMOTE="pipewire-0")
        graph = json.loads(output("pw-dump", env=env))
        props = {o["id"]: o["info"]["props"] for o in graph if o["type"].endswith((":Node", ":Port"))}
        pairs = []
        for obj in graph:
            if obj["type"].endswith(":Link"):
                pair = []
                for side in ("output", "input"):
                    node = props[obj["info"][side + "-node-id"]]
                    port = props[obj["info"][side + "-port-id"]]
                    need(node.get("node.async") is True, "synchronous desktop endpoint")
                    pair.append((node["node.name"], port["port.name"]))
                pairs.append(tuple(pair))
        expected = []
        for channel in ("FL", "FR"):
            expected.append(((self.endpoints["source"][1], "capture_" + channel), ("PipeWire", "input_" + channel)))
            expected.append((("PipeWire", "output_" + channel), (self.endpoints["sink"][1], "playback_" + channel)))
        need(sorted(pairs) == sorted(expected), "unexpected desktop route")
        # The bridge verified the parked panel before publication. A
        # subsequent physical adjustment does not invalidate these links.
        panel, _ = self.check()
        need(panel["direct_monitor"] == "off", "unexpected startup send")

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
        # Withdraw all app edits atomically, even for an immediate stop.
        # Wait for the daemon to finish any previously accepted operation.
        permission.rename(closing)
        deadline = time.monotonic() + 5
        while not idle.is_file():
            self.check()
            need(time.monotonic() < deadline, "panel command still in progress")
            time.sleep(.05)
        validation.control_count(self.check()[1])

    def shutdown_issue(self):
        return shutdown_issue(self.check()[0])

    def clear_sends(self):
        """After power confirmation clear each confirmed send once, through the local owner."""
        panel, text = self.check()
        need(shutdown_issue(panel) is None, "unsafe shutdown")
        route = panel["direct_monitor"]
        count = validation.control_count(text)

        def confirm():
            old = self.generation
            while True:
                current, snapshot = self.check()
                need(current["direct_monitor"] == route and shutdown_issue(current) is None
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
