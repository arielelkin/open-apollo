# SPDX-License-Identifier: GPL-2.0-only
"""A foreground, private stereo session for an already prepared MkII DUO."""
import asyncio
from contextlib import ExitStack
import errno
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import select
import shlex
import shutil
import socket
import stat
import struct
import subprocess
import tempfile
import time

from pipewire_dump import label_stereo_ports

SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
BRIDGE = Path(__file__).resolve().parent / "audio" / "oa-pw-duplex"
INSERT_BRIDGE = BRIDGE.with_name("oa-1176-desktop")
DESKTOP_FRAMES = 256  # pcm.h, verified against the negotiated ALSA parameters


@lru_cache(maxsize=1)
def classic_catalog():
    path = Path(__file__).resolve().parents[1] / "vst3" / "classics.json"
    try:
        catalog = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    return {key: title for key, title in catalog.items() if re.fullmatch("[a-z0-9]{1,12}", key)}


# Keep the offline classes for rehearsal and recognizing saved preferences.
# Never offer them to the desktop worker, including after a package rollback.
OFFLINE_INSERTS = frozenset((
    "reve", "bx20", "bx20st", "pchannel",
    "pchannelst", "pdelayst", "pdelaylst", "preflectst",
))
# Only the live DAW path can opt in. Console's physical input catalog
# and fixed helpers keep the ordinary set even with diagnostic markers.
PRECISION_MONO = frozenset(("pdelay", "pdelayl", "preflect"))


def precision_daw_enabled(root):
    # The original diagnostic family marker alone also exists on older services.
    return all((root / marker).is_file() for marker in ("desktop-precision", "desktop-precision-daw-v2"))


def classic_keys(*, precision=False):
    excluded = OFFLINE_INSERTS if precision else OFFLINE_INSERTS | PRECISION_MONO
    return tuple(key for key in classic_catalog() if key not in excluded)


def four_lane_keys():
    return {key for key, title in classic_catalog().items() if title.get("channels") == 2 or title.get("live_only")}


def insert_bridge(key):
    if key == "1176":
        return INSERT_BRIDGE
    require(key == "live" or key in classic_keys(), "unknown DAW insert")
    return INSERT_BRIDGE.with_name(f"oa-{key}-desktop")


def alsa_config(card_id):
    if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,14}", card_id):
        raise ValueError("expected an ALSA card ID")
    return "".join(f'pcm.oa_{side} {{ type hw card "{card_id}" device 0 }}\n'
                   for side in ("input", "output"))


SERVER = """
context.properties = {
    core.daemon = true
    core.name = pipewire-0
    default.clock.rate = 48000
    default.clock.quantum = 2048
    default.clock.min-quantum = 2048
    default.clock.max-quantum = 2048
}
context.spa-libs = {
    audio.convert.* = audioconvert/libspa-audioconvert
    support.* = support/libspa-support
}
context.modules = [
    { name = libpipewire-module-protocol-native }
    { name = libpipewire-module-protocol-pulse args = {
        server.address = [ "unix:native" ]
        server.dbus-name = ""
        pulse.min.req = 2048/48000
        pulse.default.req = 2048/48000
        pulse.min.quantum = 2048/48000
    } }
    { name = libpipewire-module-metadata }
    { name = libpipewire-module-spa-node-factory }
    { name = libpipewire-module-client-node }
    { name = libpipewire-module-access }
    { name = libpipewire-module-adapter }
    { name = libpipewire-module-link-factory }
    { name = libpipewire-module-session-manager }
]
context.objects = [
    %s
    { factory = spa-node-factory args = {
        factory.name = support.node.driver
        node.name = Dummy-Driver
        priority.driver = 20000
    } }
]
"""


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def validate_panel(state, initial=False, *, h5=False, desktop=False, controls=None):
    direct = state.get("direct_monitor")
    parked = state["monitor_mute"] and state["monitor_level_raw"] == 0
    if controls and not initial:
        require(not controls.invalid, "unconfirmed panel change, check hardware before disconnecting")
        require(controls.accepts_route(direct, parked), "unexpected direct monitoring change")
        require(controls.accepts_effects(state), "unexpected monitor effect change")
    else:
        require(direct == "off" or (h5 and not initial and
                (direct in ("on", "input1", "input2") or (direct == "changing" and parked))),
                "unexpected direct monitoring state")
    if desktop and not h5 and controls and not controls.bench and (not initial or controls.desktop3):
        # Mode 3 preserves the decoded panel settings even at startup.
        # The daemon and kernel validate writes independently.
        require(0 <= state["monitor_level_raw"] <= 192 and 0 <= state["hp1_level_raw"] <= 192,
                "invalid output level")
        return
    for i in range(2):
        k = f"preamp_{i}_"
        require(not state[k + "48v"], "select both rear LINE inputs with stored phantom and LINK off")
    if controls and h5 and not initial:
        require(controls.accepts_inputs(state), "unexpected input source or link change")
    else:
        require(all(state[f"preamp_{i}_micline"] and not state[f"preamp_{i}_link"]
                    for i in range(2)),
                "select both rear LINE inputs with stored phantom and LINK off")
    require(not any(state[k] for k in ("preamp_0_hiz", "altmon_selection", "talkback_active")),
            "unexpected routing")
    if initial or not controls:
        require(not state["monitor_dim"] and not state["monitor_mono"],
                "unexpected DIM or MONO")
    require(state["monitor_level_raw"] <= 148, "monitor exceeds the checked range")
    if initial:
        require(parked, "start muted at minimum")


