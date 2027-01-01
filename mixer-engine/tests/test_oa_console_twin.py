# SPDX-License-Identifier: GPL-2.0-only
"""Cold desktop sessions using temporary files, a fake worker and fake audio."""

import asyncio
from contextlib import ExitStack, nullcontext
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace
import shutil
import socket
import stat
import struct
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import oa_console_twin as twin
import oa_console as console
import panel_audio


def panel(generation, route="off", mute=1, count=0):
    return f"""headphone_focus monitor
selected_input 0
altmon_select 0
readback generation {generation}
direct monitor {route}
monitor raw 0 mute {mute} dim 0 mono 0
headphone raw 44 talk 0
meter words 80004000 04000200
switches 1 pad 0 lowcut 0 phase 0 link 0
input 1 line 1 phantom 0 gain 39 hiz1 0
switches 2 pad 0 lowcut 1 phase 1 link 0
input 2 line 1 phantom 0 gain 39 hiz1 0
controls attempted {count} published {count} verified {count} busy 0 invalid 0
"""


class TestService(unittest.TestCase):
    def test_live_ping_only_accepts_a_short_key(self):
        for reply, key in ((b"active 1176\n", "1176"), (b"active gray\n", "gray"),
                           (b"active 1176,gray\n", "1176,gray"), (b"active 1176,1176\n", "1176,1176"),
                           (b"active gray,,1176\n", "invalid"),
                           (b"active gray,gray,1176\n", "gray,gray,1176"),
                           (b"active gray,gray,1176,1176\n", "gray,gray,1176,1176"),
                           (b"active gray,gray,1176,1176,gray\n", "invalid"),
                           (b"ok ping\n", None), (b"inactive ping\n", False),
                           (b"active ../gray\n", "invalid")):
            with self.subTest(reply=reply), patch.object(twin.socket, "socket") as sock:
                peer = sock.return_value.__enter__.return_value
                peer.getsockopt.return_value = struct.pack("3i", 1, 0, 0)
                peer.makefile.return_value = io.BytesIO(twin.profile.GREETING + b"ok prepare-live\n" + reply)
                with twin.connection(lambda: False) as request:
                    request("prepare-live")
                    if key == "invalid":
                        with self.assertRaises(RuntimeError):
                            request("ping")
                    else:
                        self.assertEqual(request("ping"), key)

    def test_control_handoff_is_a_single_non_inheritable_socket(self):
        from twin_service.insert import InsertLease

        with ExitStack() as stack:
            short = InsertLease.__new__(InsertLease)
            a, b = [stack.enter_context(x) for x in socket.socketpair()]
            short.offer(a)
            stack.enter_context(short.port)
            a.sendall(b"ok grant\n")
            control = stack.enter_context(twin.receive_control(b))
            self.assertFalse(control.get_inheritable())
            self.assertEqual(control.type, socket.SOCK_SEQPACKET)
            control.sendall(b"test")
            self.assertEqual(short.port.recv(100), b"test")
            self.assertEqual(b.recv(32), b"ok grant\n")
            a.sendall(b"+")
            with self.assertRaises(RuntimeError):
                twin.receive_control(b)

    def test_require_root_peer_and_version_before_any_request(self):
        for uid, greeting in ((1234, twin.profile.GREETING), (0, b"ready\n"), (0, b"ready 2\n")):
            with self.subTest(uid=uid, greeting=greeting), patch.object(twin.socket, "socket") as sock:
                peer = sock.return_value.__enter__.return_value
                peer.getsockopt.return_value = struct.pack("3i", 1, uid, 0)
                peer.makefile.return_value = io.BytesIO(greeting)
                with self.assertRaises(RuntimeError), twin.connection(lambda: False) as request:
                    request("prepare")
                peer.sendall.assert_not_called()
                sock.assert_called_once()

    def test_only_empty_greeting_retries_and_cancellation_stops_before_prepare(self):
        for case in ("retired", "cancelled", "timeout"):
            with self.subTest(case=case), patch.object(twin.socket, "socket") as sock, \
                    patch.object(twin, "time") as clock:
                peer = sock.return_value.__enter__.return_value
                peer.getsockopt.return_value = struct.pack("3i", 1, 0, 0)
                ready = twin.profile.GREETING + b"ok prepare\n"
                peer.makefile.side_effect = [io.BytesIO(), io.BytesIO(), io.BytesIO(
                    ready if case == "retired" else b"")]
                if case == "timeout":
                    with self.assertRaisesRegex(RuntimeError, "unavailable"), twin.connection(lambda: False):
                        self.fail("unexpected request")
                else:
                    with twin.connection(lambda: case == "cancelled") as request:
                        if case == "cancelled":
                            self.assertIsNone(request)
                        else:
                            request("prepare")
                self.assertEqual(sock.call_count, 1 if case == "cancelled" else 3)
                self.assertEqual(peer.sendall.call_count, int(case == "retired"))
                clock.sleep.assert_called_with(2)

    def test_service_pipe_loss_is_not_a_gui_quit(self):
        with patch.object(twin.socket, "socket") as sock:
            peer = sock.return_value.__enter__.return_value
            peer.getsockopt.return_value = struct.pack("3i", 1, 0, 0)
            peer.makefile.return_value = io.BytesIO(twin.profile.GREETING)
            peer.sendall.side_effect = BrokenPipeError()
            with self.assertRaisesRegex(RuntimeError, "service lost at ping"), twin.connection(lambda: False) as request:
                request("ping")
            peer.sendall.assert_called_once_with(b"ping\n")
            sock.assert_called_once()

    def test_reject_mismatched_response_without_retry(self):
        with patch.object(twin.socket, "socket") as sock:
            peer = sock.return_value.__enter__.return_value
            peer.getsockopt.return_value = struct.pack("3i", 1, 0, 0)
            peer.makefile.return_value = io.BytesIO(twin.profile.GREETING + b"ok load\n")
            with self.assertRaises(RuntimeError), twin.connection(lambda: False) as request:
                request("prepare")
            peer.sendall.assert_called_once_with(b"prepare\n")
            sock.assert_called_once()


