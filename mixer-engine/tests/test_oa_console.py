# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the desktop owner without calling a service or desktop command."""

from contextlib import nullcontext
import io
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import oa_console as console
from oa_desktop import Desktop, DesktopBusy, DesktopOffline


def routes(output=True, input_=True, level=32768):
    return {kind: dict(selected=selected, volume=[level, level], muted=False, elsewhere=0)
            for kind, selected in (("sink", output), ("source", input_))}


class TestOwner(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.runtime = Path(tmp.name)
        self.options = SimpleNamespace(pipewire_prefix=None, pactl="unused",
                                       monitor=self.runtime / "m-123456789abc.sock")
        self.window = Mock(quitting=False, last={})
        self.window.stopping.return_value = False
        self.backend = Mock(rate=48000, detached=False)
        self.backend.in_use.return_value = self.backend.used.return_value = False
        self.backend.open.return_value = nullcontext(None)
        self.device = MagicMock(left_muted=False)
        self.device.check.return_value = routes()
        self.backend.controls.return_value = nullcontext()
        self.backend.shutdown_issue.return_value = None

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

    def test_observer_does_not_retry_after_owner_leaves(self):
        with patch.object(console.fcntl, "flock", side_effect=[BlockingIOError, None]) as lock:
            self.watch(3)
        lock.assert_called_once()
        self.backend.open.assert_not_called()

    def test_both_defaults_optional_and_fallback_checks_continue_until_confirmation(self):
        self.device.check.return_value = routes(False, False)
        self.window.read.side_effect = ["up", "stop", None, "off"]
        with patch.object(console, "time", Mock(monotonic=Mock(side_effect=[0, 0, 1, 3, 3]))):
            console.run_session(self.window, self.device, self.backend)
        self.backend.check_links.assert_called_once()
        self.device.pact.assert_not_called()
        first = self.window.show.call_args_list[0]
        self.assertEqual(first.args[0], "ready")
        self.assertFalse(first.kwargs["output_selected"])
        self.assertFalse(first.kwargs["input_selected"])
        self.assertIsNone(first.kwargs["volume"])
        self.assertEqual(self.device.check.call_count, 5)
        self.backend.clear_sends.assert_called_once()
        self.assertTrue(self.device.keep_defaults)

    def test_unmute_during_confirmation_requires_a_new_confirmation(self):
        self.window.read.side_effect = ["stop", "off", None, "off"]
        self.backend.shutdown_issue.side_effect = [
            None, "monitor_live", "monitor_live", None, None, None]
        console.run_session(self.window, self.device, self.backend)
        self.assertIn(call("finish", parked=False, detail="monitor_live"),
                      self.window.show.call_args_list)
        self.assertEqual(self.window.read.call_count, 4)
        self.backend.clear_sends.assert_called_once()

    def test_changed_defaults_do_not_move_streams_or_target_another_device(self):
        self.device.check.side_effect = [routes(), routes(False), routes(True, False)]
        console.ready(self.window, self.device, 48000)
        console.ready(self.window, self.device, 48000, "unmute")
        console.ready(self.window, self.device, 48000)
        self.device.pact.assert_not_called()
        self.assertEqual(self.window.show.call_args.kwargs["volume"], 50)
        self.assertFalse(self.window.show.call_args.kwargs["input_selected"])

    def test_amplified_sink_mutes_by_verified_index_and_recovers_without_auto_unmute(self):
        self.device.published = {"sink": (4, "11", None)}
        muted, lowered = routes(level=65537), routes()
        muted["sink"]["muted"] = lowered["sink"]["muted"] = True
        self.device.check.side_effect = [routes(level=65537), muted, lowered, lowered, routes()]
        console.ready(self.window, self.device, 48000, "unmute")
        status = self.window.show.call_args.kwargs
        self.assertEqual(status["detail"], "sink_above")
        self.assertIsNone(status["volume"])
        console.ready(self.window, self.device, 48000)
        self.assertTrue(self.window.show.call_args.kwargs["muted"])
        self.device.pact.assert_called_once_with("set-sink-mute", 4, 1)
        console.ready(self.window, self.device, 48000, "unmute")
        self.device.pact.assert_called_with("set-sink-mute", 4, 0)

    def test_unconfirmed_amplified_sink_mute_is_fatal(self):
        self.device.check.return_value = routes(level=70000)
        with self.assertRaisesRegex(RuntimeError, "could not mute"):
            console.ready(self.window, self.device, 48000)

    def test_interrupt_guards_new_devices_and_does_not_mute_reused_apollo_name(self):
        device = Desktop()
        device.children = [Mock(), Mock()]
        device.published["sink"] = (4, "11", None)
        sink = dict(name=device.names["sink"], index=4, properties={"object.serial": "11"}, mute=False)
        other = dict(name="usb", index=2, properties={"object.serial": "9"}, mute=False)
        device.snapshot = Mock(side_effect=[
            dict(sinks=[sink], sources=[]),
            dict(sinks=[dict(sink, properties={"object.serial": "12"}), other], sources=[other])])
        device.pact = Mock()
        self.backend.removed.return_value = False
        self.window.read.side_effect = [None, "off"]
        console.interrupted(self.window, device, self.backend)
        self.assertEqual(device.pact.call_args_list, [
            call("set-sink-mute", 4, 1), call("set-sink-mute", 2, 1), call("set-source-mute", 2, 1)])

    def test_stale_confirmation_does_not_apply_to_a_different_revision(self):
        window = console.Window(Mock(stdin=io.BytesIO()))
        window.show("finish", parked=False)
        window.show("finish", parked=True)
        window.buffer = b"desktop-1 off\ndesktop-2 off\n"
        self.assertIsNone(window.read())
        self.assertEqual(window.read(), "off")