def require_fresh(source):
    # A busy observer can miss the poll that would report a stalled panel.
    # Refuse the next launch or heartbeat even if that poll has not run yet.
    require(0 <= time.monotonic() - source.last <= 1, "stale panel readback")


def device_config(observer, card, h5=False, controls=None):
    from panel_readback import ASOUND, PARAMETER
    require(os.geteuid() != 0, "run the stereo session as your desktop user")
    require(observer.source.binding() == observer.source.identity, "panel device changed")
    # Earlier read-only drivers have no mkii_controls parameter.
    desktop3 = controls is not None and controls.desktop3
    if desktop3:
        require(not h5, "unexpected desktop controls on the bench")
        modes = ("3",)
    elif controls is None:
        modes = ("0",) if h5 else ("0", "1")
    else:
        modes = ("2",) if h5 else ("1",)
    try:
        mode = PARAMETER.with_name("mkii_controls").read_text().strip()
    except FileNotFoundError:
        mode = "0"
    # A recording client can keep the panel read-only on a desktop driver.
    # Never infer permission to open a control handle from the module mode.
    require(mode in modes, f"need mkii_controls={' or '.join(modes)} for this session")
    supervised = h5 and controls is None
    for option, expected in (("mkii_duplex", "Y"), ("mkii_monitor_test", "Y" if supervised else "N"),
                             ("pcm_live_start", "Y")):
        require(PARAMETER.with_name(option).read_text().strip() == expected,
                f"need {option}={expected} on a prepared MkII DUO")
    proc = ASOUND / f"card{card}"
    require(observer.source.path == proc / "mixer_state", "wrong panel card")
    fields = (proc / "io_map").read_text().splitlines()
    for line in ("model\t\tApollo Twin MkII (device type 0x92)", "rate\t\t48000 Hz",
                 "record: 16 ALSA channels, DMA frame 34 slots, S/PDIF mode",
                 "playback: 10 ALSA channels, DMA frame 46 slots, S/PDIF mode"):
        require(fields.count(line) == 1, "unexpected MkII channel map")
    for header, first, second in (
        ("record:", "0x0001  MIC/LINE/HIZ 1", "0x0002  MIC/LINE/HIZ 2"),
        ("playback:", "0x0901  MON L", "0x0902  MON R"),
    ):
        rows = [i for i, line in enumerate(fields) if line.startswith(header)]
        require(len(rows) == 1 and fields[rows[0]+1:rows[0]+3] ==
                ["  ch  0  slot  0  " + first, "  ch  1  slot  1  " + second],
                "unexpected stereo channel mapping")
    # PCM open checks both live input strips and every mapped slot in the
    # driver. Do not query dsp_state here, which would read DSP registers.
    card_id = (proc / "id").read_text().strip()
    config = alsa_config(card_id)
    require((ASOUND / card_id).resolve(strict=True) == proc, "changed ALSA card ID")
    require_access(card, proc)
    require_fresh(observer.source)
    validate_panel(observer.last_panel, initial=True, desktop=desktop3, controls=controls if desktop3 else None)
    if desktop3:
        # Only a managed live session and an explicit, immutable module
        # capability may expose the existing physical monitor controls.
        controls.live_direct = False
        if getattr(controls, "insert_key", None) == "live":
            try:
                controls.live_direct = PARAMETER.with_name("mkii_live_direct").read_bytes() in (b"Y", b"Y\n")
            except OSError:
                pass
        # Older mode 3 drivers may omit newer opt-ins. An unreadable flag
        # must never downgrade a guarded PAD to legacy independent PAD.
        flags = {}
        for option in ("source_switch", "mic_controls", "mic_gain", "preamp_edits"):
            try:
                data = PARAMETER.with_name("mkii_" + option).read_bytes()
            except FileNotFoundError:
                setattr(controls, option, False)
                continue
            except OSError:
                data = b""
            flags[option] = {b"Y": True, b"N": False}.get(data.removesuffix(b"\n"))
            setattr(controls, option, flags[option] is True)
        combined = controls.preamp_edits and controls.source_switch and controls.mic_controls
        # A driver advertising PREAMP relay selection is never a legacy
        # standalone PAD owner, even if a parameter is missing.
        if (None in flags.values() or (controls.preamp_edits and len(flags) != 4)
                or observer.last_panel.get("relay_invalid")
                or ((observer.last_panel.get("relay_preamp_focus")
                     or observer.last_panel.get("relay_parked_pair")) and not combined)):
            controls.source_switch = controls.mic_controls = False
        elif combined:
            # A converted session has two rate acknowledgments even when
            # the lock never dropped. This file contains cached state only.
            # Withhold the relays on ambiguous evidence, never the audio.
            try:
                acks = [line for line in (proc / "clock").read_bytes().splitlines()
                        if line.startswith(b"rate acks to the DSPs")]
            except OSError:
                acks = []
            if controls.mic_gain or acks != [b"rate acks to the DSPs (rate_ack_real=1): 1, last 48000 Hz"]:
                controls.source_switch = controls.mic_controls = False
    return config