class TestTwin(unittest.TestCase):
    def replace(self, module, name, value):
        replacement = patch.object(module, name, value)
        self.addCleanup(replacement.stop)
        return replacement.start()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name) / "open-apollo"
        root.mkdir(mode=0o700)
        for key in ("MOD", "HOLD", "DRIVER", "ROOT"):
            self.replace(twin.profile, key, root / key)
        for key in ("BOOT", "SND", "SOUND", "ASOUND"):
            self.replace(twin, key, root / key)
        import panel_readback
        self.replace(panel_readback, "ASOUND", twin.ASOUND)
        twin.BOOT.write_text("test-boot\n")
        twin.SND.mkdir()
        twin.SOUND.mkdir()
        self.dev = root / "pci"
        self.dev.mkdir()
        (self.dev / "uevent").touch()
        self.backend = twin.Twin(self.dev)
        self.replace(twin, "socket", Mock(wraps=socket, socket=MagicMock(), AF_UNIX=socket.AF_UNIX,
                                         SOCK_SEQPACKET=socket.SOCK_SEQPACKET,
                                         MSG_TRUNC=socket.MSG_TRUNC, MSG_CTRUNC=socket.MSG_CTRUNC))
        self.replace(Path, "is_socket", lambda path: path == root.parent / "pipewire-0")
        self.replace(twin, "graph_environment", Mock(return_value=("pipewire", {"PATH": twin.SYSTEM_PATH})))
        self.replace(twin.shutil, "which", Mock(return_value="tool"))
        self.replace(twin, "initialized", Mock(return_value=100))
        self.replace(twin, "output", Mock(wraps=self.output))
        self.replace(twin.validation, "desktop_layout", Mock())
        self.replace(twin, "connection", lambda cancelled: nullcontext(self.command))
        self.clock = 0
        self.replace(twin, "time", Mock(monotonic=lambda: self.clock, sleep=self.advance))
        self.replace(twin.sp, "Popen", Mock(side_effect=self.spawn))
        self.replace(twin.sp, "run", Mock())
        self.child = Mock()
        self.child.poll.return_value = None
        self.child.wait.side_effect = self.reap
        self.backend.pcm_owners = Mock(return_value=[root / "capture", root / "playback"])
        self.commands = []
        self.route = "unknown"
        self.generation = 1
        self.proc = twin.ASOUND / "card7"
        self.proc.mkdir(parents=True)
        self.mixer = self.proc / "mixer_state"
        (self.proc / "io_map").touch()
        self.assertFalse(self.backend.used(root))

    @staticmethod
    def output(program, *args, **kwargs):
        return {
            "pipewire": "Compiled with libpipewire 1.0.5\nLinked with libpipewire 1.0.5\n",
            "udevadm": "ACP_IGNORE=1\nPULSE_IGNORE=1\n",
        }[program]

    def advance(self, seconds):
        self.clock += seconds
        self.generation += 1
        if self.proc.exists():
            text = panel(self.generation, self.route)
            self.mixer.write_text(text if "grant" in self.commands else text.partition("controls ")[0])
            if "grant" in self.commands and self.child.poll.return_value is None:
                self.periods(True)

    def command(self, name):
        self.commands.append(name)
        if name == "grant" and self.backend.insert:
            self.port, endpoint = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            self.addCleanup(self.port.close)
            return endpoint
        if name == "load":
            twin.profile.DRIVER.mkdir()
            (self.dev / "driver").symlink_to(twin.profile.DRIVER)
            (self.dev / "sound/card7").mkdir(parents=True)
            (self.root / "ua_apollo0").touch()
        if name == "start":
            self.route = "off"
            self.periods(False, number=0)
        if name == "stop":
            self.route = "unknown"

    def periods(self, running, number=1):
        owner = "hrtimer" if running else "idle"
        (self.proc / "period_irq").write_text(f"""transport {int(running)}
transport_gen {number}
period_irq 0
rate 48000
buffer_frames 8192
fallbacks 0
irq_dead 0
stops 0
owner_rec {owner}
owner_play {owner}
elapsed_hrtimer_rec {self.generation}
elapsed_hrtimer_play {self.generation}
""")

    def spawn(self, args, *, cwd, env, stdin, start_new_session, pass_fds):
        self.assertEqual(self.commands[-1], "grant")
        self.assertEqual(env["HOME"], env["XDG_RUNTIME_DIR"])
        self.assertEqual(env["OA_DESKTOP_RUNTIME"], str(self.root.parent))
        expected = (int(env["OA_DESKTOP_FD"]),)
        if self.backend.insert:
            key = self.backend.insert_key
            self.assertEqual(env[f"OPEN_APOLLO_{key.upper()}_SESSION"], self.backend.insert)
            if key == "1176":
                self.assertNotIn("OA_INSERT_KEY", env)
                expected += (int(env["OA_1176_CONTROL"]),)
            else:
                self.assertNotIn("OPEN_APOLLO_1176_SESSION", env)
                self.assertNotIn("OA_1176_CONTROL", env)
                self.assertEqual(env["OA_INSERT_KEY"], key)
                expected += (int(env["OA_INSERT_CONTROL"]),)
            sock = socket.socket(fileno=os.dup(expected[1]))
            self.addCleanup(sock.close)
            sock.sendall(b"owned")
            self.assertEqual(self.port.recv(8), b"owned")
        self.assertEqual(pass_fds, expected)
        self.peer = socket.socket(fileno=os.dup(pass_fds[0]))
        self.addCleanup(self.peer.close)
        self.assertEqual(self.peer.family, socket.AF_UNIX)
        self.assertEqual(self.peer.type, socket.SOCK_SEQPACKET)
        self.assertIn("--no-new-privs", args)
        self.assertIn("--desktop-controls", args)
        self.assertIn("--desktop-unity", args)
        self.assertEqual(args[args.index("--stereo-session") + 1], "7")
        self.folder = Path(cwd) / "oa-stereo-test"
        self.folder.mkdir()
        (self.folder / "ready").write_text("45")
        self.periods(True)
        return self.child

    def reap(self, timeout):
        self.peer.close()
        self.child.poll.return_value = 0
        shutil.rmtree(self.folder)
        if self.proc.exists():
            self.periods(False)
            twin.profile.MOD.mkdir()
            (twin.profile.MOD / "refcnt").write_text("2" if self.backend.insert else "0")
            for side in "cp":
                path = self.proc / f"pcm0{side}/sub0"
                path.mkdir(parents=True)
                (path / "status").write_text("closed")
        return 0

    def session(self, stopping=lambda: False):
        return self.backend.open(self.root, None, 4710, stopping, self.root / "m-123456789abc.sock")

    def test_daemon_accepts_console_socket_and_closes_it_on_graph_failure(self):
        import panel_alsa

        observer = Mock(closing=False, observe=AsyncMock(), last_panel={"direct_monitor": "off"})
        controls = Mock(desktop3=True)
        owner, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        home = self.root / "pw-daemon"
        home.mkdir(mode=0o700)
        env = dict(XDG_RUNTIME_DIR=str(home), OA_DESKTOP_RUNTIME=str(self.root.parent),
                   OA_DESKTOP_FD=str(child.fileno()))

        async def fail(*args, desktop, unity, **kwargs):
            runtime, peer = desktop
            self.assertTrue(unity)
            self.assertEqual(runtime, self.root.parent)
            peer.sendall(b"test")
            raise RuntimeError("graph failed")

        with owner, child, patch.dict(os.environ, env), patch.object(os, "getppid", os.getpid), \
                patch.object(panel_audio, "check_owner"), patch.object(panel_audio, "require_fresh"), \
                patch.object(panel_audio, "validate_panel"), patch.object(panel_audio, "device_config"), \
                patch.object(panel_alsa, "control", return_value=nullcontext()), \
                patch.object(panel_audio, "serve", fail):
            with self.assertRaisesRegex(RuntimeError, "graph failed"), ExitStack() as lease:
                child.detach()  # the daemon takes ownership of the inherited fd
                asyncio.run(panel_audio._run(observer, 7, Path("/usr"), "desktop", controls, lease))
            self.assertEqual(owner.recv(16, socket.MSG_DONTWAIT), b"test")
            self.assertEqual(owner.recv(16, socket.MSG_DONTWAIT), b"")
            controls.close.assert_called_once()

    def test_partial_or_unmanaged_socket_cannot_fall_back_to_private_audio(self):
        home = self.root / "pw-daemon"
        home.mkdir(mode=0o700)
        env = dict(XDG_RUNTIME_DIR=str(home), OA_DESKTOP_RUNTIME=str(self.root.parent))
        with patch.dict(os.environ, env, clear=True), patch.object(panel_audio, "serve") as serve:
            for owner, unity in (("desktop", False), ("h5", False), ("desktop", True)):
                with self.subTest(owner=owner, unity=unity), self.assertRaises(ValueError), ExitStack() as lease:
                    asyncio.run(panel_audio._run(Mock(), 7, Path("/usr"), owner, Mock(desktop3=unity), lease))
            serve.assert_not_called()

    def test_only_graph_client_inherits_desktop_socket_and_runtime(self):
        owner, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with owner, peer, patch.object(panel_audio, "graph_environment",
                                       lambda prefix, env: ("pipewire", dict(env))):
            session = panel_audio.Supervisor(self.root, Mock(), unity=True, desktop=(self.root.parent, peer))
            session.launch = Mock()
            session.command = AsyncMock()
            session.wait = AsyncMock()
            asyncio.run(session.prepare(Path("/usr")))
            session.launch.assert_not_called()
            self.assertFalse((self.root / "session.conf").exists())
            fd = peer.fileno()
            asyncio.run(session.connect(Mock(), Mock()))
            self.addCleanup(session.channel.close)
            self.assertEqual(peer.fileno(), -1)
            session.command.assert_not_awaited()
            self.assertIs(session.server, session.launch.return_value)
            session.start_pcm("test", Mock(), Mock())
            graph, playback, capture = session.launch.call_args_list
            heartbeat, gate = graph.kwargs["pass_fds"]
            self.assertEqual(gate, fd)
            self.assertEqual(graph.args, (twin.BRIDGE, str(heartbeat), "--unity", "--desktop", str(fd)))
            self.assertEqual(graph.kwargs["env"]["PIPEWIRE_RUNTIME_DIR"], str(self.root.parent))
            self.assertEqual(playback.args, (twin.BRIDGE, "--desktop-playback"))
            self.assertEqual(capture.args, (twin.BRIDGE, "--desktop-capture"))
            for worker in (playback, capture):
                self.assertNotIn("pass_fds", worker.kwargs)
                self.assertEqual(worker.kwargs["env"]["PIPEWIRE_RUNTIME_DIR"], str(self.root))

    def test_exact_native_workers(self):
        processes = self.root / "processes"
        bridge = self.root / "bridge"
        bridge.touch()
        self.replace(twin, "BRIDGE", bridge)
        self.replace(twin, "Path", lambda path: processes if path == "/proc" else Path(path))
        self.backend.proc = self.proc
        self.backend.daemon = Mock(pid=42)
        self.backend.native = Mock()
        self.backend.folder = self.root
        (self.root / "ready").write_text("45")
        del self.backend.pcm_owners  # exercise the actual owner checks against synthetic files
        for side, pid in (("c", "43"), ("p", "44")):
            sub = self.proc / f"pcm0{side}/sub0"
            sub.mkdir(parents=True)
            (sub / "status").write_text(f"state: RUNNING\nowner_pid: {pid}\n")
        for pid, args in (("43", b"--desktop-capture\0"), ("44", b"--desktop-playback\0"),
                          ("45", b"6\0--unity\0--desktop\0" b"7\0")):
            process = processes / pid
            process.mkdir(parents=True)
            (process / "status").write_text("PPid: 42\n")
            (process / "exe").symlink_to(bridge)
            (process / "cmdline").write_bytes(b"bridge\0" + args)
        self.assertEqual(self.backend.pcm_owners(), [processes / pid for pid in ("43", "44", "45")])
        for pid, args in (("43", b"--capture\0"), ("44", b"--playback\0--unity\0"),
                          ("44", b"--desktop-playback\0--unity\0"), ("45", b"6\0--unity\0")):
            cmd = processes / pid / "cmdline"
            original = cmd.read_bytes()
            cmd.write_bytes(b"bridge\0" + args)
            with self.assertRaisesRegex(RuntimeError, "unexpected"):
                self.backend.pcm_owners()
            cmd.write_bytes(original)
        (processes / "45/status").write_text("PPid: 55\n")
        with self.assertRaisesRegex(RuntimeError, "unexpected audio worker"):
            self.backend.pcm_owners()

    def test_idle_validation_follows_real_panel_without_forcing_knob_levels(self):
        self.backend.proc = self.proc
        self.mixer.write_text(panel(2, "off", mute=0).replace("gain 39", "gain 65")
                              .replace("monitor raw 0", "monitor raw 159").replace("dim 0", "dim 1")
                              .replace("line 1 phantom 0", "line 0 phantom 1"))
        self.backend.idle_panel(True)
        self.mixer.write_text(panel(3, "input1", mute=0))
        with self.assertRaises(RuntimeError):
            self.backend.idle_panel(True)

    def test_old_monitor_socket_does_not_block_new_window(self):
        old = self.root / "monitor.sock"
        old.touch()
        with self.session() as audio:
            args = twin.sp.Popen.call_args.args[0]
            self.assertEqual(args[args.index("--monitor-socket") + 1], audio.monitor)
            self.assertNotEqual(audio.monitor, old)
        self.assertTrue(old.exists())

    def enable_insert(self):
        twin.profile.ROOT.mkdir()
        (twin.profile.ROOT / "desktop-1176").touch()
        self.replace(twin, "INSERT_BRIDGE", Path("/usr/bin/true"))
        patcher = patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root / "preferences"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.assertTrue(twin.legacy1176())

    def provision_classic(self):
        self.enable_insert()
        self.replace(twin, "ROOT", self.root)
        store = self.root / "vst3"
        store.mkdir()
        (store / "directory").write_text(str(store))
        self.replace(panel_audio, "INSERT_BRIDGE", self.root / "oa-1176-desktop")
        for key in ("1176", "gray"):
            name = "OpenApollo" + key.upper()
            bundle = store / (name + ".vst3") / "Contents"
            (bundle / "Resources").mkdir(parents=True)
            (bundle / "x86_64-linux").mkdir()
            (bundle / ".installed-by-uaconsole").touch()
            (bundle / "Resources/moduleinfo.json").touch()
            (bundle / "Resources/VST3-SDK-LICENSE.txt").touch()
            (bundle / "x86_64-linux" / (name + ".so")).touch()
        helper = panel_audio.insert_bridge("gray")
        helper.touch(mode=0o700)
        self.assertEqual(twin.insert_options(), ("1176", ["off", "1176"]))
        (twin.profile.ROOT / "desktop-gray").touch()
        self.assertEqual(twin.insert_options(), ("1176", ["off", "1176", "gray"]))

    def test_daw_preference_changes_only_installed_profiles_while_disconnected(self):
        self.provision_classic()
        discover = self.replace(twin, "discover", Mock(return_value=self.backend))
        self.assertEqual(twin.daw_preference("list"), dict(
            selected="1176", choices=["off", "1176", "gray"], available=True, dynamic=False))
        twin.daw_preference("1176")
        discover.assert_not_called()
        with self.assertRaisesRegex(ValueError, "disconnect"):
            twin.daw_preference("gray")
        self.assertFalse(twin.preference().exists())
        discover.return_value = None
        for marker in (twin.profile.MOD, twin.profile.HOLD):
            marker.touch()
            with self.assertRaisesRegex(ValueError, "disconnect"):
                twin.daw_preference("gray")
            marker.unlink()
            self.assertFalse(twin.preference().exists())
        self.assertEqual(twin.daw_preference("gray")["selected"], "gray")
        panel_audio.insert_bridge("gray").unlink()
        self.assertFalse(twin.daw_preference("list")["available"])
        for request in ("gray", "live", "../unknown"):
            with self.assertRaisesRegex(ValueError, "unavailable"):
                twin.daw_preference(request)
        self.assertEqual(twin.preference().read_text(), "gray\n")
        twin.daw_preference("1176")
        self.assertEqual(twin.preference().read_text(), "on\n")

    def test_daw_preference_live_only_allows_diagnostic_toggle(self):
        self.provision_live()
        self.replace(twin, "discover", Mock(return_value=None))
        self.assertEqual(twin.daw_preference("list"), dict(
            selected="live", choices=["off", "live"], available=True, dynamic=True))
        with self.assertRaisesRegex(ValueError, "unavailable"):
            twin.daw_preference("1176")
        twin.daw_preference("off")
        self.assertEqual(twin.insert_options()[0], "off")
        twin.daw_preference("live")
        self.assertEqual(twin.insert_options()[0], "live")
        panel_audio.insert_bridge("live").unlink()
        self.assertFalse(twin.daw_preference("list")["available"])
        with self.assertRaisesRegex(ValueError, "no DAW"):
            twin.daw_preference("off")

    def test_choose_only_installed_profiles_before_cold_launch(self):
        self.provision_classic()
        window = Mock()
        window.read.side_effect = ["insert-prev", "insert-prev", "legacy1176"]
        twin.choose_insert(window)
        self.assertEqual(twin.insert_options()[0], "off")
        twin.choose_insert(window)
        twin.choose_insert(window)
        window.show.assert_called_with("absent", daw="gray", unavailable=False)
        self.assertEqual(twin.insert_options()[0], "gray")
        with self.session() as audio:
            self.assertEqual(self.commands[0], "prepare-gray")
            self.assertTrue((self.root / "gray.active").is_file())
            self.assertFalse((self.root / "1176.active").exists())
            self.assertEqual(audio.daw_status, dict(daw="gray", active=True, unavailable=False))
            with patch.object(audio, "publication", None):
                self.assertFalse(audio.daw_status["active"])
            self.advance(.1)
            audio.clear_sends()
        self.assertFalse((self.root / "gray.active").exists())

    def provision_live(self):
        self.provision_classic()
        (twin.profile.ROOT / "desktop-live").touch()
        panel_audio.insert_bridge("live").touch(mode=0o700)
        panel_audio.insert_bridge("gray").unlink()
        self.assertEqual(twin.insert_options(), ("live", ["off", "1176", "gray", "live"]))

    def test_live_precision_requires_family_title_four_lanes_and_bundle(self):
        self.provision_live()
        keys = {"reve", *twin.profile.PRECISION}
        mono = {"pdelay", "pdelayl", "preflect"}
        for key in keys:
            (twin.profile.ROOT / ("desktop-" + key)).touch()
        precision = twin.profile.ROOT / "desktop-precision"
        precision.touch()
        marker = twin.profile.ROOT / "desktop-precision-daw-v2"
        marker.touch()
        with patch.object(twin, "installed_bundle", return_value=True) as installed:
            self.assertEqual(twin.insert_options(), ("live", ["off", "1176", "gray", "live"]))
            (twin.profile.ROOT / "desktop-live-4").touch()
            marker.unlink()
            self.assertTrue(keys.isdisjoint(twin.insert_options()[1]))
            marker.touch()
            self.assertEqual(keys.intersection(twin.insert_options()[1]), mono)
            (twin.profile.ROOT / "desktop-pdelayl").unlink()
            installed.side_effect = lambda key: key != "preflect"
            self.assertEqual(keys.intersection(twin.insert_options()[1]), {"pdelay"})
            precision.unlink()
            self.assertTrue(keys.isdisjoint(twin.insert_options()[1]))

    def test_ampeg_requires_live_four_lanes_and_installed_bundle(self):
        self.provision_live()
        marker = twin.profile.ROOT / "desktop-ampeg"
        marker.touch()
        with patch.object(twin, "installed_bundle", return_value=True):
            self.assertNotIn("ampeg", twin.insert_options()[1])
            (twin.profile.ROOT / "desktop-live-4").touch()
            self.assertIn("ampeg", twin.insert_options()[1])
            marker.unlink()
            self.assertNotIn("ampeg", twin.insert_options()[1])
        marker.touch()
        self.assertNotIn("ampeg", twin.insert_options()[1])

    def test_stereo_inserts_are_hidden_without_four_lane_live_profile(self):
        self.provision_classic()
        (twin.profile.ROOT / "desktop-live-4").touch()
        for key in ("bx20st", "eqpst", "bx20", "reve"):
            (twin.profile.ROOT / f"desktop-{key}").touch()
            (self.root / f"oa-{key}-desktop").touch(mode=0o700)
        with patch.object(twin, "installed_bundle", return_value=True):
            self.assertEqual(twin.insert_options(), ("1176", ["off", "1176", "gray"]))
            for key in ("bx20", "reve"):
                twin.save_insert(key)
                # A live-only title cannot select a fixed mono helper.
                selected = "off" if key == "reve" else key
                self.assertEqual(twin.insert_options(), (selected, ["off", "1176", "gray"]))
                self.assertEqual(twin.daw_preference("list")["available"], selected == "off")
                with self.assertRaisesRegex(ValueError, "unavailable"):
                    twin.daw_preference(key)
            (twin.profile.ROOT / "desktop-live-4").unlink()
            (twin.profile.ROOT / "desktop-live").touch()
            panel_audio.insert_bridge("live").touch(mode=0o700)
            self.assertEqual(twin.insert_options(), ("live", ["off", "1176", "gray", "live"]))

    def test_live_mode_uses_saved_diagnostic_preference_without_window_actions(self):
        self.provision_live()
        window = Mock()
        window.read.side_effect = ["insert-next", "toggle-inserts", "toggle-inserts"]
        twin.save_insert("off")
        twin.choose_insert(window)
        window.show.assert_called_with("absent")
        twin.choose_insert(window)
        self.assertEqual(twin.insert_options()[0], "off")
        with self.session() as audio:
            self.assertEqual(self.commands[0], "prepare")
            self.assertEqual(audio.daw_status, {})
            self.assertFalse((self.root / "1176.active").exists())
        for value in (b"off", b"off\r\n"):
            twin.preference().write_bytes(value)
            self.assertEqual(twin.insert_options()[0], "off")
        twin.save_insert("1176")
        self.assertEqual(twin.insert_options()[0], "live")
        twin.choose_insert(window)
        window.show.assert_called_with("absent")
        self.assertEqual(twin.insert_options()[0], "live")

    def test_past_fixed_preference_does_not_disable_live_host(self):
        self.provision_live()
        twin.save_insert("bx20st")
        self.assertEqual(twin.insert_options()[0], "live")

    def test_incomplete_live_install_does_not_show_a_fixed_profile_picker(self):
        self.provision_live()
        twin.save_insert("gray")
        self.assertEqual(twin.insert_options()[0], "live")
        panel_audio.insert_bridge("live").unlink()
        window = Mock()
        window.read.return_value = "insert-next"
        twin.choose_insert(window)
        window.show.assert_called_once_with("absent")
        self.assertEqual(twin.insert_options(), ("live", ["off"]))
        twin.preference().unlink()
        self.assertEqual(twin.insert_options(), ("live", ["off"]))

    def test_live_titles_follow_one_worker_across_multiple_pings(self):
        self.provision_live()
        markers = [self.root / f"{key}.active" for key in ("1176", "gray")]
        with self.session() as audio:
            self.assertEqual(self.commands[0], "prepare-live")
            env = twin.sp.Popen.call_args.kwargs["env"]
            self.assertEqual(env["OA_LIVE_KEYS"], "1176,gray")
            self.assertEqual(env["OA_LIVE_LANES"], "1")
            self.assertEqual(env["OA_INSERT_KEY"], "live")
            self.assertEqual(list(self.root.glob("live.active")), [])
            original = [p.stat().st_ino for p in markers]
            self.assertEqual({p.read_text() for p in markers}, {f"{os.geteuid()} {audio.insert}\n"})
            with patch.object(audio, "request", side_effect=["1176", None, "gray", None, False]):
                for title in ("1176", "live", "gray", "live"):
                    self.advance(3.1)
                    audio.check()
                    self.assertEqual(audio.daw_status,
                                     dict(daw=title, active=True, unavailable=False, daw_dynamic=True))
                    self.assertEqual([p.stat().st_ino for p in markers], original)
                self.advance(3.1)
                audio.check()
                self.assertFalse(audio.daw_status["active"])
                self.assertTrue(all(not p.exists() for p in markers))
            self.assertEqual(audio.insert_key, "live")
            audio.clear_sends()
        self.assertEqual(self.commands.count("grant"), 1)
        self.assertEqual(self.commands[-3:], ["quiesce", "stop", "remove"])

    def test_live_locator_conflict_does_not_consume_a_cold_start(self):
        self.provision_live()
        occupied = self.root / "gray.active"
        occupied.write_text("someone else")
        with self.assertRaisesRegex(RuntimeError, "existing gray locator"), self.session():
            self.fail("unexpected launch")
        self.assertFalse(self.commands)
        self.assertEqual(occupied.read_text(), "someone else")

    def test_live_partial_publication_withdraws_all_titles(self):
        import vst3_1176
        self.provision_live()
        publish = vst3_1176.published_session

        def partial(*args, key):
            if key == "gray":
                self.assertTrue((self.root / "1176.active").is_file())
                raise FileExistsError("already published")
            return publish(*args, key=key)

        with patch.object(vst3_1176, "published_session", partial):
            with self.assertRaisesRegex(FileExistsError, "already published"), self.session():
                self.fail("unexpected launch")
        self.assertFalse((self.root / "1176.active").exists())
        self.assertEqual(self.commands[-3:], ["activate", "quiesce", "abort"])

    def test_missing_selected_insert_stays_unavailable_instead_of_switching_to_ln(self):
        self.provision_classic()
        twin.save_insert("gray")
        for path in (twin.profile.ROOT / "desktop-gray", panel_audio.insert_bridge("gray"),
                     self.root / "vst3/OpenApolloGRAY.vst3/Contents/x86_64-linux/OpenApolloGRAY.so"):
            with self.subTest(path=path):
                path.unlink()
                self.assertEqual(twin.insert_options(), ("gray", ["off", "1176"]))
                path.touch(mode=0o700)
        panel_audio.insert_bridge("gray").unlink()
        window = Mock()
        twin.choose_insert(window)
        window.show.assert_called_once_with("absent", daw="gray", unavailable=True)
        with self.session() as audio:
            self.assertEqual(self.commands[0], "prepare")
            self.assertEqual(audio.daw_status, dict(daw="gray", active=False, unavailable=True))

    def test_four_session_ignores_quarantined_titles_and_keeps_paired_inserts(self):
        self.provision_live()
        (twin.profile.ROOT / "desktop-live-4").touch()
        (twin.profile.ROOT / "desktop-reve").touch()
        (twin.profile.ROOT / "desktop-bx20").touch()
        (twin.profile.ROOT / "desktop-bx20st").touch()
        (twin.profile.ROOT / "desktop-eqpst").touch()
        (twin.profile.ROOT / "desktop-grayst").touch()
        with patch.object(twin, "installed_bundle", return_value=True), self.session() as audio:
            env = twin.sp.Popen.call_args.kwargs["env"]
            self.assertEqual(env["OA_LIVE_LANES"], "4")
            self.assertEqual(env["OA_LIVE_KEYS"], "1176,gray,eqpst,grayst")
            self.assertEqual(twin.validation.desktop_layout.call_args.kwargs, dict(insert=True, lanes=4))
            for key in ("bx20", "bx20st", "reve"):
                self.assertFalse((self.root / f"{key}.active").exists())
            locator = self.root / "eqpst.active"
            stereo = self.root / "grayst.active"
            self.assertEqual(stereo.read_text(), locator.read_text())
            self.assertEqual(locator.read_text(), f"{os.geteuid()} {audio.insert}\n")
            keys = ("1176,1176,gray", "1176,gray,eqpst", "eqpst,eqpst", "grayst,eqpst", "grayst", "eqpst", None)
            with patch.object(audio, "request", side_effect=keys):
                for title in keys:
                    self.advance(3.1)
                    audio.check()
                    self.assertEqual(audio.daw_status,
                                     dict(daw=title or "live", active=True, unavailable=False, daw_dynamic=True))
        self.assertFalse(locator.exists())
        self.assertFalse(stereo.exists())

    def test_dual_session_follows_both_instances_without_republishing(self):
        self.provision_live()
        (twin.profile.ROOT / "desktop-live-2").touch()
        (twin.profile.ROOT / "desktop-bx20").touch()
        (twin.profile.ROOT / "desktop-bx20st").touch()
        (twin.profile.ROOT / "desktop-eqpst").touch()
        (twin.profile.ROOT / "desktop-grayst").touch()
        with patch.object(twin, "installed_bundle", return_value=True), self.session() as audio:
            env = twin.sp.Popen.call_args.kwargs["env"]
            self.assertEqual(env["OA_LIVE_LANES"], "2")
            self.assertEqual(env["OA_LIVE_KEYS"], "1176,gray")
            self.assertEqual(twin.validation.desktop_layout.call_args.kwargs, dict(insert=True, lanes=2))
            self.assertFalse((self.root / "bx20.active").exists())
            self.assertFalse((self.root / "bx20st.active").exists())
            self.assertFalse((self.root / "eqpst.active").exists())
            self.assertFalse((self.root / "grayst.active").exists())
            keys = ("1176", "1176,1176", "1176", "gray,1176", "gray")
            with patch.object(audio, "request", side_effect=keys):
                for title in keys:
                    self.advance(3.1)
                    audio.check()
                    self.assertEqual(audio.daw_status,
                                     dict(daw=title, active=True, unavailable=False, daw_dynamic=True))

    def test_named_owner_uses_only_its_session(self):
        session = panel_audio.Supervisor(self.root, Mock(), unity=True, desktop=Mock())
        session.launch = Mock()
        name = "insert-" + "0" * 24
        owner, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with owner, peer:
            session.start_pcm("test", Mock(), Mock(), insert=(7, peer, name, "gray"))
            self.addCleanup(session.insert_status.close)
            launch = session.launch.call_args
            self.assertEqual(launch.args[0].name, "oa-gray-desktop")
            self.assertEqual(launch.kwargs["env"]["OPEN_APOLLO_GRAY_SESSION"], name)
            self.assertNotIn("OPEN_APOLLO_1176_SESSION", launch.kwargs["env"])
        with self.assertRaises(ValueError):
            panel_audio.insert_bridge("../unknown")

    def test_input_fx_only_in_live_pcm_worker(self):
        with ExitStack() as lease:
            def pair():
                a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
                lease.enter_context(a)
                lease.enter_context(b)
                return a, b.detach()

            _, control = pair()
            owner, fx = pair()
            env = dict(OA_INSERT_KEY="live", OA_INSERT_CONTROL=str(control), OA_INPUT_FX_FD=str(fx),
                       OA_LIVE_LANES="4", OA_LIVE_KEYS="1176", OPEN_APOLLO_LIVE_SESSION="insert-" + "7" * 24)
            lease.enter_context(patch.dict(os.environ, env, clear=True))
            with patch.object(panel_audio.struct, "unpack",
                              side_effect=[(999, 0, 0), (os.getppid(), os.geteuid(), 0)]):
                binding = panel_audio.insert_connection(7, lease)
            self.assertNotIn("OA_INPUT_FX_FD", os.environ)
            session = panel_audio.Supervisor(self.root, Mock(), unity=True, desktop=Mock())
            self.assertNotIn("OA_INPUT_FX_FD", session.graph_env)
            session.launch = Mock()
            session.start_pcm("test", Mock(), Mock(), insert=binding)
            lease.enter_context(session.insert_status)
            launch = session.launch.call_args
            self.assertEqual(len(launch.args), 4)
            self.assertEqual(launch.kwargs["pass_fds"], (control, int(launch.args[3]), fx))
            self.assertEqual(launch.kwargs["env"]["OA_INPUT_FX_FD"], str(fx))
            self.assertEqual(owner.recv(1, socket.MSG_DONTWAIT), b"")

    def test_physical_insert_actions_follow_displayed_revision_and_receipts(self):
        self.provision_live()
        for suffix in ("live-4", "live-direct", "live-inputs"):
            (twin.profile.ROOT / ("desktop-" + suffix)).touch()
        self.assertFalse(twin.input_profile())  # user-owned installation
        self.replace(twin, "trusted", lambda path: path.lstat())

        def spawn(*args, env, pass_fds, **kwargs):
            self.assertEqual(pass_fds[-1], int(env["OA_INPUT_FX_FD"]))
            self.fx = socket.socket(fileno=os.dup(pass_fds[-1]))
            self.fx.setblocking(False)
            self.addCleanup(self.fx.close)
            return self.spawn(*args, env=env, pass_fds=pass_fds[:-1], **kwargs)

        twin.sp.Popen.side_effect = spawn
        window = console.Window(SimpleNamespace(stdin=io.BytesIO()))
        device = Mock()
        device.check.return_value = {k: dict(selected=True, volume=[65536]*2, muted=False, elsewhere=0)
                                     for k in ("sink", "source")}

        def actions():
            self.assertEqual(window.revision, 1)
            yield "desktop-0 input-fx 0 1176-rec"
            self.route = "input1"
            self.advance(.1)
            yield "desktop-1 input-fx 0 1176-rec"
            with self.assertRaises(BlockingIOError):
                self.fx.recv(16)
            self.assertEqual(window.revision, 2)
            yield "desktop-2 input-fx 1 1176-mon"
            self.assertEqual(self.fx.recv(16), struct.pack("=III", 4, 1, 65536 + 14))
            self.assertIsNone(window.last["input_fx"][1]["active"])
            self.assertTrue(window.last["input_fx"][1]["reason"])
            self.assertEqual(window.last["input_fx"][1]["state"], "pending")
            self.assertNotIn("state", window.last["input_fx"][0])
            self.fx.send(struct.pack("=III", 0x80000004, 1, 0))
            yield "desktop-3 input-fx 1 off"
            self.assertEqual(window.last["input_fx"][1]["active"], "1176-mon")
            yield "desktop-4 input-fx 1 1176-rec"
            with self.assertRaises(BlockingIOError):
                self.fx.recv(16)
            self.assertEqual(window.revision, 4)
            yield "desktop-4 input-fx 1 off"
            self.assertEqual(self.fx.recv(16), struct.pack("=III", 5, 2, 65536 + 14))
            self.fx.close()
            self.route = "off"
            self.advance(.1)
            yield "desktop-5 input-fx 0 1176-rec"
            self.assertTrue(window.last["input_fx"][1]["unknown"])
            self.assertEqual(window.last["input_fx"][1]["active"], "1176-mon")
            yield "desktop-1 stop"

        steps = actions()

        def read(timeout):
            window.buffer = (next(steps) + "\n").encode()
            return console.Window.read(window, timeout)

        def drain(seconds):
            (self.folder / "controls-idle").touch()
            self.advance(seconds)

        window.read = read
        with self.session() as audio:
            with patch.object(console, "time", twin.time), patch.object(twin.time, "sleep", drain):
                console.interact(window, device, audio)
            self.assertEqual(device.check.call_count, 1)
            audio.clear_sends()
        twin.sp.run.assert_not_called()

    def test_input_fx_interlocks_and_lost_receipt(self):
        self.replace(twin, "input_profile", Mock(return_value=True))
        owner, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with owner, peer:
            fx = twin.InputFx(owner)
            text = panel(1)
            jack = text.replace("hiz1 0", "hiz1 1")
            fx.update(twin.decode(jack)[1], jack)
            self.assertTrue(fx.slot(0, True)["reason"])
            self.assertIsNone(fx.slot(1, True)["reason"])
            fx.chains[0] = [twin.oa_strip.Insert("1176-rec", False, None)]
            fx.update(twin.decode(jack)[1], jack)
            self.assertIsNone(fx.slot(0, True)["reason"])  # Removal still available.
            fx.chains[0] = []
            for blocked in (text.replace("link 0", "link 1"),
                            text.replace("busy 0", "busy 1"), panel(1, "changing"), panel(1, "on")):
                fx.update(twin.decode(blocked)[1], blocked)
                for i in range(2):
                    fx.request(f"input-fx {i} 1176-rec")
                    self.assertTrue(fx.slot(i, True)["reason"])
            fx.update(twin.decode(text)[1], text)
            for action in ("input-fx 0 off", "input-fx 2 1176-rec", "input-fx 0 1176", "input-fx 00 1176-mon"):
                fx.request(action)
            fx.request("input-fx 0 1176-rec")
            fx.request("input-fx 1 1176-mon")
            self.assertEqual(peer.recv(16, socket.MSG_DONTWAIT), struct.pack("=III", 4, 1, 13))
            with self.assertRaises(BlockingIOError):
                peer.recv(16, socket.MSG_DONTWAIT)
            peer.send(struct.pack("=III", 0x80000004, 1, 1))
            fx.poll()
            self.assertIsNone(fx.slot(0, True)["active"])
            self.assertIn("declined", fx.slot(0, True)["reason"])
            self.assertEqual(fx.slot(0, True)["state"], "declined")
            self.advance(3)
            fx.request("input-fx 0 1176-rec")
            self.assertEqual(peer.recv(16, socket.MSG_DONTWAIT), struct.pack("=III", 4, 2, 13))
            peer.send(struct.pack("=III", 0x80000004, 1, 0))
            fx.poll()
            self.assertTrue(fx.slot(0, True)["unknown"])
            self.assertEqual(owner.fileno(), -1)

    def test_input_fx_full_capacity_keeps_channel_and_other_input_available(self):
        self.replace(twin, "input_profile", Mock(return_value=True))
        owner, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with owner, peer:
            fx = twin.InputFx(owner)
            text = panel(1)
            fx.update(twin.decode(text)[1], text)
            fx.request("input-fx 0 1176-rec")
            self.assertEqual(peer.recv(16, socket.MSG_DONTWAIT), struct.pack("=III", 4, 1, 13))
            peer.send(struct.pack("=III", 0x80000004, 1, 3))
            fx.poll()
            self.assertEqual(fx.slot(0, True)["reason"], "Insufficient DSP capacity")
            self.assertIsNone(fx.slot(0, True)["active"])
            self.assertIsNone(fx.slot(1, True)["reason"])
            self.assertGreaterEqual(fx.peer.fileno(), 0)

    def test_input_fx_confirmed_removal_and_revoked_permission(self):
        authorize = self.replace(twin, "input_profile", Mock(return_value=True))
        owner, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with owner, peer:
            fx = twin.InputFx(owner)
            text = panel(1)
            fx.update(twin.decode(text)[1], text)
            for seq, op, key in [(1, 4, "1176-rec"), (2, 5, "off")]:
                fx.request("input-fx 0 " + key)
                self.assertEqual(peer.recv(16, socket.MSG_DONTWAIT), struct.pack("=III", op, seq, 13))
                self.assertEqual(fx.slot(0, True)["active"], None if op == 4 else "1176-rec")
                peer.send(struct.pack("=III", 0x80000000 | op, seq, 0))
                fx.update(twin.decode(text)[1], text)
                self.assertEqual(fx.slot(0, True)["active"], "1176-rec" if op == 4 else None)
                if op == 4:
                    text = panel(2, "input1")
                    fx.update(twin.decode(text)[1], text)
                    fx.request("input-fx 0 off")
                    with self.assertRaises(BlockingIOError):
                        peer.recv(16, socket.MSG_DONTWAIT)
                    text = panel(3)
                    fx.update(twin.decode(text)[1], text)
            authorize.return_value = False
            fx.request("input-fx 0 1176-mon")
            self.assertEqual(peer.recv(16, socket.MSG_DONTWAIT), b"")

    def test_input_fx_queued_behind_a_daw_load_waits_for_the_broker(self):
        self.replace(twin, "input_profile", Mock(return_value=True))
        owner, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with owner, peer:
            fx = twin.InputFx(owner)
            text = panel(1)
            fx.update(twin.decode(text)[1], text)
            fx.request("input-fx 0 1176-rec")
            self.advance(60)
            fx.poll()
            self.assertEqual(fx.slot(0, True)["state"], "pending")
            self.assertIsNone(fx.slot(0, True)["active"])
            self.assertEqual(peer.recv(16, socket.MSG_DONTWAIT), struct.pack("=III", 4, 1, 13))
            peer.send(struct.pack("=III", 0x80000004, 1, 0))
            fx.update(twin.decode(text)[1], text)
            self.assertEqual(fx.slot(0, True)["active"], "1176-rec")
            self.assertNotIn("state", fx.slot(0, True))

    def test_physical_editors_require_their_installation_and_confirmed_input(self):
        self.replace(twin, "trusted", lambda path: path.lstat())
        self.replace(twin, "input_profile", Mock(return_value=True))
        markers = twin.profile.ROOT
        markers.mkdir()
        (markers / "desktop-1176").touch()
        text = panel(1)
        decoded = twin.decode(text)[1]
        for marker, key, code, name, positions in (
            (None, "1176-rec", 13, "1176LN Legacy · REC", None),
            ("live-controls", "1176-mon", 14, "1176LN Legacy · MON",
             [16384, 20480, 16384, 21823, 0]),
            ("neve88legacy", "neve88legacy-rec", 17, "Neve 88RS Legacy · REC",
             [16384, 16384, 16384, 16384, 0]),
            ("neve88", "neve88-mon", 20, "Neve 88RS · MON",
             [16384, 16384, 16384, 16384, 0]),
        ):
            if marker:
                (markers / ("desktop-" + marker)).touch()
            owner, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            with self.subTest(key=key), owner, peer:
                fx = twin.InputFx(owner)
                fx.update(decoded, text)
                initial = fx.slot(1, True)
                self.assertIsNone(initial["active"])
                self.assertNotIn("editor", initial)
                self.assertIn(dict(id=key, name=name), initial["choices"])
                if marker in (None, "live-controls"):
                    self.assertFalse(any(c["id"].startswith("neve") for c in initial["choices"]))
                fx.request("input-fx 1 " + key)
                self.assertEqual(peer.recv(16, socket.MSG_DONTWAIT), fx.packet.pack(4, 1, 65536 + code))
                self.assertNotIn("editor", fx.slot(1, True))
                peer.send(fx.packet.pack(0x80000004, 1, 0))
                fx.update(decoded, text)
                slot = fx.slot(1, True)
                self.assertEqual(slot["active"], key)
                self.assertEqual(slot.get("editor", {}).get("positions"), positions)
                self.assertNotIn("editor", fx.slot(1, False))
                if marker not in ("neve88legacy", "neve88"):
                    continue
                fx.request("input-control 1 1 meter")
                fx.request("input-control 1 1 set 0 16512")
                with self.assertRaises(BlockingIOError):
                    peer.recv(16, socket.MSG_DONTWAIT)
                fx.request("input-control 1 1 set 4 1")
                self.assertEqual(peer.recv(16, socket.MSG_DONTWAIT),
                                 fx.packet.pack(6, 2, code << 20 | 1 << 19 | 4 << 16 | 1))
                peer.send(fx.packet.pack(0x80000006, 2, fx.confirmed | 1))
                fx.poll()
                self.assertEqual(fx.slot(1, True)["editor"]["positions"][4], 1)
                permission = markers / ("desktop-" + marker)
                permission.unlink()
                fx.request("input-control 1 1 set 4 0")
                with self.assertRaises(BlockingIOError):
                    peer.recv(16, socket.MSG_DONTWAIT)
                blocked = fx.slot(1, True)
                self.assertEqual(blocked["editor"]["reason"], "Controls unavailable")
                self.assertEqual(blocked["active"], key)
                self.assertIsNone(blocked["reason"])
                permission.touch()
                for op, ticket, choice in ((5, 3, "off"), (4, 4, key)):
                    fx.request("input-fx 1 " + choice)
                    self.assertEqual(peer.recv(16, socket.MSG_DONTWAIT), fx.packet.pack(op, ticket, 65536 + code))
                    peer.send(fx.packet.pack(0x80000000 | op, ticket, 0))
                    fx.update(decoded, text)
                self.assertEqual(fx.slot(1, True)["editor"]["generation"], 4)
                fx.request("input-control 1 1 set 4 1")
                with self.assertRaises(BlockingIOError):
                    peer.recv(16, socket.MSG_DONTWAIT)

    def test_physical_1176_meter_expiry_and_queued_set_receipts(self):
        self.replace(twin.InputFx, "installed", Mock(side_effect=lambda marker: marker in ("live-controls", "1176")))
        self.replace(twin, "input_profile", Mock(return_value=True))
        owner, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with owner, peer:
            fx = twin.InputFx(owner)
            text = panel(1)
            decoded = twin.decode(text)[1]
            fx.update(decoded, text)
            fx.request("input-fx 0 1176-rec")
            self.assertEqual(peer.recv(16, socket.MSG_DONTWAIT), fx.packet.pack(4, 1, 13))
            peer.send(fx.packet.pack(0x80000004, 1, 0))
            fx.update(decoded, text)
            before = fx.slot(0, True)["editor"]
            self.assertEqual(before["generation"], 1)
            self.assertIsNone(before["needle"])

            fx.request("input-control 0 2 set 0 16448")
            fx.request("input-control 0 1 meter")
            self.assertEqual(peer.recv(16, socket.MSG_DONTWAIT), fx.packet.pack(7, 2, 13 << 20))
            fx.request("input-control 0 1 set 0 16448")
            self.assertTrue(fx.slot(0, True)["editor"]["pending"])
            fx.request("input-control 0 1 set 1 16512")
            fx.request("input-fx 0 off")
            with self.assertRaises(BlockingIOError):
                peer.recv(16, socket.MSG_DONTWAIT)
            peer.send(fx.packet.pack(0x80000007, 2, fx.confirmed | 32768))
            fx.update(decoded, text)
            self.assertEqual(peer.recv(16, socket.MSG_DONTWAIT), fx.packet.pack(6, 3, 13 << 20 | 16448))
            waiting = fx.slot(0, True)["editor"]
            self.assertEqual((waiting["needle"], waiting["sample"]), (32768, 2))
            self.assertNotIn("state", fx.slot(0, True))
            self.assertTrue(waiting["pending"])
            self.assertEqual(waiting["positions"], before["positions"])
            self.advance(.76)
            self.assertIsNone(fx.slot(0, True)["editor"]["needle"])

            fx.request("input-control 0 1 set 0 16512")
            peer.send(fx.packet.pack(0x80000006, 3, fx.confirmed | 16448))
            fx.update(decoded, text)
            self.assertEqual(peer.recv(16, socket.MSG_DONTWAIT), fx.packet.pack(6, 4, 13 << 20 | 16512))
            peer.send(fx.packet.pack(0x80000006, 4, 1))
            fx.update(decoded, text)
            refused = fx.slot(0, True)
            self.assertEqual(refused["active"], "1176-rec")
            self.assertFalse(refused["editor"]["pending"])
            self.assertEqual(refused["editor"]["positions"][0], 16448)
            self.assertEqual(refused["editor"]["reason"], "Change declined")
            self.assertIsNone(refused["reason"])
            self.assertNotIn("state", refused)
            self.assertEqual(before["positions"][0], 16384)

            self.advance(3)
            for ticket, result in ((5, fx.confirmed | 12345), (6, 1)):
                fx.request("input-control 0 1 meter")
                self.assertEqual(peer.recv(16, socket.MSG_DONTWAIT), fx.packet.pack(7, ticket, 13 << 20))
                peer.send(fx.packet.pack(0x80000007, ticket, result))
                fx.update(decoded, text)
                editor = fx.slot(0, True)["editor"]
                self.assertEqual(editor["needle"], 12345 if ticket == 5 else None)
                self.assertIsNone(editor["reason"])
            fx.request("input-control 0 1 set 0 16512")
            self.assertEqual(peer.recv(16, socket.MSG_DONTWAIT), fx.packet.pack(6, 7, 13 << 20 | 16512))
            peer.shutdown(socket.SHUT_WR)
            fx.update(decoded, text)
            self.assertTrue(fx.slot(0, True)["unknown"])
            self.assertNotIn("editor", fx.slot(0, True))
            self.assertEqual(peer.recv(16, socket.MSG_DONTWAIT), b"")

    def test_failed_grant_check_on_a_meter_tick_does_not_drop_the_insert(self):
        grants = Mock(return_value=True)
        profile = Mock(return_value=True)
        self.replace(twin.InputFx, "installed", grants)
        self.replace(twin, "input_profile", profile)
        owner, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with owner, peer:
            fx = twin.InputFx(owner)
            text = panel(1)
            decoded = twin.decode(text)[1]
            fx.update(decoded, text)
            fx.request("input-fx 0 1176-rec")
            peer.recv(16, socket.MSG_DONTWAIT)
            peer.send(fx.packet.pack(0x80000004, 1, 0))
            fx.update(decoded, text)
            for ticket, denied in enumerate((profile, grants), start=2):
                fx.request("input-control 0 1 meter")
                self.assertEqual(peer.recv(16, socket.MSG_DONTWAIT), fx.packet.pack(7, ticket, 13 << 20))
                peer.send(fx.packet.pack(0x80000007, ticket, fx.confirmed | 1024))
                fx.update(decoded, text)
                self.assertEqual(fx.slot(0, True)["editor"]["needle"], 1024)
                denied.return_value = False
                fx.request("input-control 0 1 meter")
                denied.return_value = True
                editor = fx.slot(0, True)["editor"]
                self.assertIsNone(editor["needle"])
                self.assertIsNone(editor["reason"])
                self.assertEqual(fx.sequence, ticket)
                with self.assertRaises(BlockingIOError):
                    peer.recv(16, socket.MSG_DONTWAIT)
            fx.request("input-fx 0 off")
            self.assertEqual(peer.recv(16, socket.MSG_DONTWAIT), fx.packet.pack(5, 4, 13))

    def test_meter_frames_do_not_discard_a_menu_click_or_retarget_it(self):
        window = console.Window(SimpleNamespace(stdin=io.BytesIO()))
        window.show("starting")
        for sample, needle in ((0, None), (2, 20000), (2, None)):
            editor = dict(generation=1, sample=sample, needle=needle)
            window.show("ready", input_fx=[dict(active="1176-rec", editor=editor)])
        window.buffer = b"desktop-2 input-fx 0 off\n"
        self.assertEqual(window.read(), "input-fx 0 off")
        window.show("ready", input_fx=[dict(active="1176-rec", editor=dict(editor, generation=2))])
        window.buffer = b"desktop-2 input-fx 0 off\n"
        self.assertIsNone(window.read())

    def test_window_rejects_revisions_from_an_earlier_input_session(self):
        window = console.Window(SimpleNamespace(stdin=io.BytesIO()))
        action = "input-control 0 1 set 0 16448"
        window.show("starting")
        window.show("ready")
        window.show("ready", volume=75)
        window.buffer = f"desktop-2 {action}\ndesktop-2 input-fx 0 off\n".encode()
        self.assertEqual(window.read(), action)
        self.assertIsNone(window.read())
        window.show("closed")
        window.show("starting")
        window.show("ready")
        window.buffer = f"desktop-3 {action}\ndesktop-6 {action}\n".encode()
        self.assertIsNone(window.read())
        self.assertEqual(window.read(), action)

    def test_input_fx_ambiguous_malformed_or_lost_reply_never_retries(self):
        self.replace(twin, "input_profile", Mock(return_value=True))
        for reply in (struct.pack("=III", 0x80000004, 1, 2), struct.pack("=III", 0x80000005, 1, 0),
                      struct.pack("=III", 0x80000004, 1, 0) + b"!", b"short", None):
            owner, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            with self.subTest(reply=reply), owner, peer:
                fx = twin.InputFx(owner)
                text = panel(1)
                fx.update(twin.decode(text)[1], text)
                fx.request("input-fx 1 1176-rec")
                self.assertEqual(peer.recv(16, socket.MSG_DONTWAIT), struct.pack("=III", 4, 1, 65536 + 13))
                if reply is None:
                    peer.shutdown(socket.SHUT_WR)
                else:
                    peer.send(reply)
                fx.poll()
                self.assertTrue(fx.slot(1, True)["unknown"])
                fx.request("input-fx 1 1176-rec")
                self.assertEqual(peer.recv(16, socket.MSG_DONTWAIT), b"")

    def test_one_live_worker_gets_only_the_matched_titles_and_lifecycle_fd(self):
        names = "1176,gray,eqpst"
        name = "insert-" + "7" * 24
        owner, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        env = dict(OA_INSERT_KEY="live", OA_INSERT_CONTROL=str(peer.fileno()),
                   OA_LIVE_KEYS=names, OPEN_APOLLO_LIVE_SESSION=name)
        with owner, peer, ExitStack() as lease, patch.dict(os.environ, env, clear=True):
            for bad in ("", "gray", "1176,gray,gray", "1176,other", "1176,live"):
                with self.subTest(bad=bad), patch.dict(os.environ, OA_LIVE_KEYS=bad), \
                        self.assertRaisesRegex(ValueError, "invalid live DAW titles"):
                    panel_audio.insert_connection(7, lease)
            # Emulate the inherited root-owned lifecycle socket only.
            fd = peer.detach()
            for lanes in ("0", "2", "3"):
                with patch.dict(os.environ, OA_LIVE_LANES=lanes), \
                        self.assertRaisesRegex(ValueError, "invalid live DAW lane"):
                    panel_audio.insert_connection(7, lease)
            os.environ["OA_LIVE_LANES"] = "2"
            os.environ["OA_LIVE_KEYS"] = "1176,gray"
            with patch.object(panel_audio.struct, "unpack", return_value=(999, 0, 0)):
                binding = panel_audio.insert_connection(7, lease)
            session = panel_audio.Supervisor(self.root, Mock(), unity=True, desktop=Mock())
            session.launch = Mock()
            session.start_pcm("test", Mock(), Mock(), insert=binding)
            lease.enter_context(session.insert_status)
            session.launch.assert_called_once()
            launch = session.launch.call_args
            self.assertEqual(launch.args[0].name, "oa-live-desktop")
            self.assertEqual(launch.kwargs["env"]["OPEN_APOLLO_LIVE_SESSION"], name)
            self.assertEqual(launch.kwargs["env"]["OA_LIVE_KEYS"], "1176,gray")
            self.assertEqual(launch.kwargs["env"]["OA_LIVE_LANES"], "2")
            self.assertNotIn("OA_INSERT_CONTROL", launch.kwargs["env"])
            self.assertEqual(launch.kwargs["pass_fds"][0], fd)
            self.assertIs(session.players["c"], session.players["p"])

    def test_installed_insert_defaults_on_without_overriding_tracking_choice(self):
        self.enable_insert()
        preference = self.root / "preferences/open-apollo/desktop-1176"
        self.assertFalse(preference.exists())
        self.assertFalse(twin.legacy1176(False))
        with self.session() as audio:
            self.assertIsNone(audio.legacy1176_active)
            self.assertEqual(self.commands[0], "prepare")
        self.assertFalse(twin.legacy1176())
        self.assertTrue(twin.legacy1176(True))
        # A stale preference cannot opt in an ordinary service installation.
        (twin.profile.ROOT / "desktop-1176").unlink()
        self.assertIsNone(twin.legacy1176())

    def test_incomplete_or_unrecognized_profile_does_not_opt_in(self):
        self.enable_insert()
        with patch.object(twin, "INSERT_BRIDGE", self.root / "missing"):
            self.assertIsNone(twin.legacy1176())
        twin.legacy1176(False)
        (self.root / "preferences/open-apollo/desktop-1176").write_text("corrupt")
        self.assertFalse(twin.legacy1176())

    def test_integrated_insert_lifetime(self):
        self.enable_insert()
        locator = self.root / "1176.active"
        with self.session() as audio:
            self.assertRegex(audio.insert, "^insert-[0-9a-f]{24}$")
            self.assertEqual(self.commands, ["prepare-1176", "load", "isolate", "start",
                                             "grant", "revoke", "ping", "activate"])
            self.assertEqual(locator.read_text(), f"{os.geteuid()} {audio.insert}\n")
            self.advance(.1)
            audio.clear_sends()
        self.assertFalse(locator.exists())
        self.assertEqual(self.commands[-3:], ["quiesce", "stop", "remove"])

    def test_default_insert_cold_clock_refusal_never_retries_as_stereo(self):
        self.enable_insert()

        def refuse_clock(name):
            self.command(name)
            if name == "start":
                raise RuntimeError("44.1 kHz change disabled, idle driver removed")

        with patch.object(twin, "connection", lambda cancelled: nullcontext(refuse_clock)):
            with self.assertRaisesRegex(RuntimeError, "idle driver removed"), self.session():
                self.fail("unexpected launch")
        self.assertEqual(self.commands, ["prepare-1176", "load", "isolate", "start"])
        self.assertFalse((self.root / "1176.active").exists())

    def test_idle_insert_retirement_consumes_the_attachment(self):
        self.enable_insert()

        def refuse(name):
            if name == "start":
                self.commands.append(name)
                (self.dev / "driver").unlink()
                raise RuntimeError("Twin service failed at start")
            return self.command(name)

        with patch.object(twin, "connection", lambda cancelled: nullcontext(refuse)):
            with self.assertRaisesRegex(RuntimeError, "failed at start"), self.session():
                self.fail("unexpected launch")
        self.assertFalse(self.backend.in_use())
        self.assertTrue(self.backend.used(self.root))
        window = Mock()
        with patch.object(self.backend, "available", return_value=True):
            console.connect(window, self.backend, self.root, SimpleNamespace())
        window.show.assert_called_once_with("detected", detail="power")
        self.assertEqual(self.commands, ["prepare-1176", "load", "isolate", "start"])

    def test_inactive_at_activation_never_advertises_the_insert(self):
        self.enable_insert()

        def decline(name):
            result = self.command(name)
            return False if name == "activate" else result

        with patch.object(twin, "connection", lambda cancelled: nullcontext(decline)), self.session() as audio:
            self.assertFalse((self.root / "1176.active").exists())
            self.assertIsNone(audio.publication)
            self.advance(.1)
            audio.clear_sends()
        self.assertEqual(self.commands[-3:], ["quiesce", "stop", "remove"])

    def test_inactive_insert_removes_locator_but_keeps_stereo(self):
        self.enable_insert()
        window, device = Mock(quitting=False), Mock()
        device.check.return_value = {k: dict(selected=True, volume=[65536, 65536], muted=False, elsewhere=0)
                                     for k in ("sink", "source")}

        def action(timeout):
            if window.show.call_count == 1:
                self.advance(3.1)
                return None
            return "stop"

        def drain(seconds):
            (self.folder / "controls-idle").touch()
            self.advance(seconds)

        window.read.side_effect = action
        with self.session() as audio:
            with patch.object(audio, "request", return_value=False) as service, \
                    patch.object(console, "time", twin.time), patch.object(twin.time, "sleep", drain):
                console.interact(window, device, audio)
                service.assert_called_once_with("ping")
            self.assertEqual([msg.kwargs["legacy1176"] for msg in window.show.call_args_list],
                             [True, False])
            self.assertFalse((self.root / "1176.active").exists())
            audio.clear_sends()
        self.assertEqual(self.commands[-3:], ["quiesce", "stop", "remove"])

    def test_unpublished_insert_start_failure_requests_checked_retirement(self):
        self.enable_insert()
        def failed(*args, **kwargs):
            child = self.spawn(*args, **kwargs)
            (self.folder / "ready").unlink()
            child.poll.return_value = 1
            return child
        twin.sp.Popen.side_effect = failed
        with self.assertRaisesRegex(RuntimeError, "stereo startup failed"), self.session():
            self.fail("unexpected launch")
        self.assertEqual(self.commands[-2:], ["revoke", "abort"])
        self.assertFalse((self.root / "1176.active").exists())

    def test_failed_publication_drains_bound_insert(self):
        self.enable_insert()
        with patch("vst3_1176.published_session", side_effect=FileExistsError("locator")):
            with self.assertRaisesRegex(FileExistsError, "locator"), self.session():
                self.fail("unexpected launch")
        self.assertEqual(self.commands[-3:], ["activate", "quiesce", "abort"])

    def test_session_orders_access_and_stop(self):
        with self.session() as audio:
            self.assertIs(audio, self.backend)
            self.assertIsNone(audio.legacy1176_active)
            self.assertNotEqual(audio.native.fileno(), -1)
            audio.native.sendall(b"A")
            self.assertEqual(self.peer.recv(2, socket.MSG_DONTWAIT), b"A")
            self.assertEqual(self.commands, ["prepare", "load", "isolate", "start", "grant", "revoke", "ping"])
            permission = self.folder / twin.LINE_PERMISSION
            self.assertFalse(permission.exists())

            def drain(seconds):
                self.assertFalse(permission.exists())
                self.assertTrue((self.folder / "controls-closing").exists())
                (self.folder / "controls-idle").touch()
                self.advance(seconds)

            with patch.object(twin.time, "sleep", drain), audio.controls():
                self.assertTrue(permission.is_file())
            self.assertFalse(permission.exists())
            audio.clear_sends()
        twin.sp.run.assert_not_called()
        self.assertEqual(self.commands[-2:], ["stop", "remove"])
        self.child.stdin.close.assert_called_once()
        self.assertEqual(audio.native.fileno(), -1)
        self.assertTrue(self.backend.used(self.root))

    def test_period_stall_with_ready_file_keeps_lease(self):
        with self.assertRaisesRegex(ValueError, "stalled PCM"), self.session() as audio:
            path = self.proc / "period_irq"
            previous = path.read_text()
            self.advance(4)
            path.write_text(previous)
            audio.check()
        self.assertNotIn("stop", self.commands)

    def test_missing_private_ports_shuts_down_only_a_healthy_bridge(self):
        def timeout():
            self.advance(11)
            raise console.DesktopPortsUnavailable("missing private port")

        device = MagicMock(adapters={})
        device.__enter__.side_effect = timeout
        window = Mock()
        window.reporting.return_value = nullcontext()
        window.stopping.return_value = False
        options = SimpleNamespace(pipewire_prefix=None, pactl="unused", monitor=self.root / "monitor.sock")
        with patch.object(console, "Desktop", return_value=device), \
                patch.object(console, "inhibit_sleep", nullcontext), \
                patch.object(self.backend, "available", return_value=True):
            console.connect(window, self.backend, self.root, options)
        self.assertEqual(self.commands[-3:], ["ping", "stop", "remove"])
        self.assertEqual(self.commands.count("load"), 1)
        self.child.terminate.assert_called_once()
        self.child.stdin.close.assert_called_once()
        self.assertFalse(self.folder.exists())
        self.assertTrue(self.backend.used(self.root))
        window.show.assert_called_with("detected", detail="power")

    def test_unexpected_duplex_restart_keeps_lease(self):
        with self.assertRaisesRegex(ValueError, "transport restarted"), self.session() as audio:
            self.advance(4)
            self.periods(True, number=2)
            audio.check()
        self.assertNotIn("stop", self.commands)

    def test_cancel_before_load_does_not_consume_appearance(self):
        with self.session(lambda: True) as audio:
            self.assertIsNone(audio)
        self.assertEqual(self.commands, ["prepare"])
        self.assertFalse(self.backend.used(self.root))

    def test_unsupported_runtime_rejected_before_driver_access(self):
        twin.output.return_value = "Linked with libpipewire 1.0.4\n"
        with self.assertRaisesRegex(ValueError, "PipeWire"), self.session():
            self.fail("unexpected launch")
        self.assertEqual(self.commands, [])
        self.assertFalse(self.backend.used(self.root))

    def test_older_linked_runtime_rejected_before_driver_access(self):
        twin.output.return_value = "Compiled with libpipewire 1.0.5\nLinked with libpipewire 0.3.70\n"
        with self.assertRaisesRegex(ValueError, "PipeWire"), self.session():
            self.fail("unexpected launch")
        self.assertEqual(self.commands, [])

    def test_missing_desktop_socket_rejected_before_driver_access(self):
        with patch.object(Path, "is_socket", return_value=False), \
                self.assertRaisesRegex(ValueError, "local desktop runtime"), self.session():
            self.fail("unexpected launch")
        self.assertEqual(self.commands, [])

    def test_missing_tool_rejected_before_driver_access(self):
        twin.shutil.which.return_value = None
        with self.assertRaisesRegex(RuntimeError, "missing pw-dump"), self.session():
            self.fail("unexpected worker access")
        self.assertEqual(self.commands, [])

    def test_require_matching_installed_protocol(self):
        self.replace(twin.profile, "ROOT", self.root)
        self.replace(twin, "trusted", Mock())
        self.replace(twin, "BRIDGE", Mock())
        self.replace(twin.os, "access", Mock(return_value=True))
        self.replace(twin.os, "getuid", Mock(return_value=1234))
        self.replace(twin.os, "geteuid", Mock(return_value=1234))
        sock = self.replace(twin.profile, "SOCKET", Mock())
        sock.lstat.return_value = Mock(st_uid=1234, st_mode=stat.S_IFSOCK | 0o600)
        (self.root / "uid").write_text("1234")
        protocol = self.root / "protocol"
        self.assertFalse(self.backend.available())
        protocol.write_text("2")
        self.assertFalse(self.backend.available())
        protocol.write_text(twin.profile.PROTOCOL)
        self.assertTrue(self.backend.available())

    def test_lost_window_after_start_never_opens_pcms(self):
        with self.session(Mock(side_effect=[False, EOFError])) as audio:
            self.assertIsNone(audio)
        self.assertEqual(self.commands, ["prepare", "load", "isolate", "start", "stop", "remove"])
        twin.sp.Popen.assert_not_called()

    def test_appearance_changed_during_prepare(self):
        twin.initialized.return_value += 1
        with self.assertRaisesRegex(RuntimeError, "connection changed"), self.session():
            self.fail("unexpected launch")
        self.assertEqual(self.commands, ["prepare"])

    def test_launch_failure_still_revokes_without_unsafe_stop(self):
        native, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        twin.socket.socketpair.return_value = native, peer
        twin.sp.Popen.side_effect = OSError("no daemon")
        with self.assertRaisesRegex(OSError, "no daemon"), self.session():
            self.fail("unexpected launch")
        self.assertEqual(self.commands[-2:], ["grant", "revoke"])
        self.assertEqual((native.fileno(), peer.fileno()), (-1, -1))

    def test_stalled_daemon_startup_revokes_and_reaps_within_deadline(self):
        def stalled(*args, **kwargs):
            child = self.spawn(*args, **kwargs)
            (self.folder / "ready").unlink()
            self.launched = self.clock
            return child

        twin.sp.Popen.side_effect = stalled
        self.child.terminate.side_effect = lambda: self.assertAlmostEqual(self.clock - self.launched, 8, delta=.06)
        with self.assertRaisesRegex(RuntimeError, "stereo startup failed"), self.session():
            self.fail("unexpected launch")
        self.assertEqual(self.commands[-2:], ["grant", "revoke"])
        self.child.terminate.assert_called_once()
        self.child.wait.assert_called_once()
        self.assertEqual(self.backend.native.fileno(), -1)

    def test_unknown_fault_withdraws_permission_and_holds(self):
        with self.assertRaisesRegex(RuntimeError, "lost route"), self.session() as audio, audio.controls():
            raise RuntimeError("lost route")
        self.assertFalse(self.folder.exists())
        self.assertEqual(self.commands[-1], "ping")
        self.assertFalse(self.backend.detached)

    def test_changed_pcm_owner_blocks_stop_even_on_normal_exit(self):
        with self.assertRaisesRegex(RuntimeError, "PCM owner changed"), self.session() as audio:
            audio.pcm_owners.return_value = [self.root / "other", self.root / "playback"]
        self.assertEqual(self.commands[-1], "ping")
        self.child.wait.assert_called_once()

    def unplug(self):
        shutil.rmtree(self.dev)
        shutil.rmtree(self.proc)
        self.backend.raw.unlink()

    def test_detach_only_after_nodes_disappear_and_daemon_exits(self):
        with self.session() as audio:
            self.unplug()
            audio.nodes[0].touch()
            self.assertFalse(audio.removed())
            audio.nodes[0].unlink()
            self.assertTrue(audio.removed())
            raise RuntimeError("lost PCM")
        self.assertEqual(self.commands[-2:], ["ping", "detach"])
        self.assertTrue(self.backend.detached)
        self.child.wait.assert_called_once()

    def test_removal_during_startup_yields_no_audio(self):
        self.backend.pcm_owners.side_effect = self.unplug
        with self.session() as audio:
            self.assertIsNone(audio)
        self.assertEqual(self.commands[-2:], ["revoke", "detach"])
        self.assertTrue(self.backend.detached)

    def test_confirmed_detach_preserves_last_active_send(self):
        self.provision_live()
        with self.session() as audio:
            self.route = "input1"
            self.advance(.1)
            audio.check()
            self.unplug()
            audio.check()
        self.assertTrue(self.backend.detached)
        self.assertTrue(self.backend.monitor_uncertain)

    def test_detach_preserves_changing_send_despite_stale_mixer_generation(self):
        self.provision_live()
        with self.session() as audio:
            self.assertEqual(audio.check()[0]["direct_monitor"], "off")
            self.clock += .6
            self.mixer.write_text(panel(self.generation, "changing"))
            with self.assertRaisesRegex(RuntimeError, "stale Twin") as failure:
                audio.check()
            self.assertTrue(audio.last_send)
            self.unplug()
            raise failure.exception
        self.assertTrue(self.backend.detached)
        self.assertTrue(self.backend.monitor_uncertain)

    def test_confirmed_detach_of_idle_session_has_no_monitor_warning(self):
        self.provision_live()
        with self.session() as audio:
            self.unplug()
            audio.check()
        self.assertTrue(self.backend.detached)
        self.assertFalse(self.backend.monitor_uncertain)

    def test_missing_idle_confirmation_prevents_shutdown(self):
        with self.assertRaisesRegex(RuntimeError, "still in progress"), self.session() as audio, audio.controls():
            pass
        self.assertNotIn("stop", self.commands)

    def test_stalled_panel_after_stop_prevents_remove(self):
        def stalled(seconds):
            if self.commands[-1] == "stop":
                self.mixer.write_text(panel(self.generation, "unknown"))
            else:
                self.advance(seconds)

        with patch.object(twin.time, "sleep", stalled), self.assertRaisesRegex(RuntimeError, "stale Twin"):
            with self.session():
                pass
        self.assertEqual(self.commands[-1], "stop")

    def test_clear_each_confirmed_send_once(self):
        with self.session() as audio:
            self.route = "on"
            self.advance(.1)
            twin.output.return_value = json.dumps("a" * 32 + " desktop3 direct1 direct2")
            calls = []

            def clear(args, **kwargs):
                channel = args[args.index("input") + 1]
                self.assertEqual(args[-4:], ["direct", "off", "--socket", audio.monitor])
                calls.append(channel)
                self.route = "input2" if channel == "1" else "off"
                self.advance(.1)

            twin.sp.run.side_effect = clear
            audio.clear_sends()
            self.assertEqual(calls, ["1", "2"])

    def test_live_sends_clear_after_quiesce_before_pcm_stop(self):
        self.provision_live()
        with self.session() as audio:
            self.route = "input2"
            self.advance(.1)
            twin.output.return_value = json.dumps("a" * 32 + " desktop3 direct2")

            def clear(args, **kwargs):
                self.assertEqual(self.commands[-1], "quiesce")
                self.assertIsNone(audio.publication)
                self.assertTrue(audio.daemon.poll() is None)
                self.assertEqual(args[-5:], ["2", "direct", "off", "--socket", audio.monitor])
                self.route = "off"
                self.advance(.1)

            twin.sp.run.side_effect = clear
            audio.clear_sends()
            twin.sp.run.assert_called_once()
        self.assertEqual(self.commands[-3:], ["quiesce", "stop", "remove"])
        self.assertEqual(self.commands.count("quiesce"), 1)

    def test_failed_live_quiesce_never_clears_or_retries(self):
        self.provision_live()
        with self.assertRaisesRegex(RuntimeError, "monitoring may still be on.*Lower headphone") as failure, \
                self.session() as audio:
            self.route = "input1"
            self.advance(.1)
            request = audio.request

            def refuse(command):
                if command == "quiesce":
                    raise RuntimeError("uncertain quiesce")
                return request(command)

            audio.request = Mock(side_effect=refuse)
            audio.clear_sends()
        self.assertEqual(str(failure.exception.__cause__), "uncertain quiesce")
        self.assertTrue(audio.monitor_uncertain)
        audio.request.assert_called_once_with("quiesce")
        twin.sp.run.assert_not_called()
        self.assertNotIn("stop", self.commands)

    def test_send_enabled_between_last_off_and_lost_telemetry_warns(self):
        self.provision_live()
        with self.assertRaisesRegex(RuntimeError, "monitoring may still be on"), self.session() as audio:
            self.assertEqual(audio.check()[0]["direct_monitor"], "off")
            self.assertFalse(audio.monitor_uncertain)
            self.route = "input1"
            self.advance(.1)
            self.mixer.unlink()
            audio.clear_sends()
        twin.sp.run.assert_not_called()
        self.assertTrue(audio.monitor_uncertain)
        self.assertNotIn("stop", self.commands)

    def test_window_failure_between_off_poll_and_send_warns(self):
        self.provision_live()
        with self.assertRaisesRegex(RuntimeError, "window failed"), self.session() as audio, audio.controls():
            self.assertEqual(audio.check()[0]["direct_monitor"], "off")
            self.route = "input2"
            raise RuntimeError("window failed")
        self.assertTrue(self.backend.monitor_uncertain)
        twin.sp.run.assert_not_called()
        self.assertNotIn("stop", self.commands)

    def test_lost_live_off_receipt_warns_and_never_retries(self):
        self.provision_live()
        with self.assertRaisesRegex(RuntimeError, "monitoring may still be on"), self.session() as audio:
            self.route = "input2"
            self.advance(.1)
            twin.output.return_value = json.dumps("a" * 32 + " desktop3 direct2")
            twin.sp.run.side_effect = OSError("lost receipt")
            audio.clear_sends()
        twin.sp.run.assert_called_once()
        self.assertTrue(audio.monitor_uncertain)
        self.assertEqual(self.commands.count("quiesce"), 1)
        self.assertNotIn("stop", self.commands)

    def test_uncertain_clear_never_retries(self):
        with self.assertRaisesRegex(OSError, "lost receipt"), self.session() as audio:
            self.route = "on"
            self.advance(.1)
            twin.output.return_value = json.dumps("a" * 32 + " desktop3 direct1 direct2")
            twin.sp.run.side_effect = OSError("lost receipt")
            audio.clear_sends()
        twin.sp.run.assert_called_once()
        self.assertNotIn("stop", self.commands)

    def test_headphone_change_during_clear_does_not_invalidate_send_receipt(self):
        with self.session() as audio:
            self.route = "input1"
            self.advance(.1)
            twin.output.return_value = json.dumps("a" * 32 + " desktop3 direct1")

            def clear(*args, **kwargs):
                self.route = "off"
                self.advance(.1)
                self.mixer.write_text(self.mixer.read_text().replace("headphone raw 44", "headphone raw 45"))

            twin.sp.run.side_effect = clear
            audio.clear_sends()
        twin.sp.run.assert_called_once()

    def test_physical_mute_change_does_not_prevent_silencing_a_send(self):
        with self.session() as audio:
            self.route = "input1"
            self.advance(.1)

            def offer(*args):
                self.mixer.write_text(panel(self.generation, self.route, mute=0))
                return json.dumps("a" * 32 + " desktop3 direct1")

            def clear(*args, **kwargs):
                self.route = "off"
                self.advance(.1)

            twin.output.side_effect = offer
            twin.sp.run.side_effect = clear
            audio.clear_sends()
        twin.sp.run.assert_called_once()
        self.assertEqual(self.commands[-2:], ["stop", "remove"])

    def test_control_change_during_clear_prevents_dispatch(self):
        with self.assertRaisesRegex(RuntimeError, "panel changed"), self.session() as audio:
            self.route = "input1"
            self.advance(.1)

            def offer(*args):
                self.mixer.write_text(panel(self.generation, self.route, count=1))
                return json.dumps("a" * 32 + " desktop3 direct1")

            twin.output.side_effect = offer
            audio.clear_sends()
        twin.sp.run.assert_not_called()
        self.assertNotIn("stop", self.commands)

    def test_native_links_recheck_live_sends_without_private_graph(self):
        with self.session() as audio:
            twin.output.reset_mock()
            audio.check_links()
            self.mixer.write_text(panel(self.generation, "input1"))
            with self.assertRaisesRegex(RuntimeError, "unexpected startup send"):
                audio.check_links()
            twin.output.assert_not_called()
            self.advance(.1)
