# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the desktop owner without calling a service or desktop command."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import oa_console as console
from oa_desktop import Desktop, DesktopBusy, DesktopOffline

desktop_user = unittest.skipUnless(sys.platform == "linux" and os.geteuid() != 0, "Linux desktop account only")


def routes(output=True, input_=True, level=32768):
    return {kind: dict(selected=selected, volume=[level, level], muted=False, elsewhere=0)
            for kind, selected in (("sink", output), ("source", input_))}


class TestHeadless(unittest.TestCase):
    def setUp(self):
        self.reader, self.writer = os.pipe()
        self.addCleanup(os.close, self.reader)
        self.addCleanup(os.close, self.writer)
        self.window = console.Headless(self.writer)
        self.addCleanup(self.window.detach)

    def events(self):
        return [json.loads(line) for line in os.read(self.reader, 8192).splitlines()]

    def test_route_changes_and_disconnect_share_the_gui_lifecycle_without_meter_spam(self):
        self.window.show("starting", rate=48000)
        for value in (0, 1, 2):
            self.window.show("ready", input_selected=True, input_fx=[dict(needle=value)])
        self.window.show("ready", input_selected=False, input_fx=[])
        self.window.show("absent", detail="direct")
        self.window.show("absent")
        self.assertEqual(self.events(), [
            dict(phase="starting", rate=48000), dict(phase="ready", input_selected=True),
            dict(phase="ready", input_selected=False), dict(phase="absent", detail="direct")])
        self.assertFalse(self.window.quitting)
        self.assertFalse(self.window.failed)

    def test_slow_reader_does_not_hold_up_shutdown_or_replay_stale_status(self):
        with patch.object(console.select, "select", return_value=([], [], [])):
            self.window.show("ready")
            self.window.show("stopping")
            self.assertFalse(self.window.stopping())
        self.window.show("closed")
        self.assertEqual(self.events(), [dict(phase="closed")])

    def test_existing_owner_and_failed_start_are_terminal(self):
        for phase in ("observer", "error", "hold", "detected"):
            window = console.Headless(self.writer)
            window.show(phase)
            self.assertTrue(window.stopping())
            self.assertTrue(window.failed)

    @desktop_user
    def test_slow_session_observer_cannot_hold_up_the_owner_or_request_edits(self):
        with tempfile.TemporaryDirectory() as tmp, self.window.reporting(Path(tmp)):
            self.window.show("ready")
            with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as peer:
                peer.connect(str(Path(tmp) / console.SESSION))
                self.window.accept_reader()
                peer.send(b"desktop-1 stop\n")
                next(iter(self.window.readers)).setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
                for level in range(256):
                    self.window.show("ready", volume=level)
                self.assertFalse(self.window.readers)
                self.assertFalse(self.window.quitting)
                self.assertEqual(self.window.last, dict(phase="ready", volume=255))

    def test_daw_preference_failure_reports_json_without_claiming_audio(self):
        with patch("oa_console_twin.daw_preference", side_effect=ValueError("connected")), \
                patch.object(console, "runtime_directory") as runtime, \
                patch.object(console, "watch") as watch, patch("sys.stdout", new_callable=io.StringIO) as out:
            with self.assertRaises(SystemExit) as result:
                console.main(["--headless", "--daw", "off"])
            self.assertEqual(result.exception.code, 1)
            self.assertEqual(json.loads(out.getvalue()), dict(result="unavailable", message="connected"))
            runtime.assert_not_called()
            watch.assert_not_called()

    @desktop_user
    def test_attached_windows_cannot_stop_audio_or_reuse_buffered_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            monitor = Path(tmp) / "m-123456789abc.sock"
            view = monitor.parent / console.VIEW
            with self.window.listening(monitor):
                self.window.show("ready", rate=48000, input_fx=[])
                for payload in (b"desktop-1 input-fx 0 off\ndesktop-1 stop\n",
                                b"desktop-1 input-control 0 ", b"desktop-1 \xff\n"):
                    with socket.socket(socket.AF_UNIX) as peer:
                        peer.settimeout(.5)
                        peer.connect(str(view))
                        self.assertIsNone(self.window.read())
                        greeting, frame = peer.recv(8192).split(b"\n", 1)
                        self.assertEqual(greeting, monitor.name.encode())
                        self.assertEqual(json.loads(frame), dict(id=1, phase="ready", rate=48000,
                                                               input_fx=[], attached=True))
                        peer.sendall(payload)
                        self.assertIsNone(self.window.read())
                    self.assertFalse(self.window.stopping())
                    self.assertIsNone(self.window.viewer)
                    self.assertFalse(self.window.buffered_stop())
                    self.assertEqual(self.window.buffer, b"")
            self.assertFalse(view.exists())
            self.assertEqual(self.events(), [dict(phase="ready", rate=48000)])

    def test_slow_viewer_is_detached_without_losing_foreground_output(self):
        self.window.viewer, peer = socket.socketpair()
        with peer:
            self.window.viewer.setblocking(False)
            self.window.viewer.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
            for value in range(256):
                self.window.show("ready", input_fx=[dict(needle=value)])
                if self.window.viewer is None:
                    break
            self.assertIsNone(self.window.viewer)
            self.assertFalse(self.window.stopping())
            self.assertEqual(self.events(), [dict(phase="ready")])

    @desktop_user
    def test_renderer_reuses_panel_path_and_reads_first_frame_unmodified(self):
        with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as listener:
            folder = Path(tmp)
            self.assertIsNone(console.attach(folder))
            listener.bind(str(folder / console.VIEW))
            listener.listen(1)
            listener.settimeout(4)
            with ThreadPoolExecutor(max_workers=1) as pool:
                for name in (b"../m-123456789abc.sock", b"m-123456789abc.sock"):
                    query = pool.submit(console.attach, folder)
                    with listener.accept()[0] as conn:
                        conn.sendall(name + b'\n{"phase":"ready"}\n')
                    if name.startswith(b"."):
                        self.assertIsNone(query.result(1))
                        continue
                    peer, monitor = query.result(1)
                    with peer:
                        self.assertIsNone(peer.gettimeout())
                        self.assertEqual(monitor, folder / name.decode())
                        self.assertEqual(peer.recv(512), b'{"phase":"ready"}\n')

    @desktop_user
    def test_attached_menu_launch_hands_both_streams_to_the_renderer(self):
        with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as listener:
            root = Path(tmp)
            runtime = root / "open-apollo"
            runtime.mkdir(mode=0o700)
            monitor = runtime / "m-123456789abc.sock"
            listener.bind(str(runtime / console.VIEW))
            listener.listen(1)
            listener.settimeout(4)
            stub = root / "renderer"
            stub.write_text(f"#!{sys.executable}\n"
                            "import json, sys\n"
                            f"assert sys.argv[-2:] == ['--monitor-socket', {str(monitor)!r}]\n"
                            "frame = json.loads(input())\n"
                            "assert frame['attached']\n"
                            "print('desktop-%d input-fx 0 off' % frame['id'])\n")
            stub.chmod(0o700)
            # A failed attachment must never start actual discovery in this test.
            entry = "import oa_console as c; c.watch=lambda *_:exit(8); c.main()"
            env = dict(PATH=os.environ["PATH"], HOME=tmp, XDG_RUNTIME_DIR=tmp)
            with subprocess.Popen([sys.executable, "-B", "-c", entry, "--console", stub],
                                  cwd=Path(console.__file__).parent, env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
                try:
                    with listener.accept()[0] as peer:
                        peer.settimeout(4)
                        peer.sendall(monitor.name.encode() + b'\n{"id":37,"attached":true,"phase":"ready"}\n')
                        self.assertEqual(peer.recv(128), b"desktop-37 input-fx 0 off\n")
                    out, err = child.communicate(timeout=4)
                    self.assertEqual((child.returncode, out), (0, b""), err)
                finally:
                    if child.poll() is None:
                        child.kill()

    def test_attached_disconnected_preferences_only_accept_the_displayed_revision(self):
        self.window.viewer, peer = socket.socketpair()
        with peer:
            self.window.show("ready")
            peer.sendall(b"desktop-1 insert-next\n")
            self.assertIsNone(self.window.read())
            self.window.show("absent", daw="eqp")
            peer.sendall(b"desktop-1 insert-next\ndesktop-2 insert-next\n")
            self.assertIsNone(self.window.read())
            self.assertEqual(self.window.read(), "insert-next")
            self.window.show("absent", legacy1176=False)
            peer.sendall(b"desktop-3 legacy1176\n")
            self.assertEqual(self.window.read(), "legacy1176")


class TestOwner(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.runtime = Path(tmp.name)
        self.options = SimpleNamespace(pipewire_prefix=None, pactl="unused",
                                       monitor=self.runtime / "m-123456789abc.sock")
        self.window = Mock(quitting=False, last={})
        self.window.reporting.return_value = nullcontext()
        self.window.stopping.return_value = False
        self.backend = Mock(rate=48000, detached=False)
        self.backend.in_use.return_value = self.backend.used.return_value = False
        self.backend.open.return_value = nullcontext(None)
        self.device = MagicMock(left_muted=False, adapters={}, native=None)
        self.device.check.return_value = routes()
        self.backend.controls.return_value = nullcontext()

    def watch(self, times):
        def discover():
            nonlocal times
            times -= 1
            if times < 0:
                self.window.quitting = True
                return None
            return self.backend

        with patch.object(console, "Desktop", return_value=self.device), \
                patch.object(console, "inhibit_sleep", nullcontext):
            console.watch(self.window, discover, self.runtime, self.options)

    def test_wait_for_old_lease_service_and_idle_streams_before_one_attempt(self):
        self.backend.in_use.side_effect = [True, False, False, False, False]
        self.backend.available.side_effect = [False, True, True, True]
        self.device.preflight.side_effect = [DesktopOffline(), DesktopBusy(), None]
        self.watch(7)
        self.assertEqual(self.window.show.call_args_list, [
            call("hold"), call("error", detail="service"), call("error"), call("error", detail="busy"),
            call("starting", rate=48000), call("closed", detail=None)])
        self.backend.open.assert_called_once_with(
            self.runtime, None, console.PORT, self.window.stopping, self.options.monitor)

    def test_headless_stop_releases_sends_and_desktop_before_owned_audio(self):
        events = []
        with open(os.devnull, "wb") as stream:
            self.window = console.Headless(stream.fileno())
            self.backend.daw_status = {"active": True, "input_fx": []}
            endpoint = Mock()
            self.backend.controls.return_value = nullcontext(endpoint)
            def poll(active):
                self.assertTrue(active)
                events.append("fx")
                self.window.quitting = True  # as on SIGINT or SIGTERM
            endpoint.poll.side_effect = poll
            self.backend.clear_sends.side_effect = lambda: events.append("sends")
            self.device.__exit__.side_effect = lambda *_: events.append("desktop")
            lease = MagicMock()
            lease.__enter__.return_value = self.backend
            lease.__exit__.side_effect = lambda *_: events.append("audio")
            self.backend.open.return_value = lease
            self.watch(2)
        self.assertEqual(events, ["fx", "sends", "desktop", "audio"])
        self.assertEqual(self.window.last["phase"], "closed")
        self.assertFalse(self.window.failed)

    def test_unconfirmed_monitoring_is_visible_after_driver_hold(self):
        self.backend.monitor_uncertain = True
        self.backend.in_use.side_effect = [False, True]
        self.backend.open.side_effect = RuntimeError("unconfirmed direct send")
        with patch.object(console.traceback, "print_exc"):
            self.watch(1)
        self.window.show.assert_called_with("hold", detail="direct")

    def test_disconnect_warning_survives_preferences_until_next_session(self):
        window = console.Window(Mock(stdin=io.BytesIO()))
        window.show("absent", detail="direct")
        window.show("absent", live_inserts=True)
        self.assertEqual(window.last["detail"], "direct")
        window.show("starting")
        window.show("absent")
        self.assertNotIn("detail", window.last)

    def test_driver_hold_reports_uncertain_cli_phantom_even_with_direct_warning(self):
        self.backend.monitor_uncertain = self.backend.phantom_uncertain = True
        self.backend.in_use.side_effect = [False, True]
        self.backend.open.side_effect = RuntimeError("unconfirmed CLI 48V")
        with patch.object(console.traceback, "print_exc"):
            self.watch(1)
        self.window.show.assert_called_with("hold", detail="direct", phantom_uncertain=True)

    def test_clean_exit_does_not_confirm_a_pending_power_change(self):
        self.backend.phantom_fault = True
        self.watch(1)
        self.window.show.assert_called_with("error", phantom_uncertain=True)

    def test_busy_before_publication_closes_in_order_and_never_reloads(self):
        manager = MagicMock()
        manager.__enter__.return_value = self.backend
        self.backend.open.return_value = manager
        self.device.children = []
        self.device.__enter__.side_effect = DesktopBusy()
        self.watch(3)
        self.backend.open.assert_called_once()
        manager.__exit__.assert_called_once_with(None, None, None)
        self.window.show.assert_called_with("detected", detail="power")

    def test_closing_during_busy_notice_still_closes_backend_normally(self):
        manager = MagicMock()
        manager.__enter__.return_value = self.backend
        self.backend.open.return_value = manager
        self.device.children = []
        self.device.__enter__.side_effect = DesktopBusy()
        self.window.show.side_effect = [None, BrokenPipeError(), BrokenPipeError()]
        self.watch(3)
        manager.__exit__.assert_called_once_with(None, None, None)

    def test_unpublished_tunnel_failure_uses_checked_close_once(self):
        manager = MagicMock()
        manager.__enter__.return_value = self.backend
        self.backend.open.return_value = manager
        self.device.adapters = {}
        self.device.children = [Mock()]
        self.device.__enter__.side_effect = console.DesktopPortsUnavailable("missing port")
        self.watch(3)
        self.backend.open.assert_called_once()
        self.backend.check.assert_called_once_with(starting=True)
        self.backend.controls.assert_not_called()
        self.backend.clear_sends.assert_not_called()
        manager.__exit__.assert_called_once_with(None, None, None)
        self.window.show.assert_called_with("detected", detail="power")

    def test_published_or_unhealthy_tunnel_never_authorizes_checked_close(self):
        for published in (True, False):
            with self.subTest(published=published):
                manager = MagicMock()
                manager.__enter__.return_value = self.backend
                self.backend.open.return_value = manager
                self.device.adapters = {"sink": "adapter"} if published else {}
                self.device.__enter__.side_effect = console.DesktopPortsUnavailable("missing port")
                self.backend.check.side_effect = RuntimeError("lost backend")
                with patch.object(console, "Desktop", return_value=self.device), \
                        patch.object(console, "inhibit_sleep", nullcontext), \
                        self.assertRaisesRegex(RuntimeError, "missing port" if published else "lost backend"):
                    console.connect(self.window, self.backend, self.runtime, self.options)
                self.assertIsNotNone(manager.__exit__.call_args.args[0])

    def test_observer_does_not_retry_after_owner_leaves(self):
        with patch.object(console.fcntl, "flock", side_effect=[BlockingIOError, None]) as lock:
            self.watch(3)
        lock.assert_called_once()
        self.backend.open.assert_not_called()

    def test_both_defaults_optional_and_no_confirmation_on_stop(self):
        self.device.check.return_value = routes(False, False)
        self.window.read.side_effect = ["up", "stop"]
        console.run_session(self.window, self.device, self.backend)
        self.backend.check_links.assert_called_once()
        self.device.pact.assert_not_called()
        first = self.window.show.call_args_list[0]
        self.assertEqual(first.args[0], "ready")
        self.assertFalse(first.kwargs["output_selected"])
        self.assertFalse(first.kwargs["input_selected"])
        self.assertIsNone(first.kwargs["volume"])
        self.assertEqual(self.window.read.call_count, 2)
        self.window.show.assert_called_with("stopping")
        self.backend.clear_sends.assert_called_once()
        self.assertTrue(self.device.keep_defaults)

    def test_native_activation_after_both_checks_before_controls(self):
        order = Mock()
        context = self.backend.open.return_value = MagicMock()
        context.__enter__.return_value = self.backend
        order.stopped.return_value = False
        context.__exit__.side_effect = lambda *args: order.stopped()
        self.backend.native = object()
        self.window.read.return_value = "stop"
        order.attach_mock(self.device.check, "desktop")
        order.attach_mock(self.backend.check_links, "links")
        order.attach_mock(self.device.activate, "activate")
        order.attach_mock(self.backend.controls, "controls")
        order.attach_mock(self.device.retire_adapters, "retire")
        self.watch(1)
        self.assertIs(self.device.native, self.backend.native)
        self.assertEqual(order.mock_calls, [call.desktop(), call.links(), call.activate(),
                                           call.controls(), call.desktop(), call.stopped(), call.retire()])
        self.backend.clear_sends.assert_called_once()

    def test_failed_checks_never_open_native_gate(self):
        self.device.native = object()
        self.backend.check_links.side_effect = RuntimeError("unexpected startup send")
        with self.assertRaisesRegex(RuntimeError, "startup send"):
            console.run_session(self.window, self.device, self.backend)
        self.device.activate.assert_not_called()
        self.device.silence.assert_called_once()
        self.backend.controls.assert_not_called()

    def test_backend_without_native_socket_does_not_activate(self):
        del self.backend.native
        self.backend.open.return_value = nullcontext(self.backend)
        self.window.read.return_value = "stop"
        self.watch(1)
        self.assertIsNone(self.device.native)
        self.device.activate.assert_not_called()
        self.backend.clear_sends.assert_called_once()

    def test_lost_window_still_drains_controls_and_clears_sends(self):
        self.window.read.side_effect = EOFError()
        self.window.show.side_effect = [None, BrokenPipeError()]
        console.run_session(self.window, self.device, self.backend)
        self.assertTrue(self.window.quitting)
        self.backend.clear_sends.assert_called_once()
        self.device.silence.assert_not_called()

    def test_changed_defaults_do_not_move_streams_or_target_another_device(self):
        self.device.check.side_effect = [routes(), routes(False), routes(True, False)]
        console.ready(self.window, self.device, 48000)
        console.ready(self.window, self.device, 48000)
        console.ready(self.window, self.device, 48000)
        self.device.pact.assert_not_called()
        self.assertEqual(self.window.show.call_args.kwargs["volume"], 50)
        self.assertFalse(self.window.show.call_args.kwargs["input_selected"])

    def test_insert_status_distinguishes_stopped_from_ordinary_stereo(self):
        self.device.check.return_value = routes()
        console.ready(self.window, self.device, 48000)
        self.assertNotIn("legacy1176", self.window.show.call_args.kwargs)
        for active in (True, False):
            console.ready(self.window, self.device, 48000, active)
            self.assertIs(self.window.show.call_args.kwargs["legacy1176"], active)

    def test_amplification_and_balance_follow_the_os_without_forcing_a_mute(self):
        self.device.published = {"sink": (4, "11", None)}
        state = routes()
        state["sink"]["volume"] = [65536, 78643]
        self.device.check.return_value = state
        console.ready(self.window, self.device, 48000)
        status = self.window.show.call_args.kwargs
        self.assertEqual(status["volume"], 120)
        self.assertEqual(status["output_volume"], [100, 120])
        self.assertFalse(status["muted"])
        self.device.pact.assert_not_called()

    def test_legacy_volume_actions_do_not_change_the_os_mixer(self):
        self.device.check.return_value = routes()
        self.window.read.side_effect = ["up", "down", "mute", "unmute", "stop"]
        console.interact(self.window, self.device, self.backend)
        self.device.pact.assert_not_called()

    def test_lost_route_silences_the_session_without_issuing_hardware_commands(self):
        for removed in (True, False):
            with self.subTest(removed=removed):
                self.backend.removed.return_value = removed
                self.device.check.side_effect = RuntimeError("lost desktop")
                with self.assertRaisesRegex(RuntimeError, "lost desktop"):
                    console.run_session(self.window, self.device, self.backend)
                self.device.silence.assert_called_once()
                self.device.silence.reset_mock()
                if removed:
                    self.assertTrue(self.device.detached)
                self.device.detached = False
                self.backend.clear_sends.assert_not_called()
                self.window.read.assert_not_called()

    def test_unplug_while_clearing_sends_silences_routes_without_repeating_the_write(self):
        self.window.read.return_value = "stop"
        self.backend.clear_sends.side_effect = RuntimeError("lost readback")
        self.backend.removed.return_value = True
        with self.assertRaisesRegex(RuntimeError, "lost readback"):
            console.run_session(self.window, self.device, self.backend)
        self.backend.clear_sends.assert_called_once()
        self.device.silence.assert_called_once()
        self.backend.removed.assert_called_once_with(wait=True)
        self.assertTrue(self.device.detached)

    def test_insert_arrows_only_dispatch_for_the_displayed_revision(self):
        window = console.Window(Mock(stdin=io.BytesIO()))
        window.show("absent", daw="gray")
        window.buffer = b"desktop-1 insert-next\ndesktop-1 insert-next\ndesktop-2 insert-prev\n"
        self.assertEqual(window.read(), "insert-next")
        window.show("absent", daw="silver")
        self.assertIsNone(window.read())
        self.assertEqual(window.read(), "insert-prev")

    def test_stop_survives_volume_updates_but_not_reconnection(self):
        window = console.Window(Mock(stdin=io.BytesIO()))
        window.show("starting")
        window.show("ready", volume=75)
        window.show("ready", volume=80)
        window.buffer = b"desktop-1 stop\ndesktop-2 stop\n"
        self.assertEqual(window.read(), "stop")
        window.show("starting")
        self.assertIsNone(window.read())

    def test_stale_desktop_request_does_not_apply_to_a_different_revision(self):
        window = console.Window(Mock(stdin=io.BytesIO()))
        window.show("ready", volume=75)
        window.show("ready", volume=80)
        window.buffer = b"desktop-1 up\ndesktop-2 stop\n"
        self.assertIsNone(window.read())
        self.assertEqual(window.read(), "stop")