def require_access(card, proc):
    from panel_readback import SOUND
    for name in (f"controlC{card}", f"pcmC{card}D0p", f"pcmC{card}D0c"):
        node = Path("/dev/snd") / name
        info = node.lstat()
        require(stat.S_ISCHR(info.st_mode) and os.major(info.st_rdev) == 116 and
                os.access(node, os.R_OK | os.W_OK), "missing authorized access to " + name)
        require((SOUND / f"card{card}" / name / "dev").read_text().strip() ==
                f"116:{os.minor(info.st_rdev)}", "wrong ALSA device for " + name)
    for side in "pc":
        require((proc / f"pcm0{side}" / "sub0/status").read_text().strip() == "closed",
                "a PCM is already open")


def require_running(card, players, period=2048):
    """ALSA may negotiate a different format, period or buffer than requested."""
    from panel_readback import ASOUND
    for side, channels in (("p", 10), ("c", 16)):
        sub = ASOUND / f"card{card}" / f"pcm0{side}" / "sub0"
        status = (sub / "status").read_text()
        require(re.search(r"^state:\s+RUNNING$", status, re.M) and
                re.search(rf"^owner_pid\s*:\s*{players[side].pid}$", status, re.M),
                "unexpected PCM owner or state")
        params = (sub / "hw_params").read_text().splitlines()
        for key, expected in (("access", "RW_INTERLEAVED"), ("format", "S32_LE"),
                              ("channels", str(channels)), ("rate", "48000 (48000/1)"),
                              ("period_size", str(period)), ("buffer_size", "8192")):
            require([v for v in params if v.startswith(key + ":")] == [key + ": " + expected],
                    f"unexpected {key} on pcm0{side}")


class Transport:
    """Track one duplex start using cached driver counters, without register reads."""

    def __init__(self, card):
        from panel_readback import ASOUND
        self.path = ASOUND / f"card{card}" / "period_irq"
        self.generation, self.periods = self.read(False)

    def read(self, running):
        rows = [line.split() for line in self.path.read_text().splitlines()]
        require(all(len(row) == 2 for row in rows), "malformed transport counters")
        counters = dict(rows)
        require(len(counters) == len(rows), "duplicate transport counter")
        owner = "hrtimer" if running else "idle"
        for key, value in (("transport", str(int(running))), ("period_irq", "0"),
                           ("owner_rec", owner), ("owner_play", owner), ("rate", "48000"),
                           ("buffer_frames", "8192"), ("fallbacks", "0"), ("irq_dead", "0"),
                           ("stops", "0")):
            require(counters.get(key) == value, f"unexpected transport status for {key}")
        values = []
        for key in ("transport_gen", "elapsed_hrtimer_rec", "elapsed_hrtimer_play"):
            field = counters.get(key, "")
            require(field.isdecimal(), f"missing or invalid {key}")
            values.append(int(field))
        return values[0], values[1:]

    def advance(self):
        generation, periods = self.read(True)
        require(generation == self.generation + 1, "duplex transport restarted")
        require(all(x > y for x, y in zip(periods, self.periods)), "stalled PCM period counter")
        self.periods = periods


def boottime():
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


# WirePlumber 0.5 normally restores volume and target state. A private graph
# must start clean, and must never inherit the desktop device monitors.
POLICY = """
wireplumber.profiles = {
    oa-policy = {
        inherits = [ policy ]
        hardware.audio = disabled
        hardware.bluetooth = disabled
        hardware.video-capture = disabled
        hooks.stream.state = disabled
    }
}
"""


def policy_version(version):
    match = re.search(r"^Compiled with libwireplumber (0\.[45])\.(\d+)\n"
                      r"Linked with libwireplumber \1\.(\d+)$", version, re.M)
    # 0.5.6 introduced both the policy profile and profile inheritance.
    require(match and (match[1] == "0.4" or min(int(match[2]), int(match[3])) >= 6),
            "need WirePlumber 0.4.x or 0.5.x from 0.5.6 with matching libraries")
    return match.group(1)


def policy_dir(search_path):
    # Derive the packaged data directory from the supervised binary, never
    # from the desktop's PATH or WirePlumber configuration overrides.
    executable = shutil.which("wireplumber", path=search_path)
    require(executable, "need WirePlumber")
    return Path(executable).resolve().parents[1] / "share/wireplumber"


def require_runtime(versions, minimum):
    version = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", versions[0]) if len(versions) == 1 else None
    require(version and tuple(map(int, version.groups())) >= minimum,
            "need PipeWire " + ".".join(map(str, minimum)) + " or newer")


def require_async_endpoints(snapshot):
    """An old runtime can accept the config but silently use synchronous nodes."""
    graph = json.loads(snapshot)
    require_runtime([obj["info"].get("version", "") for obj in graph
                     if obj["type"].endswith(":Core")], (1, 4, 9))
    nodes = [obj["info"]["props"] for obj in graph
             if obj["type"].endswith(":Node")]
    for name in ("oa_monitor", "oa_line"):
        require([node.get("node.async") for node in nodes if node.get("node.name") == name]
                == [True], f"expected asynchronous {name} in the private graph")


def graph_environment(prefix, env):
    """Keep a private PipeWire runtime local to the server and graph client."""
    if prefix is None:
        return "pipewire", env
    require(prefix.is_absolute(), "use an absolute PipeWire prefix")
    root = prefix.resolve(strict=True)
    binary = root / "bin/pipewire"
    require(binary.is_file() and os.access(binary, os.X_OK), "missing PipeWire executable")
    # Accept both a local Meson install and distro lib64 or multiarch layouts.
    libs = {p.parent.resolve() for glob in ("lib*/libpipewire-0.3.so.0",
                                           "lib/*/libpipewire-0.3.so.0")
            for p in root.glob(glob) if p.is_file()}
    require(len(libs) == 1, "need one matching libpipewire in the private prefix")
    lib, = libs
    require(not any(c in str(lib) for c in ":;$"), "invalid PipeWire library path")
    modules, spa = lib / "pipewire-0.3", lib / "spa-0.2"
    require((modules / "libpipewire-module-protocol-native.so").is_file()
            and (spa / "support/libspa-support.so").is_file(), "missing PipeWire modules or SPA")
    return binary, dict(env, LD_LIBRARY_PATH=str(lib), PIPEWIRE_MODULE_DIR=str(modules),
                        SPA_PLUGIN_DIR=str(spa))


class Supervisor:
    """Own only our private processes. Never reopen or recover the PCMs."""

    def __init__(self, folder, check, *, unity=False, desktop=None):
        self.folder, self.check = folder, check
        self.desktop = desktop
        # The graph and the final PCM validator must use the same gain.
        self.playback_args = ("--unity",) if unity else ()
        bus = f"unix:path={folder}/bus"
        self.env = dict(PATH=SYSTEM_PATH, HOME=str(folder), XDG_RUNTIME_DIR=str(folder),
                        PIPEWIRE_RUNTIME_DIR=str(folder), PIPEWIRE_REMOTE="pipewire-0",
                        DBUS_SYSTEM_BUS_ADDRESS=bus, DBUS_SESSION_BUS_ADDRESS=bus,
                        PULSE_CLIENTCONFIG=str(folder / "client.conf"),
                        PULSE_RUNTIME_PATH=str(folder / "pulse"),
                        PULSE_SERVER=f"unix:{folder}/pulse/native",
                        ALSA_CONFIG_PATH=str(folder / "no-alsa.conf"))
        self.jobs = []
        self.graph_env = self.env
        self.channel = None
        self.progress = self.stamp = 0
        self.periods = -1
        self.connected = False
        self.insert_status = None
        self.insert_worker = None

    def launch(self, *args, env=None, stdin=subprocess.DEVNULL, stdout=None, pass_fds=()):
        self.check()
        p = subprocess.Popen(["setpriv", "--pdeathsig=TERM", "--no-new-privs", "--", *args],
                             env=env or self.env, cwd=self.folder, stdin=stdin, stdout=stdout,
                             start_new_session=True, pass_fds=pass_fds)
        self.jobs.append(p)
        return p

    def stop(self):
        insert_error = None
        if self.insert_status is not None:
            # Keep the stereo bridge (both ends of the pull protocol) alive
            # until the owner has dropped playback and capture in order.
            try:
                self.insert_status.sendall(b"S")
                if self.insert_worker.wait(timeout=2) != 0:
                    insert_error = "DAW insert audio owner failed"
            except (OSError, subprocess.TimeoutExpired) as error:
                insert_error = f"DAW insert audio owner lost: {error}"
            finally:
                self.insert_status.close()
        # Revoke the bridge first. A blocked PCM must never prevent the
        # other processes from receiving their own stop signals.
        if self.channel is not None:
            self.channel.close()
        pending = list(reversed(self.jobs))
        for action in ("terminate", "kill"):
            for p in pending:
                try:
                    getattr(p, action)()
                except OSError:
                    pass  # Only an observed exit counts as successful cleanup.
            until = time.monotonic() + 1
            while True:
                pending = [p for p in pending if p.poll() is None]
                if not pending or time.monotonic() >= until:
                    break
                time.sleep(.01)
            if not pending:
                require(insert_error is None, insert_error)
                return
        raise ValueError(f"children still present {[p.pid for p in pending]}. "
                         "PCM may be open. Do not stop strips or unload the driver")

    def heartbeat(self):
        if not self.connected:
            try:
                hello = self.channel.recv(5)
            except BlockingIOError:
                return
            require(hello == (b"OAU1" if self.playback_args else b"OA01"), "wrong bridge handshake")
            self.connected = True
        self.channel.sendall(struct.pack("=Q", boottime() + 700_000_000))
        while True:
            try:
                reply = self.channel.recv(17)
            except BlockingIOError:
                break
            require(len(reply) == 16, "lost stereo bridge")
            stamp, periods = struct.unpack("=QQ", reply)
            require(self.stamp < stamp <= boottime() and periods >= self.periods,
                    "invalid bridge status")
            if periods > self.periods:
                self.progress = stamp
            self.periods, self.stamp = periods, stamp
        if self.stamp:
            require(boottime() - self.stamp < 600_000_000, "stale bridge status")
        if self.periods > 0:
            require(boottime() - self.progress < 500_000_000, "stalled playback")

    async def tick(self):
        await asyncio.sleep(.075)
        self.check()
        for p in self.jobs:
            role = p.args[5] if p.args[4] == BRIDGE and p.args[5].startswith("--") else p.args[4]
            require(p.poll() is None, f"{role} exited during the session")
        if self.channel is not None:
            self.heartbeat()

    async def wait(self, test, what, timeout=6):
        end = time.monotonic() + timeout
        while not test():
            require(time.monotonic() < end, what + " timed out")
            await self.tick()

    async def command(self, *args):
        with tempfile.TemporaryFile(dir=self.folder) as buf:
            p = self.launch(*args, stdout=buf)
            self.jobs.remove(p)
            try:
                await self.wait(lambda: p.poll() is not None, args[0], timeout=3)
                require(p.returncode == 0, f"{args[0]} failed")
                buf.seek(0)
                return buf.read().decode()
            finally:
                if p.poll() is None:
                    self.jobs.append(p)

    async def prepare(self, pipewire_prefix=None):
        executable, self.graph_env = graph_environment(pipewire_prefix, self.env)
        path = self.folder
        if self.desktop is not None:
            runtime, _ = self.desktop
            require(self.playback_args and pipewire_prefix is not None and runtime.is_absolute()
                    and (runtime / "pipewire-0").is_socket(), "need the local desktop runtime")
            self.graph_env["PIPEWIRE_RUNTIME_DIR"] = str(runtime)
            # PipeWire 1.0 uses a separate real-time client profile. Later
            # versions request this for ordinary clients as well.
            if (pipewire_prefix / "share/pipewire/client-rt.conf").is_file():
                self.graph_env["PIPEWIRE_CONFIG_NAME"] = "client-rt.conf"
            return
        if pipewire_prefix is not None:
            (path / "graph-libdir").write_text(self.graph_env["LD_LIBRARY_PATH"])
        (path / "client.conf").write_text("autospawn = no\n")
        (path / "no-alsa.conf").touch()
        vendor = policy_dir(self.env["PATH"])
        version = policy_version(await self.command("wireplumber", "--version"))
        self.env["WIREPLUMBER_DATA_DIR"] = str(vendor)
        if version == "0.4":
            require((vendor / "policy.conf").is_file(), "missing WirePlumber policy.conf")
            self.env["WIREPLUMBER_CONFIG_DIR"] = str(vendor)
            args = ("-c", "policy.conf")
            metadata = "{ factory = metadata args = { metadata.name = default } }"
        else:
            # Load only the packaged base file and our own policy fragment.
            # 0.5 creates and populates default metadata itself.
            config = vendor / "wireplumber.conf"
            require(config.is_file(), "missing WirePlumber wireplumber.conf")
            (path / config.name).symlink_to(config)
            extra = path / "wireplumber.conf.d"
            extra.mkdir()
            (extra / "policy.conf").write_text(POLICY)
            self.env["WIREPLUMBER_CONFIG_DIR"] = str(path)
            args = ("--profile=oa-policy",)
            metadata = ""
        config = SERVER % metadata
        if pipewire_prefix is not None:
            # Pulse clients are streams of the server itself. Keep them out
            # of the MON dependency chain when a browser exits mid-cycle.
            config += "\nstream.properties = { node.async = true }\n"
        (path / "session.conf").write_text(config)
        self.server = self.launch(executable, "-c", path / "session.conf", env=self.graph_env)
        await self.wait(lambda: (path / "pipewire-0").is_socket()
                        and (path / "pulse/native").is_socket(), "private PipeWire startup")
        self.launch("wireplumber", *args)
        if version == "0.4":
            for key, name in (("sink", "oa_monitor"), ("source", "oa_line")):
                await self.command("pw-metadata", "-n", "default", "0", "default.audio." + key,
                                   '{"name":"' + name + '"}', "Spa:String:JSON")

    async def connect(self, capture, playback):
        self.channel, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with peer:
            self.channel.setblocking(False)
            extra, fds = [], [peer.fileno()]
            if self.desktop is not None:
                fds.append(self.desktop[1].fileno())
                extra = ["--desktop", str(fds[-1])]
            bridge = self.launch(BRIDGE, str(peer.fileno()), *self.playback_args, *extra,
                                 stdin=capture, stdout=playback, pass_fds=tuple(fds), env=self.graph_env)
        if self.desktop is not None:
            self.server = bridge
            self.desktop[1].close()
        await self.wait(lambda: self.periods == 0, "stereo graph")
        if self.desktop is not None:
            return
        expected = {f"{node}:{port}_{side}" for side in ("FL", "FR")
                    for node, port in (("oa_monitor", "playback"), ("oa_line", "capture"))}
        require(expected.issubset((await self.command("pw-link", "-io")).splitlines())
                and not (await self.command("pw-link", "-l")).strip(),
                "unexpected stereo graph")
        if self.graph_env is not self.env:
            require_async_endpoints(await self.command("pw-dump"))
        await asyncio.to_thread(label_stereo_ports, self.env, {"source": "oa_line", "sink": "oa_monitor"},
                                bridge_pid=bridge.pid)

    async def require_isolation(self, card):
        # Use the normal supervised command loop. udevadm may take longer
        # than a heartbeat and must not suspend panel or bridge monitoring.
        info = await self.command("udevadm", "info", "-q", "property", "-p",
                                  f"/sys/class/sound/card{card}")
        for key in ("ACP_IGNORE", "PULSE_IGNORE"):
            require([v for v in info.splitlines() if v.startswith(key + "=")] == [key + "=1"],
                    "isolate the raw card from desktop discovery first")

    def start_pcm(self, config, writer, reader, plugins=None, *, insert=None):
        path = self.folder / "alsa.conf"
        path.write_text(config)
        env = dict(self.env, ALSA_CONFIG_PATH=str(path))
        if plugins is not None:
            env["ALSA_PLUGIN_DIR"] = str(plugins)
        self.players = {}
        if insert is not None:
            card, control, name, key, *input_fx = insert
            require(self.desktop and self.playback_args and plugins is None, "invalid insert owner")
            status, worker = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            env[f"OPEN_APOLLO_{key.upper()}_SESSION"] = name
            if key == "live":
                env["OA_LIVE_KEYS"] = os.environ["OA_LIVE_KEYS"]
                env["OA_LIVE_LANES"] = os.environ.get("OA_LIVE_LANES", "1")
            try:
                with worker, control, ExitStack() as launch:
                    args = (control.fileno(), worker.fileno())
                    fds = args
                    if input_fx:
                        endpoint, = input_fx
                        launch.enter_context(endpoint)
                        env["OA_INPUT_FX_FD"] = str(endpoint.fileno())
                        fds += (endpoint.fileno(),)
                    self.insert_worker = self.launch(insert_bridge(key), str(card), *map(str, args),
                                                     env=env, stdin=reader, stdout=writer, pass_fds=fds)
            except BaseException:
                status.close()
                raise
            self.insert_status = status
            self.players = dict.fromkeys("pc", self.insert_worker)
            return
        p = ("--desktop-playback",) if self.desktop else ("--playback", *self.playback_args)
        c = "--desktop-capture" if self.desktop else "--capture"
        self.players["p"] = self.launch(BRIDGE, *p, env=env, stdin=reader, stdout=subprocess.DEVNULL)
        self.players["c"] = self.launch(BRIDGE, c, env=env, stdout=writer)


async def serve(folder, config, check, announce, *, card=None, plugins=None, pipewire_prefix=None,
                unity=False, desktop=None, insert=None):
    """Expose the session only after both PCM data streams are flowing."""
    require((card is None) != (plugins is None), "choose a prepared card or test plugins")
    supervisor = Supervisor(folder, check, unity=unity, desktop=desktop)
    with ExitStack() as cleanup:
        cleanup.callback(supervisor.stop)
        await supervisor.prepare(pipewire_prefix)
        if card is not None and desktop is not None:
            # Let the normal desktop client ask RTKit for scheduling as
            # other audio apps do. Keep test graphs and PCM workers isolated.
            supervisor.graph_env.pop("DBUS_SYSTEM_BUS_ADDRESS", None)
        with ExitStack() as pipes:
            def pipe():
                read, write = os.pipe()
                return (pipes.enter_context(os.fdopen(read, "rb", buffering=0)),
                        pipes.enter_context(os.fdopen(write, "wb", buffering=0)))

            capture, writer = pipe()
            if desktop is None:
                reader, playback = pipe()
            else:
                reader, playback = map(pipes.enter_context,
                                       socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET))
            await supervisor.connect(capture, playback)
            if card is not None:
                await supervisor.require_isolation(card)
                transport = Transport(card)
            # Read the binding, panel and closed PCM state again immediately
            # before launch. No asynchronous work between checks and open.
            supervisor.start_pcm(config(), writer, reader, plugins, insert=insert)
        period = DESKTOP_FRAMES if desktop else 2048
        def primed():
            return (supervisor.periods * period >= 24 * 2048 and
                    (insert is None or bool(select.select([supervisor.insert_status], [], [], 0)[0])))

        # A live worker measures its return off the audio thread. The PCM
        # period count alone does not establish that the reply is ready.
        await supervisor.wait(primed, "duplex startup", timeout=4)
        if insert is not None:
            status = supervisor.insert_status.recv(2, socket.MSG_DONTWAIT)
            # A disabled live lane has no lease or available listeners.
            # The service sees its socket close and withholds DAW publication.
            require(status == b"R" or (insert[3] == "live" and status == b"D"),
                    "DAW insert calibration incomplete")
        if card is not None:
            require_running(card, supervisor.players, period)
            transport.advance()
            last_read = boottime()
        check()
        ready = folder / "ready"
        cleanup.callback(ready.unlink, missing_ok=True)
        pending = folder / "ready.tmp"
        pending.write_text(str(supervisor.server.pid))
        pending.replace(ready)
        announce(folder)
        while True:
            await supervisor.tick()
            if card is not None and boottime() - last_read >= 250_000_000:
                transport.advance()
                last_read = boottime()


def check_owner(owner, fd=0):
    if owner in ("desktop", "h5"):
        # A supervisor owns the write end for the entire session.
        # EOF, data, or a terminal substituted for the pipe ends the lease.
        require(stat.S_ISFIFO(os.fstat(fd).st_mode) and not select.select([fd], [], [], 0)[0],
                "audio supervisor disconnected")
    else:
        require(os.isatty(fd) and os.tcgetpgrp(fd) == os.getpgrp(), "need a foreground terminal")


def require_desktop_runtime(path):
    st = path.lstat()
    require(path.is_absolute() and path.resolve(strict=True) == path
            and stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid() > 0 and stat.S_IMODE(st.st_mode) == 0o700
            and (path / "pipewire-0").is_socket(), "need the local desktop runtime")


def desktop_connection(runtime, lease):
    """Take the Console's inherited socket only for the managed desktop."""
    fd = int(os.environ.get("OA_DESKTOP_FD", "-1"))
    require(fd >= 3, "missing desktop socket")
    peer = lease.enter_context(socket.socket(fileno=fd))
    require(peer.family == socket.AF_UNIX and peer.type == socket.SOCK_SEQPACKET,
            "invalid desktop socket")
    pid, uid, _ = struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    require(pid == os.getppid() and uid == os.geteuid(), "unexpected desktop owner")
    desktop = Path(os.environ.get("OA_DESKTOP_RUNTIME", ""))
    require(desktop == runtime.parent.parent, "unexpected desktop runtime")
    require_desktop_runtime(desktop)
    return desktop, peer


def insert_connection(card, lease):
    """Receive a bounded parameter channel, never a hardware fd."""
    if "OA_1176_CONTROL" in os.environ:
        require("OA_INSERT_KEY" not in os.environ and "OA_INSERT_CONTROL" not in os.environ,
                "conflicting DAW insert owners")
        key, fd = "1176", int(os.environ["OA_1176_CONTROL"])
    else:
        key = os.environ.get("OA_INSERT_KEY")
        if key == "live":
            keys = os.environ.get("OA_LIVE_KEYS", "").split(",")
            lanes = os.environ.get("OA_LIVE_LANES", "1")
            require(lanes in ("1", "2", "4") and (lanes == "1" or "bx20" not in keys) and
                    (lanes == "4" or four_lane_keys().isdisjoint(keys)), "invalid live DAW lane setup")
            require(len(keys) == len(set(keys)) and "1176" in keys and
                    set(keys) <= {"1176", *classic_keys(precision=lanes == "4")}, "invalid live DAW titles")
        else:
            require(key in classic_keys() and key not in four_lane_keys(), "unknown DAW insert")
        fd = int(os.environ.get("OA_INSERT_CONTROL", "-1"))
    require(fd >= 3, "missing DAW insert control connection")
    control = lease.enter_context(socket.socket(fileno=fd))
    require(control.family == socket.AF_UNIX and control.type == socket.SOCK_SEQPACKET,
            "invalid DAW insert control socket")
    _, uid, _ = struct.unpack("3i", control.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    require(uid == 0, "unexpected DAW insert service")
    name = os.environ.get(f"OPEN_APOLLO_{key.upper()}_SESSION", "")
    require(re.fullmatch(r"insert-[0-9a-f]{24}", name), "invalid DAW insert session")
    binding = card, control, name, key
    raw = os.environ.pop("OA_INPUT_FX_FD", None)
    if raw is None:
        return binding
    require(key == "live" and lanes == "4", "input inserts require four live lanes")
    number = int(raw)
    require(number >= 3 and number not in (fd, int(os.environ.get("OA_DESKTOP_FD", "-1"))),
            "invalid input insert descriptor")
    endpoint = lease.enter_context(socket.socket(fileno=number))
    require(endpoint.family == socket.AF_UNIX and endpoint.type == socket.SOCK_SEQPACKET,
            "invalid input insert socket")
    pid, uid, _ = struct.unpack("3i", endpoint.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    require(pid == os.getppid() and uid == os.geteuid(), "unexpected input insert owner")
    return (*binding, endpoint)


async def run(observer, card, pipewire_prefix=None, owner="terminal", monitor_socket=None,
              *, bench_inputs=False, desktop_controls=False, desktop_unity=False):
    if desktop_unity:
        require(desktop_controls, "unity playback needs the managed desktop session")
    if desktop_controls:
        require(owner == "desktop" and monitor_socket is not None, "missing desktop control owner")
    if bench_inputs:
        require(owner == "h5" and monitor_socket is not None, "input relays need an attended owner")
    if monitor_socket is None:
        return await _run(observer, card, pipewire_prefix, owner)
    from panel_control import PanelControls

    # As in the attended test, create the private listener before exposing
    # the observer. Hold the ALSA handle until every in-flight call drains.
    if not monitor_socket.parent.exists():
        root = monitor_socket.parent.parent
        require(root.is_absolute() and root.resolve(strict=True) == root
                and root.stat().st_uid == os.geteuid()
                and stat.S_IMODE(root.stat().st_mode) == 0o700 and os.geteuid(),
                "create the socket directory inside your private runtime directory")
        monitor_socket.parent.mkdir(mode=0o700)
    with ExitStack() as lease:
        async with PanelControls(observer, monitor_socket, bench=owner == "h5",
                                 bench_inputs=bench_inputs, desktop=desktop_controls,
                                 desktop3=desktop_unity) as controls:
            await _run(observer, card, pipewire_prefix, owner, controls, lease)


async def _run(observer, card, pipewire_prefix, owner, controls=None, lease=None):
    """The panel owns the lifetime of the two ephemeral audio endpoints."""
    announced = False
    failure = None
    h5 = owner == "h5"

    def guard(state):
        nonlocal failure
        try:
            validate_panel(state, initial=not announced, h5=h5, desktop=owner == "desktop",
                           controls=controls)
        except ValueError as exc:
            failure = exc
            raise

    def check():
        if failure is not None:
            raise failure
        if task.done():
            task.result()
            raise ValueError("panel observer stopped")
        require(not observer.closing, "panel unavailable")
        check_owner(owner)
        require_fresh(observer.source)
        guard(observer.last_panel)

    def announce(folder):
        nonlocal announced
        check()
        announced = True
        if controls is not None:
            from panel_control import LINE_PERMISSION, PHANTOM_FAULT
            if desktop is not None:
                controls.phantom_fault = runtime / PHANTOM_FAULT
            permission = folder / LINE_PERMISSION if owner == "desktop" else None
            controls.activate(dispatch, line_permission=permission)
        if owner == "desktop":
            print("Stereo session ready for desktop audio.", flush=True)
            return
        command = "python3 tools/oa-daemon-client.py audio"
        directory = shlex.quote(str(folder))
        print("Stereo session ready. H5 only.", flush=True)
        if pipewire_prefix is not None:
            lib = shlex.quote((folder / "graph-libdir").read_text())
            print("JACK clients need --jack-libdir for asynchronous playback.", flush=True)
            print("For Ardour 8 set up the fixed-rate profile in PANEL-AUDIO.md first.",
                  flush=True)
            print('XDG_CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}/open-apollo" '
                  f"{command} --jack-libdir {lib} {directory} ardour", flush=True)
            print(f"Pulse: {command} {directory} PROGRAM [ARGS ...]", flush=True)
        else:
            print(f"Run {command} {directory} PROGRAM [ARGS ...]", flush=True)

    def dispatch(change):
        # A queued worker can wake after the supervisor exited. Recheck
        # ownership before entering the bounded ALSA transaction.
        try:
            check_owner(owner)
            require(not controls.invalid and not observer.closing, "panel unavailable")
        except (OSError, ValueError) as error:
            raise OSError("panel owner disconnected") from error
        if not controls.permitted(change):
            # Nothing has reached ALSA. A queued edit can be declined
            # cleanly if the desktop owner just started disconnecting.
            raise OSError(errno.ESTALE, "desktop controls no longer active")
        write(change)

    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", ""))
    require(runtime.is_absolute() and runtime.stat().st_uid == os.geteuid()
            and stat.S_IMODE(runtime.stat().st_mode) == 0o700 and os.geteuid(),
            "need your private desktop runtime directory")
    unity = controls is not None and controls.desktop3
    desktop = None
    if "OA_DESKTOP_FD" in os.environ or "OA_DESKTOP_RUNTIME" in os.environ:
        require(owner == "desktop" and unity, "native audio needs the managed desktop session")
        desktop = desktop_connection(runtime, lease)
    insert = None
    if any(name in os.environ for name in ("OA_1176_CONTROL", "OA_INSERT_CONTROL", "OA_INSERT_KEY")):
        require(desktop is not None, "DAW insert needs the managed desktop session")
        insert = insert_connection(card, lease)
        controls.insert_key = insert[3]
    observer.audio_guard = guard
    task = asyncio.create_task(observer.observe())
    try:
        while not (observer.server and observer.server.is_serving() and observer.last_panel):
            if task.done():
                task.result()
                raise ValueError("panel observer stopped")
            await asyncio.sleep(.05)
        check()
        device_config(observer, card, h5, controls)
        if controls is not None:
            import panel_alsa
            write = lease.enter_context(panel_alsa.control(card, observer.source))
        with tempfile.TemporaryDirectory(prefix="oa-stereo-", dir=runtime.resolve(strict=True)) as name:
            await serve(Path(name), lambda: device_config(observer, card, h5, controls),
                        check, announce,
                        card=card, pipewire_prefix=pipewire_prefix,
                        unity=unity, desktop=desktop, insert=insert)
    finally:
        if controls is not None:
            controls.close()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
