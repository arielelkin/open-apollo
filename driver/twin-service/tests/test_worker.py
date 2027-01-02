# SPDX-License-Identifier: GPL-2.0-only
from hashlib import sha256
import io
import os
import shutil
import socket
import subprocess as sp
import sys
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from twin_fakes import Offline, config, endpoint, profile, slot, trusted, validation, worker
from twin_service import insert


class Stream:
    def __init__(self, data):
        self.data = io.BytesIO(data)
        self.replies = []
        self.timeouts = []

    def recv(self, size):
        return self.data.read(size)

    def sendall(self, data):
        self.replies.append(data)

    def settimeout(self, value):
        self.timeouts.append(value)


class Protocol(Offline):
    def setUp(self):
        super().setUp()
        self.device = worker.Device(42)
        self.calls = Mock()
        for name in ("prepare", "load", "isolate", "gate", "grant", "revoke", "remove", "detach"):
            setattr(self.device, name, getattr(self.calls, name))

    def test_exact_commands_and_replies(self):
        commands = b"prepare\nload\nisolate\nstart\ngrant\nrevoke\nping\nping\nstop\nremove\n"
        sock = Stream(commands)
        self.device.serve(sock)
        self.assertEqual(sock.replies, [b"ready 3\n", *[b"ok " + op for op in commands.splitlines(True)]])
        self.assertEqual(sock.timeouts.count(15), 1)
        self.calls.gate.assert_has_calls([call("start"), call("stop")])
        self.calls.remove.assert_called_once_with()
        self.calls.detach.assert_not_called()

    def test_invalid_or_out_of_order_never_dispatch(self):
        for data in (b"\n", b"grant\n", b"__init__\n", b"detach\n", b"prepare /path\n",
                     b"prepare", b"load mkii_controls=2\n", b"A" * 24 + b"\n"):
            sock = Stream(data)
            with self.assertRaises(RuntimeError):
                self.device.serve(sock)
            self.assertEqual(sock.replies, [profile.GREETING])
        self.assertTrue(all(op == call.revoke() for op in self.calls.mock_calls))

    def test_shutdown_fences_queued_commands(self):
        sock = Stream(b"prepare\nload\n")
        sock.shutdown = Mock()
        self.calls.prepare.side_effect = lambda: self.device.terminate(sock)
        self.device.serve(sock)
        self.assertEqual(sock.replies, [profile.GREETING, b"ok prepare\n"])
        self.calls.load.assert_not_called()

    def test_load_cannot_request_preamp_permissions(self):
        for key in (b"mkii_mic_gain", b"mkii_preamp_edits", b"mkii_source_switch", b"mkii_mic_controls"):
            with self.assertRaises(RuntimeError):
                self.device.serve(Stream(b"prepare\nload " + key + b"=Y\n"))
            self.device.phase = "new"
        self.calls.load.assert_not_called()

    def test_disconnect_or_bad_message_after_grant_never_stops(self):
        for suffix in (b"", b"stop\n"):
            self.device.phase = "new"
            sock = Stream(b"prepare\nload\nstart\ngrant\n" + suffix)
            if suffix:
                with self.assertRaises(RuntimeError):
                    self.device.serve(sock)
            else:
                self.device.serve(sock)
            self.calls.revoke.assert_called_once_with()
            self.calls.gate.assert_called_once_with("start")
            self.calls.remove.assert_not_called()
            self.calls.detach.assert_not_called()
            self.calls.reset_mock()

    def test_one_deadline_for_partial_revoke(self):
        self.device.phase = "start"
        sock = Stream(b"grant\nrevoke\n")
        with patch.object(worker.time, "monotonic", side_effect=[1, 5, 10, 16]):
            with self.assertRaisesRegex(RuntimeError, "expired"):
                self.device.serve(sock)
        self.assertEqual(sock.timeouts, [15, 11, 6])
        self.assertEqual(sock.replies, [profile.GREETING, b"ok grant\n"])
        self.calls.revoke.assert_called_once_with()
        self.calls.detach.assert_not_called()

    def test_abort_requires_a_quiescent_lease_and_revoke(self):
        d = self.device
        d.insert = Mock(fd=5, listening=False, failed=False)
        for phase, listening, failed in (("grant", False, False), ("revoke", True, False),
                                        ("revoke", False, True)):
            d.phase = phase
            d.insert.listening, d.insert.failed = listening, failed
            with self.assertRaises(RuntimeError):
                d.request("abort")
        self.calls.gate.assert_not_called()
        self.calls.remove.assert_not_called()
        d.insert.failed = False
        d.request("abort")
        self.assertEqual(self.calls.mock_calls, [call.gate("stop"), call.remove()])
        self.assertEqual(d.phase, "remove")

    def test_bind_fault_allows_detach_without_retrying_or_stopping(self):
        d = self.device
        d.phase = "revoke"
        lease = d.insert = object.__new__(insert.InsertLease)
        lease.fd = None
        lease.listening = lease.failed = False
        lease.port = Mock()
        lease.host = Mock(bound=False)
        lease.host.live.side_effect = RuntimeError("DSP readback")
        sock = Stream(b"activate\nping\nabort\nstop\ndetach\n")
        d.serve(sock)
        self.assertEqual(sock.replies, [profile.GREETING, b"fault activate\n", b"fault ping\n",
                                        b"fault abort\n", b"fault stop\n", b"ok detach\n"])
        self.assertTrue(lease.failed)
        lease.host.live.assert_called_once()
        self.calls.gate.assert_not_called()
        self.calls.detach.assert_called_once_with()

    def test_lost_fault_reply_holds_lease_until_device_disappears(self):
        for already_failed in (False, True):
            d = self.device
            d.phase = "revoke"
            d.proc = self.base / "proc"
            d.proc.mkdir()
            d.raw = self.base / "raw"
            d.nodes = {self.base / name: None for name in ("p", "c", "ctl")}
            lease = d.insert = object.__new__(insert.InsertLease)
            lease.port, lease.listening, lease.failed = Mock(), False, already_failed
            lease.host = Mock(bound=False)
            lease.host.live.side_effect = RuntimeError("unconfirmed coefficients")
            lease.fd = os.open(os.devnull, os.O_RDONLY)
            identity = os.fstat(lease.fd)
            stream = Stream(b"ping\n" if already_failed else b"activate\n")
            stream.sendall = Mock(side_effect=[None, BrokenPipeError()])

            def unplug(_):
                self.assertTrue(lease.failed)
                self.assertTrue(os.path.samestat(identity, os.fstat(lease.fd)))
                d.proc.rmdir()

            with patch.object(worker.time, "sleep", side_effect=unplug) as wait:
                d.serve(stream)
            wait.assert_called_once()
            self.assertIsNone(lease.fd)
            stream.sendall.assert_called_with(b"fault ping\n" if already_failed else b"fault activate\n")
            self.assertEqual(lease.host.live.call_count, int(not already_failed))
        self.assertEqual(self.calls.detach.call_count, 2)

    def test_spring_requires_measured_quiet_after_wet_restore(self):
        for ack in (b"Q", b"QQ", b"x", None):
            lease = object.__new__(insert.InsertLease)
            lease.host = Mock()
            lease.key = "bx20"
            lease.host.bound = lease.failed = lease.listening = False
            lease.port, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            with peer, lease.port:
                if ack is None:
                    peer.close()
                else:
                    peer.send(ack)
                lease.activate()
                lease.host.live.assert_called_once()
                if ack is not None:
                    self.assertEqual(peer.recv(2, socket.MSG_DONTWAIT), b"W")
                self.assertEqual(lease.listening, ack == b"Q")
                self.assertEqual(lease.port is None, ack != b"Q")
                self.assertFalse(lease.failed)

    def test_spring_timeout_disables_only_the_insert(self):
        lease = object.__new__(insert.InsertLease)
        lease.key, lease.failed, lease.listening = "bx20", False, False
        lease.fd = None
        lease.host = Mock(bound=False)
        lease.host.live.side_effect = lambda port: setattr(lease.host, "bound", True)
        lease.port, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.device.insert = lease
        self.device.phase = "revoke"
        request = Stream(b"activate\nping\nquiesce\ndetach\n")
        with peer, lease.port, patch.object(insert.select, "select", return_value=([], [], [])):
            self.device.serve(request)
        self.assertEqual(request.replies, [profile.GREETING, b"inactive activate\n", b"inactive ping\n",
                                           b"ok quiesce\n", b"ok detach\n"])
        self.assertFalse(lease.failed or lease.listening)
        self.assertIsNone(lease.port)
        lease.host.service.assert_not_called()

    def test_insert_peer_close_and_fault_are_distinct(self):
        for fault in (False, True):
            lease = object.__new__(insert.InsertLease)
            lease.host = Mock()
            lease.host.service.side_effect = OSError("readback")
            lease.failed, lease.listening = False, True
            lease.port, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            supervisor, remote = socket.socketpair()
            with peer, lease.port, supervisor, remote:
                if fault:
                    peer.send(b"request")
                else:
                    peer.close()
                lease.wait(supervisor)
                self.assertEqual(lease.failed, fault)
                self.assertFalse(lease.listening)
                self.assertIsNone(lease.port)
                self.assertEqual(lease.host.service.call_count, int(fault))


class Session(Offline):
    def setUp(self):
        super().setUp()
        self.dev = endpoint(self.pci / slot(97))
        (self.dev / "enable").write_text("0")
        (self.dev / "config").write_bytes(config(0))
        (self.dev / "iommu_group").mkdir()
        (self.dev / "iommu_group/type").write_text("DMA")
        self.device = worker.Device(42)
        self.use(patch.multiple(
            worker, LOGINS=self.base / "users", FIRMWARE_PATH=self.base / "firmware-path",
            check_conflicts=Mock(),
        ))
        worker.FIRMWARE_PATH.touch()
        worker.LOGINS.mkdir()
        (worker.LOGINS / "42").write_text("STATE=active\nACTIVE_SEATS=seat3")
        self.arrival = "USEC_INITIALIZED=11"
        (worker.ROOT / "dsp").mkdir(parents=True)
        worker.MODULE.write_bytes(b"synthetic module")
        (worker.ROOT / "ua_apollo.ko.sha256").write_text(worker.digest(worker.MODULE))
        pins = {}
        for key in profile.PINS:
            (worker.ROOT / "dsp" / (key + ".bill")).write_bytes(key.encode())
            pins[key] = sha256(key.encode()).hexdigest()
        self.dependencies = []
        self.module_params = {*profile.FIXED, "mkii_test_bdf", "mkii_mic_gain", "mkii_preamp_edits"}
        self.relay_profile = ""
        self.use(patch.multiple(worker, PINS=pins, trusted=Mock()))
        self.use(patch.multiple(trusted, PINS=pins, run=self.modinfo))
        self.run = self.use(patch.object(worker, "run", side_effect=self.command))

    def modinfo(self, program, flag, field, module):
        self.assertEqual((program, flag, module), ("/usr/sbin/modinfo", "-F", worker.MODULE))
        return {
            "name": "ua_apollo",
            "vermagic": os.uname().release,
            "parm": "\n".join(sorted(self.module_params)),
            "depends": ",".join(self.dependencies),
            "mkii_relay_profile": self.relay_profile,
            "mkii_desktop_insert": "1", "mkii_live_insert": "2", "mkii_live_lanes": "2",
            "mkii_live_four": "1", "mkii_live_direct": "1",
            **getattr(self, "pair_markers", {}),
            "mkii_grid": "1", "mkii_ampeg": getattr(self, "ampeg_marker", ""),
            "mkii_reve": getattr(self, "reve_marker", ""),
            "mkii_precision": getattr(self, "precision_marker", ""),
            "mkii_bx20st": getattr(self, "stereo_marker", ""),
        }[field]

    def command(self, program, *args):
        if program == "/usr/sbin/insmod":
            params = worker.MOD / "parameters"
            params.mkdir(parents=True)
            for pair in args[1:]:
                name, value = pair.split("=")
                (params / name).write_text(value)
        elif program == "/usr/bin/udevadm":
            if args[0] == "info":
                return self.arrival
        else:
            self.fail(f"unexpected command {program}")

    def test_live_profile_requires_installed_and_current_title_pins(self):
        self.module_params.update(profile.INSERT, ("mkii_classic", "mkii_live_insert"))
        self.relay_profile = "1"
        for name in ("desktop-1176", "preamp-relays", "desktop-live"):
            marker = worker.ROOT / name
            marker.write_text(worker.digest(worker.MODULE))
            marker.chmod(0o600)
        self.device.request("prepare-live")
        self.device.request("load")
        self.assertEqual(self.device.params["mkii_live_insert"], "Y")
        self.assertNotIn("mkii_live_direct", self.device.params)
        self.assertEqual(self.device.params["mkii_classic"], 0)
        self.assertEqual(self.device.params["mkii_insert_render_id"], 2054)
        self.device.phase = "revoke"
        self.device.bound = self.device.private = Mock()
        self.device.raw_id = worker.identity(worker.MODULE)
        self.device.insert.fd = os.open(worker.MODULE, os.O_RDONLY)
        self.device.insert.refs = "1"
        self.addCleanup(self.device.insert.close)
        self.assertTrue(self.device.live_title("1176"))
        late = worker.ROOT / "desktop-ampeg"
        late.write_text(worker.digest(worker.MODULE))
        late.chmod(0o600)
        self.assertFalse(self.device.live_title("ampeg"))
        direct = worker.ROOT / "desktop-live-direct"
        direct.write_text(worker.digest(worker.MODULE))
        direct.chmod(0o600)
        with self.assertRaisesRegex(RuntimeError, "changed live direct permission"):
            self.device.live_title("1176")
        direct.unlink()
        with patch.object(self.device, "active_seat", side_effect=RuntimeError("inactive")):
            self.assertFalse(self.device.live_title("1176"))
        with patch.object(self.device, "bound", side_effect=RuntimeError("driver changed")):
            with self.assertRaisesRegex(RuntimeError, "driver changed"):
                self.device.live_title("1176")
        self.assertFalse(self.device.live_title("gray"))
        marker = worker.ROOT / "desktop-gray"
        marker.write_text("changed")
        marker.chmod(0o600)
        with self.assertRaisesRegex(RuntimeError, "invalid desktop insert"):
            self.device.live_title("gray")

    def test_live_direct_requires_separate_unchanged_module_pin(self):
        self.module_params.update(profile.INSERT, ("mkii_classic", "mkii_live_insert", "mkii_live_direct"))
        self.relay_profile = "1"
        for name in ("desktop-1176", "preamp-relays", "desktop-live", "desktop-live-direct"):
            marker = worker.ROOT / name
            marker.write_text(worker.digest(worker.MODULE))
            marker.chmod(0o600)
        self.device.request("prepare-live")
        self.assertEqual(self.device.params["mkii_live_direct"], "Y")
        marker.write_text("changed")
        with self.assertRaisesRegex(RuntimeError, "invalid live direct"):
            self.device.request("load")
        marker.unlink()
        with self.assertRaisesRegex(RuntimeError, "driver profile changed"):
            self.device.request("load")
        self.assertFalse(worker.MOD.exists())

    def test_second_lane_permission_must_match_through_load(self):
        self.module_params.update(profile.INSERT, ("mkii_classic", "mkii_live_insert"))
        self.relay_profile = "1"
        for name in ("desktop-1176", "preamp-relays", "desktop-live", "desktop-live-2"):
            marker = worker.ROOT / name
            marker.write_text(worker.digest(worker.MODULE))
            marker.chmod(0o600)
        self.device.request("prepare-live")
        self.assertEqual(self.device.params["input_strips_virtual"], 3)
        self.assertEqual(self.device.insert.lanes, 2)
        marker.unlink()
        with self.assertRaisesRegex(RuntimeError, "changed live lane count"):
            self.device.request("load")
        self.assertFalse(worker.MOD.exists())

    def test_stereo_requires_module_support_through_load(self):
        self.module_params.update(profile.INSERT, ("mkii_classic", "mkii_live_insert", "mkii_live_lanes"))
        self.relay_profile = "1"
        for name in ("desktop-1176", "preamp-relays", "desktop-live", "desktop-live-4", "desktop-bx20st"):
            marker = worker.ROOT / name
            marker.write_text(worker.digest(worker.MODULE))
            marker.chmod(0o600)
        self.stereo_marker = "1"
        self.pair_markers = {"mkii_bx20_cold": ""}
        with self.assertRaisesRegex(RuntimeError, "requires live inserts"):
            self.device.request("prepare-bx20st")
        with self.assertRaisesRegex(RuntimeError, "cold tank driver"):
            self.device.request("prepare-live")
        self.assertFalse(worker.MOD.exists())
        self.pair_markers["mkii_bx20_cold"] = "1"
        self.pair_markers["mkii_bx20_pan"] = ""
        with self.assertRaisesRegex(RuntimeError, "linked pan support"):
            self.device.request("prepare-live")
        self.assertFalse(worker.MOD.exists())
        self.pair_markers["mkii_bx20_pan"] = "1"
        self.device.request("prepare-live")
        self.assertEqual(self.device.insert.paired, {"bx20st"})
        self.stereo_marker = ""
        with self.assertRaisesRegex(RuntimeError, "four-lane inserts require"):
            self.device.request("load")
        self.assertFalse(worker.MOD.exists())

    def test_mono_bx20_refused_on_cold_diagnostic_driver(self):
        self.module_params.update(profile.INSERT, ("mkii_classic", "mkii_live_insert"))
        self.relay_profile = "1"
        for name in ("desktop-1176", "preamp-relays", "desktop-live", "desktop-bx20"):
            marker = worker.ROOT / name
            marker.write_text(worker.digest(worker.MODULE))
            marker.chmod(0o600)
        self.pair_markers = {"mkii_bx20_cold": "1"}
        with self.assertRaisesRegex(RuntimeError, "excludes mono"):
            self.device.request("prepare-live")
        self.assertFalse(worker.MOD.exists())
        self.pair_markers["mkii_bx20_cold"] = ""
        self.device.request("prepare-live")
        self.assertTrue(self.device.title_authorized("bx20"))

    def test_eqp_pair_requires_additional_driver_support_at_load(self):
        self.check_pair_driver("eqpst")

    def test_gray_pair_requires_additional_driver_support_at_load(self):
        self.check_pair_driver("grayst")

    def check_pair_driver(self, key):
        self.module_params.update(profile.INSERT, ("mkii_classic", "mkii_live_insert", "mkii_live_lanes"))
        self.relay_profile = self.stereo_marker = "1"
        self.pair_markers = {"mkii_" + name: "1" for name in profile.PAIRED if name != "bx20st"}
        for name in ("desktop-1176", "preamp-relays", "desktop-live", "desktop-live-4", "desktop-" + key):
            marker = worker.ROOT / name
            marker.write_text(worker.digest(worker.MODULE))
            marker.chmod(0o600)
        with self.assertRaisesRegex(RuntimeError, "requires live inserts"):
            self.device.request("prepare-" + key)
        self.device.request("prepare-live")
        self.assertEqual(self.device.insert.paired, {key})
        self.assertTrue(self.device.title_authorized(key))
        marker.unlink()
        self.assertFalse(self.device.title_authorized(key))
        marker.write_text(worker.digest(worker.MODULE))
        marker.chmod(0o600)
        self.pair_markers["mkii_" + key] = ""
        with self.assertRaisesRegex(RuntimeError, f"mkii_{key}=1"):
            self.device.request("load")
        self.assertFalse(worker.MOD.exists())

    def test_ampeg_requires_capability_at_load_and_current_pin_before_query(self):
        self.module_params.update(profile.INSERT, ("mkii_classic", "mkii_live_insert", "mkii_live_lanes"))
        self.relay_profile = self.stereo_marker = self.ampeg_marker = "1"
        for name in ("desktop-1176", "preamp-relays", "desktop-live", "desktop-live-4", "desktop-ampeg"):
            marker = worker.ROOT / name
            marker.write_text(worker.digest(worker.MODULE))
            marker.chmod(0o600)
        (worker.ROOT / "grid_table.py").touch()
        self.device.request("prepare-live")
        self.assertTrue(self.device.title_authorized("ampeg"))
        marker.unlink()
        self.assertFalse(self.device.title_authorized("ampeg"))
        marker.write_text(worker.digest(worker.MODULE))
        marker.chmod(0o600)
        self.ampeg_marker = ""
        with self.assertRaisesRegex(RuntimeError, "mkii_ampeg=1"):
            self.device.request("load")
        self.assertFalse(worker.MOD.exists())

    def test_precision_markers_are_pinned_to_the_running_diagnostic(self):
        self.module_params.update(profile.INSERT, ("mkii_classic", "mkii_live_insert", "mkii_live_lanes"))
        self.relay_profile = self.stereo_marker = "1"
        self.precision_marker = "2"

        def add(name):
            marker = worker.ROOT / name
            marker.write_text(worker.digest(worker.MODULE))
            marker.chmod(0o600)
            return marker

        for name in ("desktop-1176", "preamp-relays", "desktop-live", "desktop-live-4", "desktop-pdelay"):
            add(name)
        (worker.ROOT / "grid_table.py").touch()
        gate = add("desktop-precision")
        self.device.request("prepare-live")
        self.assertTrue(self.device.title_authorized("pdelay"))
        add("desktop-pdelayl")
        self.assertFalse(self.device.title_authorized("pdelayl"))
        self.assertFalse(self.device.title_authorized("pdelay-rec"))
        gate.unlink()
        self.assertFalse(self.device.title_authorized("pdelay"))
        add("desktop-precision")
        for version in ("", "1", "3"):
            with self.subTest(version=version):
                self.precision_marker = version
                with self.assertRaisesRegex(RuntimeError, "mkii_precision=2"):
                    self.device.request("load")
                self.assertFalse(worker.MOD.exists())

    def test_reve_requires_capability_at_load_and_current_pin_before_query(self):
        self.module_params.update(profile.INSERT, ("mkii_classic", "mkii_live_insert", "mkii_live_lanes"))
        self.relay_profile = self.stereo_marker = self.reve_marker = "1"
        for name in ("desktop-1176", "preamp-relays", "desktop-live", "desktop-live-4", "desktop-reve"):
            marker = worker.ROOT / name
            marker.write_text(worker.digest(worker.MODULE))
            marker.chmod(0o600)
        self.device.request("prepare-live")
        self.assertTrue(self.device.title_authorized("reve"))
        marker.unlink()
        self.assertFalse(self.device.title_authorized("reve"))
        marker.write_text(worker.digest(worker.MODULE))
        marker.chmod(0o600)
        self.reve_marker = ""
        with self.assertRaisesRegex(RuntimeError, "mkii_reve=1"):
            self.device.request("load")
        self.assertFalse(worker.MOD.exists())

    def test_four_live_profile_requires_matching_mask_and_unique_permission(self):
        self.module_params.update(profile.INSERT, ("mkii_classic", "mkii_live_insert",
                                                   "mkii_live_lanes", "mkii_live_direct"))
        self.relay_profile = "1"
        for name in ("desktop-1176", "preamp-relays", "desktop-live", "desktop-live-4", "desktop-live-direct"):
            marker = worker.ROOT / name
            marker.write_text(worker.digest(worker.MODULE))
            marker.chmod(0o600)
        self.stereo_marker = "1"
        self.device.request("prepare-live")
        self.assertFalse(self.device.insert.paired)
        self.assertEqual(self.device.params["input_strips_virtual"], 15)
        self.assertEqual(self.device.params["mkii_live_lanes"], 4)
        self.assertEqual(self.device.params["mkii_live_direct"], "Y")
        self.assertEqual(self.device.insert.lanes, 4)
        second = worker.ROOT / "desktop-live-2"
        second.write_bytes(marker.read_bytes())
        second.chmod(0o600)
        with self.assertRaisesRegex(RuntimeError, "conflicting live lane counts"):
            self.device.request("load")
        self.assertFalse(worker.MOD.exists())

    def test_load_rechecks_target_before_insmod(self):
        def replace_before_load(program, *args):
            if args == ("control", "--reload") and worker.RULE.exists():
                endpoint(self.pci / slot(98))
            return self.command(program, *args)

        self.run.side_effect = replace_before_load
        with self.assertRaisesRegex(RuntimeError, "multiple UA"):
            self.device.serve(Stream(b"prepare\nload\n"))
        for path in (worker.MOD, worker.FW, worker.RULE, worker.HOLD):
            self.assertFalse(path.exists())

    def test_hash_failure_cleans_only_our_files(self):
        bad = worker.ROOT / "dsp" / "0a5.bill"
        bad.write_bytes(b"wrong")
        with self.assertRaisesRegex(RuntimeError, "firmware"):
            self.device.serve(Stream(b"prepare\nload\n"))
        self.assertFalse(worker.FW.exists())
        self.assertEqual(self.run.call_count, 1)
        worker.FW.mkdir()
        with self.assertRaises(RuntimeError):
            self.device.serve(Stream(b"prepare\n"))
        self.assertTrue(worker.FW.exists())

    def test_interrupted_staging_requires_exact_private_tree_and_matching_owner(self):
        self.device.prepare()
        worker.RULE.unlink()  # simulate a reboot losing only the runtime rule
        marker = worker.FW / trusted.STAGE_MARKER
        original = marker.read_bytes()
        sample = worker.FW / "dsp" / "0eb.bill"
        other = worker.FW / "unexpected"
        with patch.object(trusted, "trusted"):
            for path in (worker.MOD, worker.HOLD, worker.RULE, other):
                path.touch()
                with self.assertRaises(RuntimeError):
                    trusted.clear_staging()
                path.unlink()
            marker.write_bytes(b"other")
            with self.assertRaisesRegex(RuntimeError, "unknown staging owner"):
                trusted.clear_staging()
            marker.write_bytes(original)
            backup = self.base / "backup"
            sample.rename(backup)
            sample.symlink_to(backup)
            with self.assertRaises(RuntimeError):
                trusted.clear_staging()
            self.assertEqual(backup.read_bytes(), b"0eb")
            sample.unlink()
            backup.rename(sample)
            sample.write_bytes(b"")
            with self.assertRaisesRegex(RuntimeError, "incomplete"):
                trusted.clear_staging()
            self.assertEqual(len(list(sample.parent.iterdir())), 5)
            sample.write_bytes(b"0eb")
            next_owner = worker.Device(42)
            next_owner.serve(Stream(b"prepare\n"))
        self.assertFalse(worker.FW.exists())
        self.assertFalse(worker.RULE.exists())

    def test_stage_refusal_requires_no_create_and_clean_rollback(self):
        self.use(patch.multiple(insert, FW=worker.FW, ROOT=worker.ROOT, check_conflicts=Mock()))
        marker = worker.ROOT / "ua_apollo.ko.sha256"
        marker.unlink()
        with self.assertRaises(insert.StageUnavailable):
            with insert.resources({}):
                self.fail("unexpected CREATE")
        self.assertFalse((worker.FW.parent / "universal-audio").exists())
        with patch.object(type(marker), "rmdir", side_effect=OSError("cleanup")):
            with self.assertRaisesRegex(OSError, "cleanup"):
                with insert.resources({}):
                    self.fail("unexpected CREATE")

    def test_staged_effect_recovery_requires_complete_owned_files(self):
        modules = {sha256(data).hexdigest(): data for data in (b"eq", b"compressor", b"support")}
        folder = worker.FW.parent / "universal-audio"
        self.use(patch.multiple(insert, FW=worker.FW, ROOT=worker.ROOT, check_conflicts=Mock()))
        self.use(patch.dict(sys.modules, desktop_1176=SimpleNamespace(MODULES=tuple(modules))))
        self.use(patch.object(trusted, "trusted"))
        with insert.resources(modules):
            self.assertTrue((folder / trusted.STAGE_MARKER).is_file())
            sample = next((folder / "plugins/modules").glob("*.bill"))
            original = sample.read_bytes()
            sample.write_bytes(b"other")
            with self.assertRaisesRegex(RuntimeError, "incomplete"):
                insert.clear_resources()
            sample.write_bytes(original)
            worker.HOLD.touch()
            with self.assertRaisesRegex(RuntimeError, "unresolved session"):
                insert.clear_resources()
            worker.HOLD.unlink()
            # Simulate the complete tree left behind by interruption.
            saved = self.base / "copy"
            shutil.copytree(folder, saved)
        self.assertFalse(folder.exists())
        saved.rename(folder)
        insert.clear_resources()
        self.assertFalse(folder.exists())

    def test_recover_complete_chain_only_with_installed_profiles(self):
        modules = {sha256(bytes([i])).hexdigest(): bytes([i]) for i in range(10)}
        first = tuple(modules)[:3]
        second = tuple(modules)[2:]
        folder = worker.FW.parent / "universal-audio"
        self.use(patch.multiple(insert, FW=worker.FW, ROOT=worker.ROOT, check_conflicts=Mock(), trusted=Mock()))
        self.use(patch.object(trusted, "trusted"))
        (worker.ROOT / "desktop_classics.py").touch()
        (worker.ROOT / "desktop-neve88legacy").touch()
        bank = worker.ROOT / "classic-neve88legacy"
        bank.mkdir()
        (bank / "startup.json").write_bytes(b"synthetic")
        files = Mock(return_value={pin + ".bill": pin for pin in second})
        self.use(patch.dict(sys.modules, desktop_1176=SimpleNamespace(MODULES=first),
                            desktop_classics=SimpleNamespace(PROFILES={"neve88legacy": None}, files=files)))
        saved = self.base / "copy"
        with insert.resources(modules):
            shutil.copytree(folder, saved)
        saved.rename(folder)
        with self.assertRaisesRegex(RuntimeError, "unrecognized"):
            insert.clear_resources()
        (worker.ROOT / "desktop-live-chains").touch()
        missing = folder / "plugins/modules" / (first[0] + ".bill")
        missing.unlink()
        with self.assertRaisesRegex(RuntimeError, "unrecognized"):
            insert.clear_resources()
        missing.write_bytes(modules[first[0]])
        missing.chmod(0o600)
        insert.clear_resources()
        self.assertFalse(folder.exists())

    def test_staged_eqp_recovery_matches_the_installed_pair(self):
        modules = {sha256(bytes([i])).hexdigest(): bytes([i]) for i in range(7)}
        folder = worker.FW.parent / "universal-audio"
        self.use(patch.multiple(insert, FW=worker.FW, ROOT=worker.ROOT, check_conflicts=Mock(), trusted=Mock()))
        self.use(patch.object(trusted, "trusted"))
        (worker.ROOT / "desktop_classics.py").touch()
        (worker.ROOT / "desktop-eqpst").touch()
        pair = worker.ROOT / "classic-eqpst" / "12"
        pair.mkdir(parents=True)
        (pair / "startup.json").write_bytes(b"eqp")
        adapter = Mock()
        adapter.files.return_value = {pin + ".bill": pin for pin in modules}
        catalog = Mock(return_value=adapter)
        self.use(patch.dict(sys.modules, desktop_1176=SimpleNamespace(MODULES=(), paired_profile=catalog),
                            desktop_classics=SimpleNamespace(PROFILES={}, files=Mock())))
        saved = self.base / "copy"
        with insert.resources(modules):
            shutil.copytree(folder, saved)
        saved.rename(folder)
        insert.clear_resources()
        catalog.assert_called_once_with("eqpst")
        adapter.files.assert_called_once_with(0, b"eqp")
        self.assertFalse(folder.exists())

    def test_dependencies_precede_final_endpoint_check_and_lease(self):
        self.dependencies.append("snd-pcm")

        def dependency(program, *args):
            if program == "/usr/sbin/modprobe":
                self.assertEqual(args, ("--", "snd-pcm"))
                self.assertFalse(worker.HOLD.exists())
                self.arrival = "USEC_INITIALIZED=12"
                return
            return self.command(program, *args)

        self.run.side_effect = dependency
        with self.assertRaisesRegex(RuntimeError, "PCI attachment changed"):
            self.device.serve(Stream(b"prepare\nload\n"))
        self.assertFalse(worker.MOD.exists())
        self.assertFalse(worker.HOLD.exists())

    def test_isolate_control_or_playback_and_require_private_before_grant(self):
        names = [self.base / name for name in ("control", "capture", "playback")]
        device = self.device
        device.nodes = dict.fromkeys(names)
        device.bound = device.idle = device.check = Mock()
        acl = dict.fromkeys(names, device.shared)
        acl[names[1]] = worker.PRIVATE
        device.acl = acl.__getitem__
        with self.assertRaisesRegex(RuntimeError, "not private"):
            device.grant()
        self.run.assert_not_called()

        def change(program, action, *args):
            self.assertEqual(program, "/usr/bin/setfacl")
            if action == "-b":
                acl.update(dict.fromkeys(args, worker.PRIVATE))
            else:
                self.assertEqual((action, *args), ("-m", "u:42:rw-", *names))
                acl.update(dict.fromkeys(names, device.shared))

        self.run.side_effect = change
        device.isolate()
        device.isolate()
        self.run.assert_called_once_with("/usr/bin/setfacl", "-b", names[0], names[2])
        device.grant()
        device.revoke()
        self.assertEqual(acl, dict.fromkeys(names, worker.PRIVATE))

    def test_changed_module_is_refused(self):
        worker.MODULE.write_bytes(b"changed")
        with self.assertRaisesRegex(RuntimeError, "driver changed"):
            self.device.serve(Stream(b"prepare\nload\n"))
        self.assertEqual(self.run.call_count, 1)

    def test_same_address_replug_still_rejected(self):
        def replace_before_load(program, *args):
            if args == ("control", "--reload"):
                self.arrival = "USEC_INITIALIZED=12"
            return self.command(program, *args)

        self.run.side_effect = replace_before_load
        with self.assertRaisesRegex(RuntimeError, "PCI attachment changed"):
            self.device.serve(Stream(b"prepare\nload\n"))
        for path in (worker.MOD, worker.FW, worker.RULE, worker.HOLD):
            self.assertFalse(path.exists())

    def test_only_live_local_seat_with_translated_dma(self):
        (worker.LOGINS / "42").write_text("STATE=active\nACTIVE_SEATS=")
        with self.assertRaisesRegex(RuntimeError, "local seat"):
            self.device.prepare()
        (worker.LOGINS / "42").write_text("STATE=active\nACTIVE_SEATS=seat0")
        (self.dev / "iommu_group/type").write_text("identity")
        with self.assertRaisesRegex(RuntimeError, "IOMMU"):
            self.device.prepare()
        worker.FIRMWARE_PATH.write_text("/other")
        with self.assertRaisesRegex(RuntimeError, "firmware path"):
            self.device.prepare()
        self.assertFalse(worker.FW.exists())

    def test_only_a_proven_idle_rejection_drops_the_lease(self):
        def reject(program, *args):
            if program == "/usr/sbin/insmod":
                if uncertain:
                    (self.dev / "enable").write_text("1")
                raise sp.CalledProcessError(1, program)
            return self.command(program, *args)

        self.run.side_effect = reject
        for uncertain in (False, True):
            with self.assertRaises((sp.CalledProcessError, RuntimeError)):
                worker.Device(42).serve(Stream(b"prepare\nload\n"))
            self.assertFalse(worker.FW.exists())
            self.assertEqual(worker.RULE.exists(), uncertain)
            self.assertEqual(worker.HOLD.exists(), uncertain)

    def test_loaded_disconnect_holds_and_parameter_change_blocks_commands(self):
        self.device.serve(Stream(b"prepare\nload\n"))
        self.assertEqual(self.device.params["mkii_mic_gain"], "N")
        self.assertEqual(self.device.params["mkii_preamp_edits"], "N")
        self.assertTrue(worker.HOLD.exists())
        self.assertFalse(worker.FW.exists())
        self.assertEqual(worker.RULE.read_bytes(), profile.isolation_rules(self.dev.name))
        self.device.profile()
        (worker.MOD / "parameters" / "mkii_controls").write_text("2")
        with self.assertRaisesRegex(RuntimeError, "driver profile"):
            self.device.request("start")
        self.assertFalse((self.dev / "mkii_strips_start").exists())
        self.assertTrue(worker.HOLD.exists())

    def test_mic_gain_pin_enables_only_gain_and_checks_readback(self):
        marker = worker.ROOT / "mic-gain"
        marker.write_text(worker.digest(worker.MODULE))
        marker.chmod(0o600)
        self.device.serve(Stream(b"prepare\nload\n"))
        expected = dict(profile.parameters(self.dev.name), mkii_mic_gain="Y", mkii_preamp_edits="N")
        self.assertEqual(self.device.params, expected)
        self.device.profile()
        (worker.MOD / "parameters" / "mkii_mic_gain").write_text("N")
        with self.assertRaisesRegex(RuntimeError, "driver profile"):
            self.device.profile()

    def test_invalid_or_changed_gain_permission_blocks_load(self):
        marker = worker.ROOT / "mic-gain"
        marker.write_text("wrong")
        marker.chmod(0o600)
        with self.assertRaisesRegex(RuntimeError, "invalid MIC gain authorization"):
            self.device.prepare()
        marker.write_text(worker.digest(worker.MODULE))
        marker.chmod(0o644)
        with self.assertRaisesRegex(RuntimeError, "invalid MIC gain authorization"):
            self.device.prepare()
        marker.chmod(0o600)
        self.device.prepare()
        marker.unlink()
        with self.assertRaisesRegex(RuntimeError, "driver profile changed"):
            self.device.load()
        self.assertFalse(worker.MOD.exists())
        self.assertFalse(worker.HOLD.exists())

    def test_gain_permission_still_works_on_modules_without_preamp_edits(self):
        self.module_params.remove("mkii_preamp_edits")
        marker = worker.ROOT / "mic-gain"
        marker.write_text(worker.digest(worker.MODULE))
        marker.chmod(0o600)
        self.device.serve(Stream(b"prepare\nload\n"))
        self.assertEqual(self.device.params, dict(profile.parameters(self.dev.name), mkii_mic_gain="Y"))
        self.device.profile()

    def test_preamp_edits_pin_enables_the_desktop_gate_and_checks_readback(self):
        marker = worker.ROOT / "preamp-edits"
        marker.write_text(worker.digest(worker.MODULE))
        marker.chmod(0o600)
        self.device.serve(Stream(b"prepare\nload\n"))
        expected = dict(profile.parameters(self.dev.name), mkii_mic_gain="N", mkii_preamp_edits="Y")
        self.assertEqual(self.device.params, expected)
        self.device.profile()
        (worker.MOD / "parameters" / "mkii_preamp_edits").write_text("N")
        with self.assertRaisesRegex(RuntimeError, "driver profile"):
            self.device.profile()

    def test_invalid_conflicting_or_changed_preamp_edits_permission_blocks_load(self):
        marker = worker.ROOT / "preamp-edits"
        pin = worker.digest(worker.MODULE)
        marker.write_text(pin)
        marker.chmod(0o644)
        with self.assertRaisesRegex(RuntimeError, "invalid preamp edits authorization"):
            self.device.prepare()
        marker.chmod(0o600)
        gain = worker.ROOT / "mic-gain"
        os.link(marker, gain)
        with self.assertRaisesRegex(RuntimeError, "invalid MIC gain authorization"):
            self.device.prepare()
        gain.unlink()
        gain.write_text(pin)
        gain.chmod(0o600)
        with self.assertRaisesRegex(RuntimeError, "conflicting preamp authorizations"):
            self.device.prepare()
        gain.unlink()
        self.device.prepare()
        marker.write_text("changed")
        with self.assertRaisesRegex(RuntimeError, "invalid preamp edits authorization"):
            self.device.load()
        marker.unlink()
        with self.assertRaisesRegex(RuntimeError, "driver profile changed"):
            self.device.load()
        self.assertFalse(worker.MOD.exists())
        self.assertFalse(worker.HOLD.exists())

    def test_preamp_relays_pin_enables_exact_profile_and_checks_readback(self):
        self.relay_profile = " 1\n"
        marker = worker.ROOT / "preamp-relays"
        marker.write_text(worker.digest(worker.MODULE))
        marker.chmod(0o600)
        self.device.serve(Stream(b"prepare\nload\n"))
        expected = dict(profile.parameters(self.dev.name), mkii_controls=3,
                        mkii_preamp_edits="Y", mkii_source_switch="Y",
                        mkii_mic_controls="Y", mkii_mic_gain="N")
        self.assertEqual(self.device.params, expected)
        self.device.profile()
        (worker.MOD / "parameters" / "mkii_source_switch").write_text("N")
        with self.assertRaisesRegex(RuntimeError, "driver profile"):
            self.device.profile()

    def test_preamp_relay_capability_alone_does_not_grant_relay_access(self):
        self.relay_profile = "1"
        marker = worker.ROOT / "preamp-edits"
        marker.write_text(worker.digest(worker.MODULE))
        marker.chmod(0o600)
        self.device.serve(Stream(b"prepare\nload\n"))
        expected = dict(profile.parameters(self.dev.name), mkii_mic_gain="N", mkii_preamp_edits="Y")
        self.assertEqual(self.device.params, expected)

    def test_preamp_relays_reject_invalid_pins_conflicts_and_changes_before_load(self):
        marker = worker.ROOT / "preamp-relays"
        pin = worker.digest(worker.MODULE)
        marker.write_text(pin)
        marker.chmod(0o644)
        with self.assertRaisesRegex(RuntimeError, "invalid preamp relays authorization"):
            self.device.prepare()
        marker.chmod(0o600)
        marker.write_text("changed")
        with self.assertRaisesRegex(RuntimeError, "invalid preamp relays authorization"):
            self.device.prepare()
        marker.write_text(pin)
        with self.assertRaisesRegex(RuntimeError, "unsupported mkii_relay_profile"):
            self.device.prepare()
        self.relay_profile = "1"
        for name in ("mic-gain", "preamp-edits"):
            conflict = worker.ROOT / name
            conflict.write_text(pin)
            conflict.chmod(0o600)
            with self.assertRaisesRegex(RuntimeError, "conflicting preamp authorizations"):
                self.device.prepare()
            conflict.unlink()
        self.device.prepare()
        self.relay_profile = "1\n1"
        with self.assertRaisesRegex(RuntimeError, "unsupported mkii_relay_profile"):
            self.device.load()
        self.relay_profile = "1"
        marker.chmod(0o644)
        with self.assertRaisesRegex(RuntimeError, "invalid preamp relays authorization"):
            self.device.load()
        marker.unlink()
        with self.assertRaisesRegex(RuntimeError, "driver profile changed"):
            self.device.load()
        worker.MODULE.write_bytes(b"replacement module")
        revised = worker.digest(worker.MODULE)
        (worker.ROOT / "ua_apollo.ko.sha256").write_text(revised)
        marker.write_text(revised)
        marker.chmod(0o600)
        with self.assertRaisesRegex(RuntimeError, "relay driver changed"):
            self.device.load()
        self.assertFalse(worker.MOD.exists())
        self.assertFalse(worker.HOLD.exists())

    def test_unload_requires_a_clean_receipt_to_clear_the_lease(self):
        def remove_module(program, *args):
            if program == "/usr/sbin/rmmod":
                self.assertEqual(args, ("ua_apollo",))
                worker.MOD.rename(self.base / f"retired-{clean}")
            else:
                return self.command(program, *args)

        self.run.side_effect = remove_module
        for clean in (True, False):
            device = worker.Device(42)
            device.serve(Stream(b"prepare\nload\n"))
            device.phase = "stop"
            device.check = Mock()
            device.journal = Mock()
            if clean:
                device.request("remove")
            else:
                device.journal.side_effect = RuntimeError("no receipt")
                with self.assertRaisesRegex(RuntimeError, "no receipt"):
                    device.request("remove")
            device.check.assert_called_once_with(stopped=True, shutdown=True)
            device.journal.assert_called_once_with(True, True)
            self.assertEqual(worker.RULE.exists(), not clean)
            self.assertEqual(worker.HOLD.exists(), not clean)

    def test_gate_payloads_and_no_stop_after_failure(self):
        self.device.dev = self.dev
        self.device.check = Mock(return_value=validation.NATIVE)
        self.device.phase = "load"
        self.device.request("start")
        payload = (self.dev / "mkii_strips_start").read_bytes()
        self.assertEqual(payload, "".join(worker.PINS.values()).encode())
        self.assertEqual(len(payload), 320)
        self.device.request("stop")
        self.assertEqual((self.dev / "mkii_strips_stop").read_bytes(), b"stop")
        self.device.check.side_effect = RuntimeError("unconfirmed stop")
        with self.assertRaisesRegex(RuntimeError, "unconfirmed"):
            self.device.request("remove")
        self.run.assert_not_called()

    def test_revoke_after_partial_grant(self):
        names = [self.base / name for name in ("control", "capture", "playback")]
        self.device.nodes = dict.fromkeys(names)
        self.device.check = Mock()
        acl = dict.fromkeys(names, worker.PRIVATE)
        self.device.acl = acl.__getitem__

        def partial_grant(program, action, *args):
            self.assertEqual(program, "/usr/bin/setfacl")
            if action == "-m":
                self.assertEqual(args, ("u:42:rw-", *names))
                acl[names[0]] = self.device.shared
                raise sp.CalledProcessError(1, program)
            self.assertEqual((action, *args), ("-b", names[0]))
            acl[names[0]] = worker.PRIVATE

        self.run.side_effect = partial_grant
        self.device.phase = "start"
        with self.assertRaises(sp.CalledProcessError):
            self.device.serve(Stream(b"grant\n"))
        self.assertEqual(self.device.granted, [])
        self.assertEqual(acl, dict.fromkeys(names, worker.PRIVATE))


class Removal(Offline):
    def setUp(self):
        super().setUp()
        self.device = d = worker.Device(42)
        d.dev = self.pci / slot(21)
        d.proc = self.base / "old-card"
        d.raw = self.base / "ua_apollo4"
        d.nodes = {self.base / n: None for n in ("control", "capture", "playback")}
        d.started = "1.0"
        d.phase = "revoke"
        d.card_arrival = 9
        d.rules = profile.isolation_rules(d.dev.name)
        worker.RULE.parent.mkdir()
        worker.RULE.write_bytes(d.rules)
        d.rule_id = worker.identity(worker.RULE)
        worker.HOLD.touch()
        d.hold_id = worker.identity(worker.HOLD)
        worker.MOD.mkdir()
        d.module_id = worker.identity(worker.MOD)
        d.params = profile.parameters(d.dev.name)
        (worker.MOD / "parameters").mkdir()
        for key, value in d.params.items():
            (worker.MOD / "parameters" / key).write_text(str(value))
        (worker.MOD / "initstate").write_text("live")
        (worker.MOD / "refcnt").write_text("0")
        (worker.MOD / "holders").mkdir()
        worker.DRIVER.mkdir()
        (worker.DRIVER / "module").symlink_to(worker.MOD)
        self.messages = (
            f"ua_apollo {d.dev.name}: registered as /dev/{d.raw.name}\n"
            f"ua_apollo {d.dev.name}: ua_remove: surprise=1\n"
        )
        self.unloads = 0
        self.use(patch.object(worker, "trusted"))
        self.run = self.use(patch.object(worker, "run", side_effect=self.command))

    def command(self, program, *args, timeout=None):
        if program == "/usr/bin/journalctl":
            self.assertEqual(timeout, 30)
            self.assertFalse(any(arg.startswith("--grep") for arg in args))
            return self.messages
        if program == "/usr/bin/udevadm":
            return "USEC_INITIALIZED=11"
        self.assertEqual((program, *args), ("/usr/sbin/rmmod", "ua_apollo"))
        self.unloads += 1
        worker.DRIVER.rename(self.base / "removed-driver")
        worker.MOD.rename(self.base / "removed-module")

    def check_insert_owner_loss(self, lease, controls):
        d = self.device
        d.proc.mkdir()
        d.insert = lease
        d.raw.touch()
        lease.fd = os.open(d.raw, os.O_RDONLY)
        self.addCleanup(lease.close)
        lease.listening = True
        peers = []

        def connect():
            port, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            peers.append(self.use(peer))
            return port

        lease.port = connect()
        for lane in controls:
            lane.control = connect()

        def unplug(interval):
            self.run.assert_not_called()
            self.assertFalse(lease.listening)
            for peer in peers:
                self.assertEqual(peer.recv(1, socket.MSG_DONTWAIT), b"")
            self.assertTrue(os.path.samestat(os.fstat(lease.fd), d.raw.stat()))
            self.assertTrue(worker.HOLD.exists())
            d.raw.unlink()
            d.proc.rmdir()

        with patch.object(worker.time, "sleep", side_effect=unplug) as wait:
            d.owner_lost()
        wait.assert_called_once()
        self.assertIsNone(lease.fd)
        self.assertEqual(self.unloads, 1)
        self.assertFalse(worker.HOLD.exists())

    def test_static_insert_owner_loss_disconnects_before_removal(self):
        with patch.object(insert.InsertLease, "load_bundle"):
            lease = insert.InsertLease()
        self.check_insert_owner_loss(lease, ())

    def test_live_insert_owner_loss_disconnects_before_removal(self):
        lease = insert.LiveInsertLease(lanes=2)
        self.check_insert_owner_loss(lease, lease.slots)

    def test_owner_eof_waits_for_disappearance_before_exact_detach(self):
        self.device.proc.mkdir()
        self.messages = self.messages.splitlines()[0]

        def wait(interval):
            self.assertEqual(self.unloads, 0)
            if self.device.proc.exists():
                self.run.assert_not_called()
                self.device.proc.rmdir()
            else:
                self.messages += f"\nua_apollo {self.device.dev.name}: ua_remove: surprise=1"

        with patch.object(worker.time, "sleep", side_effect=wait) as sleep:
            self.device.serve(Stream(b"ping\n"))
        self.assertEqual(sleep.call_count, 2)
        self.assertEqual(self.unloads, 1)
        self.assertFalse(worker.HOLD.exists())

    def test_termination_while_orphaned_or_failed_request_leaves_driver_alone(self):
        self.device.proc.mkdir()
        for invalid in (b"other\n", b"sto"):
            with self.assertRaises(RuntimeError):
                self.device.serve(Stream(invalid))
        with patch.object(worker.time, "sleep", side_effect=lambda _: self.device.terminate(Mock())):
            self.device.serve(Stream(b""))
        self.run.assert_not_called()
        self.assertEqual(self.unloads, 0)
        self.assertTrue(worker.HOLD.exists())

    def test_owner_loss_during_failed_command_never_dispatches_detach(self):
        self.device.gate = Mock(side_effect=ConnectionError("failed gate"))
        with self.assertRaisesRegex(ConnectionError, "failed gate"):
            self.device.serve(Stream(b"stop\n"))
        self.run.assert_not_called()
        self.assertTrue(worker.HOLD.exists())

    def test_reset_after_revoke_has_same_guards_as_eof(self):
        sock = Stream(b"")
        sock.recv = Mock(side_effect=ConnectionResetError())
        self.messages = self.messages.replace("surprise=1", "surprise=0")
        with self.assertRaisesRegex(RuntimeError, "no matching physical removal"):
            self.device.serve(sock)
        self.assertEqual(self.unloads, 0)
        self.assertTrue(worker.HOLD.exists())

    def test_journal_timeout_never_retries_a_command(self):
        self.run.side_effect = sp.TimeoutExpired("journalctl", 30)
        with self.assertRaises(sp.TimeoutExpired):
            self.device.serve(Stream(b"detach\n"))
        self.run.assert_called_once()
        self.assertEqual(self.run.call_args.args[0], "/usr/bin/journalctl")
        self.assertTrue(worker.HOLD.exists())

    def test_slow_session_read_can_finish_but_never_extends_marker_polling(self):
        now = 0

        def delayed(*args, **kwargs):
            nonlocal now
            now += 5
            return self.command(*args, **kwargs)

        self.run.side_effect = delayed
        with patch.object(worker.time, "monotonic", side_effect=lambda: now):
            self.device.removal_event(now + 3)
            self.assertEqual(self.run.call_count, 1)
            self.messages = self.messages.splitlines()[0]
            with self.assertRaisesRegex(RuntimeError, "no matching physical removal"):
                self.device.removal_event(now + 3)
            self.assertEqual(self.run.call_count, 2)

    def test_late_journal_markers_are_waited_for_once(self):
        d = self.device
        d.upstream = (slot(22),)
        for stopped, finished, marker in (
            (False, False, "registered as /dev/ua_apollo4"),
            (True, False, validation.RECEIPT),
            (True, True, "ua_remove: surprise=0"),
        ):
            log = f"ua_apollo {d.dev.name}: {marker}"
            self.run.side_effect = [f"ua_apollo {slot(22)}: {marker}", log]
            with patch.object(worker.time, "sleep") as sleep, patch.object(validation, "log_check") as check:
                check.return_value = validation.NATIVE
                d.journal(stopped, finished)
            sleep.assert_called_once()
            check.assert_called_once_with(log, d.dev.name, stopped, finished, upstream=d.upstream,
                                          preflight=False, primed=False, insert=None)

    def test_detach_on_replug_never_touches_registers_or_gates(self):
        dev = endpoint(self.device.dev)
        (dev / "enable").write_text("0")
        self.device.request("detach")
        self.assertEqual(self.unloads, 1)
        self.assertEqual({p.name for p in dev.iterdir()}, {"uevent", "enable"})
        self.assertFalse(worker.HOLD.exists())
        self.assertFalse(worker.RULE.exists())

    def test_mismatching_or_duplicate_removal_never_unloads(self):
        good = self.messages
        for bad in (good.replace("surprise=1", "surprise=0"), good + good,
                    good.replace("ua_apollo4", "ua_apollo2"), good.replace(slot(21), slot(22))):
            self.messages = bad
            with patch.object(worker.time, "monotonic", side_effect=[0, 0, 4]), \
                    self.assertRaisesRegex(RuntimeError, "no matching physical removal"):
                self.device.request("detach")
        self.assertEqual(self.unloads, 0)
        self.assertTrue(worker.HOLD.exists())

    def test_owner_loss_allows_final_descriptor_to_close_before_detach(self):
        refs = worker.MOD / "refcnt"
        refs.write_text("1")

        def close_last_handle(_):
            self.assertEqual(self.unloads, 0)
            self.assertTrue(worker.HOLD.exists())
            refs.write_text("0")

        with patch.object(worker.time, "sleep", side_effect=close_last_handle) as wait:
            self.device.serve(Stream(b""))
        wait.assert_called_once()
        self.assertEqual(self.unloads, 1)
        self.assertFalse(worker.HOLD.exists())

    def test_detach_rejects_busy_module_or_wrong_replacement(self):
        (worker.MOD / "refcnt").write_text("1")
        with patch.object(worker.time, "monotonic", side_effect=[0, 0, 3]), \
                self.assertRaisesRegex(RuntimeError, "still in use"):
            self.device.request("detach")
        self.assertEqual(self.unloads, 0)
        self.assertTrue(worker.HOLD.exists())
        (worker.MOD / "refcnt").write_text("0")
        dev = endpoint(self.device.dev, subsystem="1A00:0010")
        (dev / "enable").write_text("0")
        with self.assertRaisesRegex(RuntimeError, "unexpected PCI"):
            self.device.request("detach")
        self.assertEqual(self.unloads, 0)
        self.assertTrue(worker.HOLD.exists())


class LiveOwner(Offline):
    def setUp(self):
        super().setUp()
        self.owner = worker.Device(42)
        self.owner.phase = "revoke"
        self.owner.live_title = Mock(return_value=True)
        self.lease = self.owner.insert = insert.LiveInsertLease()
        self.lease.device = self.owner
        self.lease.port, self.peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.use(self.peer)
        self.addCleanup(self.lease.close)
        self.owner.request("activate")
        self.hosts = []

        def host(fd, bundle, *, streaming, lane=0, peers=None, capacity=1, input_bank=None, additional=()):
            self.assertTrue(streaming)
            result = Mock(lane=lane, peers=peers, code=bundle.code, key=bundle.key, bound=False, queries=0, inserts=0,
                          handle=len(self.hosts)+1, polls=0, edits=0, canceled=False, quota=False,
                          render_id=getattr(bundle, "render_id", 2130),
                          uploads=10, fills=14, tx=59, writes=28)
            result.pool_request.return_value = getattr(bundle, "request", ({}, [], [0, 0, 0]))
            result.physical = bundle.key in profile.INPUT_FX
            if bundle.key in profile.PRECISION:
                result.render_ids = (result.render_id,)
                result.board_ids = (2064,)
            result.input_bank = input_bank
            result.additional = additional
            if result.physical:
                self.assertEqual(capacity, 4)
                result.handle = None
                result.uploads, result.fills = 3, 16
                result.writes = 18 if bundle.key == "1176-rec" else 19

            def authorize():
                result.queries = 1
                return bundle.allowed

            def start():
                result.queries = 2
                if result.physical:
                    result.handle = len(self.hosts)
                if getattr(bundle, "canceled", False):
                    result.canceled = True
                    result.inserts = 1
                    result.uploads = len(bundle.modules)
                    result.tx = result.uploads + 3 + 2  # Two pre-START SERVICE reads.
                    if result.physical:
                        result.tx = 31
                    return False
                if getattr(bundle, "quota", False):
                    result.quota = True
                    result.handle = None
                    return False
                if result.physical:
                    result.tx, result.bound = 39, True
                    if input_bank:
                        result.tx = 52
                        if bundle.render_id == 2080:
                            result.tx, result.fills, result.uploads = 53, 13, 8
                        if bundle.render_id == 2190:
                            result.tx, result.fills, result.uploads = 119, 38, 14
                        result.writes = (35 if bundle.render_id == 2190 else 18) + bundle.key.endswith("-mon")
                    if additional:
                        self.assertEqual([b.key for b, _ in additional], ["1176-mon"] * 2)
                        result.tx, result.fills, result.writes = 118, 28, 41
                return True

            result.authorize.side_effect = authorize
            result.start.side_effect = start
            result.live.side_effect = lambda port: setattr(result, "bound", True)
            result.destroy.side_effect = lambda **kwargs: setattr(result, "inserts", 1)
            self.hosts.append(result)
            return result

        self.bundle = SimpleNamespace(code=2, key="gray", modules={}, allowed=True)
        self.lease.load_bundle = Mock(return_value=self.bundle)
        self.profiles = {"gray": self.bundle, "bx20": SimpleNamespace(
            code=9, key="bx20", modules={}, allowed=True)}
        self.use(patch.dict(sys.modules, desktop_1176=SimpleNamespace(Host=host),
                            desktop_classics=SimpleNamespace(PROFILES=self.profiles)))
        self.stage = self.use(patch.object(insert, "resources"))

    def exchange(self, op, seq, *, code=2, status=0):
        if op == insert.LOAD and code & 0xffff == 11:
            code |= 6 << 8
        return self.exchange_wire(op, seq, code=code, status=status)

    def exchange_wire(self, op, seq, *, code, status):
        self.peer.send(insert.FRAME.pack(op, seq, code))
        if status == 2:
            with self.assertRaises(RuntimeError):
                self.lease.packet()
        else:
            self.lease.packet()
        data, fds, flags, _ = socket.recv_fds(self.peer, 13, 1, socket.MSG_DONTWAIT)
        self.assertEqual(insert.FRAME.unpack(data), (op | insert.REPLY, seq, status))
        self.assertEqual(len(fds), int(op == insert.LOAD and status == 0))
        if fds:
            return self.use(socket.socket(fileno=fds[0]))

    def multi(self, lanes=2):
        old = self.lease
        self.lease = self.owner.insert = insert.LiveInsertLease(lanes=lanes)
        self.lease.device = self.owner
        self.lease.port, old.port = old.port, None
        self.addCleanup(self.lease.close)
        self.owner.request("activate")
        self.profiles["1176"] = SimpleNamespace(code=0, key="1176", allowed=True,
                                                modules=dict.fromkeys(("a", "b", "c")))
        self.bundle.modules = dict.fromkeys("cdefghijkl")
        self.lease.load_bundle = Mock(side_effect=self.profiles.__getitem__)


class LiveInserts(LiveOwner):
    def test_capacity_reply_requires_tag_and_confirmed_memory_or_quota_refusal(self):
        self.multi(4)
        tag = insert.LOAD_STATUS
        self.exchange(insert.LOAD, 1, code=tag)
        self.exchange(insert.ACTIVATE, 1, code=0)
        gray = (1 << 16) | 2
        self.bundle.request = ({}, [(0, 16382, 0, 0)], [0, 0, 0])
        self.exchange(insert.LOAD, 2, code=gray | tag, status=3)
        self.hosts[-1].authorize.assert_not_called()
        self.bundle.request = ({}, [], [0, 0, 0])
        self.bundle.allowed = False
        self.exchange(insert.LOAD, 3, code=gray | tag, status=1)
        self.hosts[-1].start.assert_not_called()
        self.bundle.allowed = self.bundle.quota = True
        self.exchange(insert.LOAD, 4, code=gray | tag, status=3)
        self.assertTrue(self.lease.history[-1].quota)
        self.assertEqual(self.lease.active_key(), "1176")
        self.exchange(insert.RELEASE, 1, code=0)
        self.bundle.quota = False
        self.exchange(insert.LOAD, 5, code=2 | tag)
        self.exchange(insert.ACTIVATE, 5, code=2 | tag, status=2)
        self.hosts[-1].live.assert_not_called()
        self.exchange(insert.ACTIVATE, 5, code=2)
        self.exchange(insert.RELEASE, 5, code=2 | tag, status=2)
        self.hosts[-1].destroy.assert_not_called()
        self.exchange(insert.RELEASE, 5, code=2)
        self.assertEqual(self.lease.events, [(1, True), (1, False), (5, True), (5, False)])

    def test_four_units_can_overflow_code_before_authorization(self):
        self.multi(4)
        # Exact pool-0 totals. Aggregate the three common modules shared
        # by 88RS and Moog XL, and the remaining code of each title.
        for key, code, words, shared in (("neve88", 16, 4500, True), ("moogxl", 27, 4460, True),
                                          ("raw", 35, 4098, False), ("subsynth", 36, 4610, False)):
            modules = {key: (0, words)}
            if shared:
                modules["common"] = (0, 574)
            self.profiles[key] = SimpleNamespace(key=key, code=code, modules=modules, allowed=True,
                                                 request=(modules, [], [0, 0, 0]))
        for lane, code in enumerate((16, 27, 35)):
            self.exchange(insert.LOAD, lane + 1, code=lane << 16 | code)
            self.exchange(insert.ACTIVATE, lane + 1, code=lane << 16 | code)
        counts = self.lease.counts()
        self.exchange(insert.LOAD, 4, code=3 << 16 | 36, status=1)  # 19,236 > 16,382
        self.hosts[3].authorize.assert_not_called()
        self.hosts[3].start.assert_not_called()
        self.assertEqual(self.stage.call_count, 3)
        self.assertEqual(self.lease.counts(), counts)
        self.assertEqual(self.lease.active_key(), "neve88,moogxl,raw")
        for host in self.hosts[:3]:
            host.destroy.assert_not_called()
            host.invalidate.assert_not_called()
        # A second Raw shares code, but still consumes a fourth unit.
        self.exchange(insert.LOAD, 5, code=3 << 16 | 35)
        self.exchange(insert.ACTIVATE, 5, code=3 << 16 | 35)
        self.assertEqual(self.lease.active_key(), "neve88,moogxl,raw,raw")

    def test_pool_boundaries_round_per_row_and_take_maximum_scratch(self):
        # 32 retained + 6 shared + 2 * (2 + 3728) private + 690 scratch.
        request = ({"a": (2, 5)}, [(2, 1, 0, 0), (2, 3727, 0, 0)], [0, 689, 0])
        self.assertTrue(insert.pools_fit([request, request]))
        self.assertFalse(insert.pools_fit([request, request, ({}, [], [0, 691, 0])]))
        self.assertFalse(insert.pools_fit([request, request, ({"b": (2, 1)}, [], [0, 0, 0])]))

    def test_four_shared_copies_release_only_once(self):
        self.multi(4)
        for lane in range(4):
            self.exchange(insert.LOAD, lane + 1, code=lane << 16)
            self.exchange(insert.ACTIVATE, lane + 1, code=lane << 16)
        self.assertEqual(self.lease.active_key(), "1176,1176,1176,1176")
        self.assertEqual([h.peers() for h in self.hosts], [(3, 3)] * 4)
        self.exchange(insert.RELEASE, 3, code=2 << 16)
        self.exchange(insert.LOAD, 5, code=(2 << 16) | 2)
        self.exchange(insert.ACTIVATE, 5, code=(2 << 16) | 2)
        self.assertEqual(self.lease.active_key(), "1176,1176,gray,1176")
        for lane in (1, 0, 3):
            self.exchange(insert.RELEASE, lane + 1, code=lane << 16)
            self.assertEqual(self.lease.counts().releases(), 2 if lane == 3 else 0)
        self.exchange(insert.RELEASE, 5, code=(2 << 16) | 2)
        counts = self.lease.counts()
        self.assertEqual(counts.releases(), 12)
        self.assertEqual(counts.marker(), "plug-in host: instance 5 retired on DSP input 26")
        _, uploads, _, _, _, stops, released = counts.sent(1, False, True)
        self.assertEqual((uploads, stops, released), (17, 6, 17))

    def test_duplicate_modules_and_peer_replacement(self):
        self.multi()
        left = self.exchange(insert.LOAD, 1, code=0)
        self.exchange(insert.ACTIVATE, 1, code=0)
        right = self.exchange(insert.LOAD, 2, code=65536)
        self.exchange(insert.ACTIVATE, 2, code=65536)
        self.assertEqual(self.lease.active_key(), "1176,1176")
        self.assertEqual([h.peers() for h in self.hosts], [(1, 1)] * 2)
        self.exchange(insert.RELEASE, 1, code=0)
        self.assertEqual(left.recv(1), b"")
        self.assertEqual(self.lease.counts().releases(), 0)
        self.assertEqual(self.hosts[-1].peers(), (0, 0))
        self.exchange(insert.LOAD, 3)
        self.exchange(insert.ACTIVATE, 3)
        self.assertEqual(self.lease.active_key(), "gray,1176")
        self.exchange(insert.RELEASE, 2, code=65536)
        self.assertEqual(right.recv(1), b"")
        self.assertEqual(self.lease.counts().releases(), 2)
        self.assertEqual(self.lease.active_key(), "gray")
        self.exchange(insert.RELEASE, 3)
        counts = self.lease.counts()
        self.assertEqual(counts.sent(0, True, False), (6, 0, 0, 0, 0, 0, 0))
        self.assertEqual(counts.sent(1, True, False), (276, 17, 70, 7, 192, 0, 12))
        self.assertEqual(counts.sent(1, False, True), (277, 17, 70, 7, 192, 4, 17))
        self.assertIn("DSP 1 teardown consumed: 0 stops, 0 releases since probe", counts.lane_events())
        self.assertEqual(counts.marker(), "plug-in host: instance 3 retired on DSP input 24")

    def test_dual_rejects_pending_peer_load_wrong_lane_and_spring(self):
        self.multi()
        self.exchange(insert.LOAD, 1, code=65536+9, status=1)
        self.assertFalse(self.hosts)
        self.exchange(insert.LOAD, 2, code=65536+2)
        self.exchange(insert.LOAD, 3, status=2)
        self.exchange(insert.ACTIVATE, 2, status=2)
        self.exchange(insert.RELEASE, 2, status=2)
        self.hosts[-1].live.assert_not_called()
        self.hosts[-1].destroy.assert_not_called()
        self.assertEqual(len(self.hosts), 1)

    def test_fourth_unavailable_before_create_preserves_three_bound_instances(self):
        self.multi(4)
        for lane in range(3):
            self.exchange(insert.LOAD, lane + 1, code=lane << 16)
            self.exchange(insert.ACTIVATE, lane + 1, code=lane << 16)
        self.stage.side_effect = insert.StageUnavailable("unavailable before CREATE")
        self.exchange(insert.LOAD, 4, code=(3 << 16) | 2, status=1)
        self.hosts[3].start.assert_not_called()
        self.assertEqual(self.lease.active_key(), "1176,1176,1176")
        self.assertTrue(all(h.bound for h in self.hosts[:3]))
        self.assertEqual(self.lease.counts().sent(0, True, False)[0], 7)
        self.stage.side_effect = None
        self.exchange(insert.LOAD, 5, code=(3 << 16) | 2)
        self.exchange(insert.ACTIVATE, 5, code=(3 << 16) | 2)
        self.assertEqual(self.lease.active_key(), "1176,1176,1176,gray")
        for h in self.hosts:
            h.destroy.assert_not_called()

    def test_four_edits_and_pending_release_share_one_turn(self):
        self.multi(4)
        clients = []
        for lane in range(4):
            clients.append(self.exchange(insert.LOAD, lane + 1, code=lane << 16))
            self.exchange(insert.ACTIVATE, lane + 1, code=lane << 16)
        order = []
        for slot, client in zip(self.lease.slots, clients):
            slot.host.service.side_effect = lambda s=slot: order.append(s.control.recv(1))
            client.send(bytes([slot.index]))
            client.send(b"next")
        self.peer.send(insert.FRAME.pack(insert.RELEASE, 3, 2 << 16))
        supervisor, remote = socket.socketpair()

        def finish(**kwargs):
            order.append("release")
            self.hosts[2].inserts = 1
            remote.send(b"q")

        self.hosts[2].destroy.side_effect = finish
        with supervisor, remote:
            self.lease.wait(supervisor)
        self.assertEqual(order, [b"\x00", b"\x01", b"\x02", b"\x03", "release"])
        self.assertEqual(self.lease.active_key(), "1176,1176,1176")

    def test_dual_control_fairness_and_stopped_retirement(self):
        self.multi()
        a = self.exchange(insert.LOAD, 1)
        self.exchange(insert.ACTIVATE, 1)
        b = self.exchange(insert.LOAD, 2, code=65536)
        self.exchange(insert.ACTIVATE, 2, code=65536)
        order = []
        supervisor, remote = socket.socketpair()

        def service(slot):
            order.append(slot.control.recv(1))
            if len(order) == 2:
                remote.send(b"q")

        for slot in self.lease.slots:
            slot.host.service.side_effect = lambda s=slot: service(s)
        a.send(b"a")
        a.send(b"c")
        b.send(b"b")
        with supervisor, remote:
            self.lease.wait(supervisor)
        self.assertEqual(order, [b"a", b"b"])
        self.lease.quiesce()
        self.lease.retire(True)
        self.assertEqual([entry.sequence for entry in self.lease.history], [2, 1])
        self.assertEqual(self.lease.counts().releases(), 12)
        for h in self.hosts:
            h.destroy.assert_called_once_with(transported=True)
            h.invalidate.assert_called_once()

    def test_denial_release_before_activation_and_repeat_load(self):
        self.owner.live_title.return_value = False
        self.exchange(insert.LOAD, 1, status=1)
        self.assertFalse(self.hosts)
        self.owner.live_title.return_value = True
        self.bundle.allowed = False
        self.exchange(insert.LOAD, 2, status=1)
        self.hosts[-1].start.assert_not_called()
        self.stage.assert_not_called()
        self.bundle.allowed = True
        old = self.exchange(insert.LOAD, 3)
        self.exchange(insert.RELEASE, 3)
        self.hosts[-1].live.assert_not_called()
        self.hosts[-1].destroy.assert_called_once_with(running=True)
        self.assertEqual(old.recv(1), b"")
        active = self.exchange(insert.LOAD, 4)
        self.exchange(insert.ACTIVATE, 4)
        self.hosts[-1].live.assert_called_once_with(self.lease.slots[0].control)
        active.close()
        self.exchange(insert.RELEASE, 4)
        self.assertEqual(self.lease.counts().sent(0, True, False), (5, 0, 0, 0, 0, 0, 0))
        self.assertEqual(self.lease.counts().sent(1, True, False), (126, 25, 54, 5, 62, 0, 20))
        self.assertEqual(self.lease.load_bundle.call_count, 3)
        self.assertTrue(all(h.invalidate.call_count == 1 for h in self.hosts))

    def test_eqpst_start_estale_closes_both_clients_without_another_command(self):
        import errno

        self.paired()
        mono = self.exchange(insert.LOAD, 1, code=0)
        self.exchange(insert.ACTIVATE, 1, code=0)
        self.assertEqual(self.lease.active_key(), "1176")
        control = self.lease.slots[0].control
        desktop = sys.modules["desktop_1176"]
        build = desktop.Host

        def stale_pair(*args, **kwargs):
            pair = build(*args, **kwargs)
            pair.start.side_effect = OSError(errno.ESTALE, "uncertain EQPST START")
            return pair

        self.peer.send(insert.FRAME.pack(insert.LOAD, 2, 2 << 16 | 12))
        supervisor, remote = socket.socketpair()
        with supervisor, remote, patch.object(desktop, "Host", stale_pair):
            self.lease.wait(supervisor)
        self.assertTrue(self.lease.failed)
        self.assertFalse(self.lease.listening)
        self.assertEqual(self.peer.recv(13, socket.MSG_DONTWAIT), insert.FRAME.pack(insert.LOAD | insert.REPLY, 2, 2))
        self.assertEqual(self.peer.recv(1, socket.MSG_DONTWAIT), b"")
        self.assertEqual(mono.recv(1, socket.MSG_DONTWAIT), b"")
        self.peer.close()
        mono.close()

        # Even a pending shutdown request must not retire an uncertain route.
        stream = Stream(b"quiesce\nstop\n")
        with patch.object(self.owner, "request") as request:
            self.owner.serve(stream)
        request.assert_not_called()
        self.assertEqual(stream.replies, [profile.GREETING, b"ok quiesce\n", b"fault stop\n"])
        first, pair = self.hosts
        self.assertEqual((pair.key, pair.lane), ("eqpst", 2))
        self.assertEqual(self.lease.events, [(1, True)])
        self.assertEqual(first.method_calls, [call.pool_request(self.profiles["1176"].modules),
                                              call.authorize(), call.start(), call.live(control), call.invalidate()])
        self.assertEqual(pair.method_calls, [call.pool_request(self.profiles["eqpst"].modules),
                                             call.authorize(), call.start(), call.invalidate()])

    def test_failed_operation_latches_and_blocks_queued_requests(self):
        self.exchange(insert.LOAD, 1)
        self.hosts[-1].live.side_effect = RuntimeError("unconfirmed")
        self.peer.send(insert.FRAME.pack(insert.ACTIVATE, 1, 2))
        self.peer.send(insert.FRAME.pack(insert.RELEASE, 1, 2))
        supervisor, remote = socket.socketpair()
        with supervisor, remote:
            self.lease.wait(supervisor)
        self.assertTrue(self.lease.failed)
        # An unread pipelined RELEASE can reset the peer on close.
        self.assertIsNone(self.lease.port)
        self.hosts[-1].destroy.assert_not_called()

    def test_stale_release_and_wrong_class_never_destroy(self):
        self.exchange(insert.LOAD, 1)
        self.exchange(insert.RELEASE, 2, status=2)
        self.exchange(insert.RELEASE, 1, code=0, status=2)
        self.hosts[-1].destroy.assert_not_called()

    def test_shutdown_wins_and_ping_reports_only_bound_title(self):
        self.exchange(insert.LOAD, 1)
        self.exchange(insert.ACTIVATE, 1)
        self.peer.send(insert.FRAME.pack(insert.RELEASE, 1, 2))
        stream = Stream(b"ping\nquiesce\ndetach\n")
        self.owner.detach = Mock()
        self.owner.revoke = Mock()
        with patch.object(insert.select, "select", return_value=([stream, self.lease.port], [], [])):
            self.owner.serve(stream)
        self.assertEqual(stream.replies, [profile.GREETING, b"active gray\n", b"ok quiesce\n",
                                          b"ok detach\n"])
        self.hosts[-1].destroy.assert_not_called()
        self.assertFalse(self.lease.listening)

    def test_failed_initial_lane_probe_preserves_empty_session(self):
        self.lease.close()
        self.owner.insert = lease = insert.LiveInsertLease()
        lease.port, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        peer.close()
        stream = Stream(b"activate\nping\nquiesce\nstop\nremove\n")
        self.owner.gate = Mock()
        self.owner.remove = Mock()
        self.owner.revoke = Mock()
        self.owner.serve(stream)
        self.assertEqual(stream.replies, [profile.GREETING, b"inactive activate\n", b"inactive ping\n",
                                          b"ok quiesce\n", b"ok stop\n", b"ok remove\n"])
        self.assertEqual(lease.counts(), validation.Insert())
        self.owner.gate.assert_called_once_with("stop")

    def paired(self, lanes=4):
        self.multi(lanes)
        self.profiles["eqpst"] = SimpleNamespace(code=12, key="eqpst", render_id=2067,
                                                      modules={"eq": None}, allowed=True)
        self.profiles["bx20st"] = SimpleNamespace(code=11, key="bx20st", render_id=2181,
                                                       modules={"spring": None}, allowed=True)
        self.lease.load_bundle.side_effect = lambda key, **kwargs: self.profiles[key]

    def delay_pair(self, key):
        p = profile.PAIRED[key]
        self.profiles[key] = SimpleNamespace(code=p.code, key=key, modules={key: None},
                                             render_id=p.render_id, allowed=True)
        return p.code

    def start_pair(self, lane, seq, key="bx20st"):
        code = lane << 16 | (11 if key == "bx20st" else self.delay_pair(key))
        port = self.exchange(insert.LOAD, seq, code=code)
        self.lease.load_bundle.assert_called_with(key, pair=lane // 2)
        self.peer.send(insert.FRAME.pack(insert.ACTIVATE, seq, code))
        self.lease.packet()
        self.assertEqual(port.recv(2), b"W")
        return port

    def test_delay_l_allows_longer_pilot_tail_only_until_quiet(self):
        self.paired()
        for seq, key, deadline in ((1, "pdelayst", 15), (2, "pdelaylst", 19)):
            with patch.object(insert.time, "monotonic", return_value=101):
                port = self.start_pair(0, seq, key)
                self.assertEqual(self.lease.wet_deadline, 101 + deadline)
                port.send(b"Q")
                self.lease.wet_reply([self.lease.slots[0].control])
                self.assertIsNone(self.lease.wet_slot)
                self.assertEqual(self.peer.recv(13), insert.FRAME.pack(insert.ACTIVATE | insert.REPLY, seq, 0))
            self.exchange(insert.RELEASE, seq, code=profile.PAIRED[key].code)
        self.assertIn("retired on DSP input 24", self.lease.counts().marker())

    def test_mono_tails_require_quiet_or_stopped_cleanup(self):
        self.multi(4)
        self.check_tails(("cs1", 28, 2064), ("realverb", 37, 2066))

    def test_stereo_tails_require_quiet_or_stopped_cleanup(self):
        self.paired()
        self.check_tails(("realverbst", 57, 2066), ("cs1st", 58, 2064))

    def check_tails(self, quiet, held):
        for seq, (key, code, render_id), receipt in ((1, quiet, b"Q"), (2, held, b"T")):
            self.profiles[key] = SimpleNamespace(code=code, key=key, modules={}, allowed=True, render_id=render_id)
            port = self.exchange(insert.LOAD, seq, code=code)
            self.peer.send(insert.FRAME.pack(insert.ACTIVATE, seq, code))
            self.lease.packet()
            self.assertEqual(port.recv(2, socket.MSG_DONTWAIT), b"W")
            port.send(receipt)
            self.lease.wet_reply([self.lease.slots[0].control])
            status = 0 if receipt == b"Q" else 3
            self.assertEqual(self.peer.recv(13), insert.FRAME.pack(insert.ACTIVATE | insert.REPLY, seq, status))
            self.exchange(insert.RELEASE, seq, code=code, status=0 if receipt == b"Q" else 2)
        self.hosts[-1].destroy.assert_not_called()

    def test_same_license_family_does_not_substitute_paired_profiles(self):
        self.paired()
        for index, key in enumerate(("silverst", "la2st")):
            code = profile.PAIRED[key].code
            self.profiles[key] = SimpleNamespace(code=code, key=key, render_id=2130,
                                                 modules=self.bundle.modules, allowed=True)
            request = (2 * index << 16) | code
            self.exchange(insert.LOAD, index + 1, code=request)
            self.lease.load_bundle.assert_called_with(key, pair=index)
            self.exchange(insert.ACTIVATE, index + 1, code=request)
        self.assertEqual(self.lease.active_key(), "silverst,la2st")
        self.exchange(insert.RELEASE, 1, code=43)
        self.assertEqual(self.lease.active_key(), "la2st")
        self.exchange(insert.RELEASE, 2, code=2 << 16 | 44)

    def test_gray_pair_uses_one_handle_and_blocks_both_rails(self):
        self.paired()
        self.profiles["grayst"] = SimpleNamespace(code=42, key="grayst", render_id=2130,
                                                  modules=self.bundle.modules, allowed=True)
        self.exchange(insert.LOAD, 1, code=1 << 16 | 42, status=1)
        self.owner.live_title.assert_not_called()
        self.exchange(insert.LOAD, 2, code=42)
        self.lease.load_bundle.assert_called_with("grayst", pair=0)
        self.exchange(insert.ACTIVATE, 2, code=42)
        for seq, code in enumerate((2, 1 << 16 | 2, 12), 3):
            self.exchange(insert.LOAD, seq, code=code, status=1)
        self.assertEqual(len(self.hosts), 1)
        self.exchange(insert.LOAD, 6, code=2 << 16 | 42)
        self.lease.load_bundle.assert_called_with("grayst", pair=1)
        self.exchange(insert.ACTIVATE, 6, code=2 << 16 | 42)
        self.assertEqual(self.lease.active_key(), "grayst,grayst")
        self.assertEqual([h.peers() for h in self.hosts], [(1, 2), (1, 2)])
        self.exchange(insert.RELEASE, 2, code=42)
        self.assertEqual(self.lease.active_key(), "grayst")
        self.exchange(insert.RELEASE, 6, code=2 << 16 | 42)
        counts = self.lease.counts()
        self.assertEqual(counts.releases(), 10)
        self.assertIn("retired on DSP input 26", counts.marker())

    def test_two_eqp_pairs_share_modules_until_last_release(self):
        self.paired()
        for seq, lane in ((1, 2), (2, 0)):
            code = lane << 16 | 12
            self.exchange(insert.LOAD, seq, code=code)
            self.lease.load_bundle.assert_called_with("eqpst", pair=lane // 2)
            self.exchange(insert.ACTIVATE, seq, code=code)
        self.exchange(insert.RELEASE, 1, code=2 << 16 | 12)
        self.assertEqual(self.lease.active_key(), "eqpst")
        self.lease.retire(started=True)
        counts = self.lease.counts()
        self.assertIn("retired on DSP input 24", counts.marker())
        self.assertEqual([(i.shared_uploads, i.shared_releases) for i in counts.previous],
                         [(0, 1), (1, 0)])

    def test_eqp_and_realverb_share_four_lanes_with_independent_activation(self):
        self.paired()
        self.exchange(insert.LOAD, 1, code=1 << 16 | 12, status=1)
        self.owner.live_title.assert_not_called()
        self.exchange(insert.LOAD, 2, code=12)
        self.lease.load_bundle.assert_called_with("eqpst", pair=0)
        self.exchange(insert.ACTIVATE, 2, code=12)
        self.assertIsNone(self.lease.wet_slot)
        for seq, code in enumerate((0, 1 << 16, 11, 12), 3):
            self.exchange(insert.LOAD, seq, code=code, status=1)
        port = self.start_pair(2, 7, "realverbst")
        port.send(b"Q")
        self.lease.wet_reply([self.lease.slots[2].control])
        self.assertEqual(self.peer.recv(13), insert.FRAME.pack(insert.ACTIVATE | insert.REPLY, 7, 0))
        self.assertEqual(self.lease.active_key(), "eqpst,realverbst")
        self.assertEqual([h.peers() for h in self.hosts], [(1, 2), (1, 2)])
        self.exchange(insert.RELEASE, 2, code=12)
        self.assertEqual(self.hosts[-1].peers(), (0, 0))
        self.exchange(insert.RELEASE, 7, code=2 << 16 | 57)
        counts = self.lease.counts()
        self.assertIn("retired on DSP input 26", counts.marker())
        wrong = counts.previous[0]._replace(charge=counts.previous[1].charge)
        with self.assertRaisesRegex(RuntimeError, "invalid stereo placement"):
            counts._replace(previous=(wrong, counts.previous[1])).marker()

    def test_legacy_spring_load_consumes_only_its_generation(self):
        self.paired()
        before = self.lease.counts()
        self.exchange_wire(insert.LOAD, 1, code=11, status=1)
        self.assertEqual(self.lease.sequence, 1)
        self.assertEqual(self.lease.slots[0].sequence, 0)
        self.assertEqual(self.lease.counts(), before)
        self.owner.live_title.assert_not_called()
        self.lease.load_bundle.assert_not_called()
        self.stage.assert_not_called()
        self.assertFalse(self.hosts)

        self.exchange_wire(insert.LOAD, 2, code=0x060b, status=0)
        self.assertEqual(self.lease.slots[0].host.code, 11)
        self.lease.load_bundle.assert_called_once_with("bx20st", pair=0)
        self.exchange_wire(insert.LOAD, 3, code=11, status=1)
        self.assertEqual(self.lease.slots[0].sequence, 2)
        self.exchange_wire(insert.RELEASE, 2, code=11, status=0)
        self.exchange_wire(insert.LOAD, 4, code=2, status=0)
        self.exchange_wire(insert.ACTIVATE, 4, code=2, status=0)
        self.exchange_wire(insert.RELEASE, 4, code=2, status=0)
        self.assertEqual(self.lease.events, [(2, True), (2, False), (4, True), (4, False)])

    def test_spring_load_tag_is_specific_to_class_width_and_operation(self):
        self.paired()
        for code in (0x050b, 0x070b, 0x060c, 0x0609, 4 << 16 | 0x060b):
            self.exchange_wire(insert.LOAD, 1, code=code, status=2)
        self.exchange_wire(insert.LOAD, 2, code=11, status=2)
        self.assertEqual(self.lease.sequence, 0)
        self.owner.live_title.assert_not_called()
        self.lease.load_bundle.assert_not_called()
        self.stage.assert_not_called()
        self.exchange_wire(insert.LOAD, 1, code=0x060b, status=0)
        self.exchange_wire(insert.ACTIVATE, 1, code=0x060b, status=2)
        self.exchange_wire(insert.RELEASE, 1, code=0x060b, status=2)
        self.hosts[0].live.assert_not_called()
        self.hosts[0].destroy.assert_not_called()
        self.exchange_wire(insert.RELEASE, 1, code=11, status=0)

    def test_spring_exclusive_on_first_pair_in_both_load_orders(self):
        self.paired()
        for seq, lane in enumerate((1, 2, 3), 1):
            self.exchange(insert.LOAD, seq, code=lane << 16 | 11, status=1)
        self.owner.live_title.assert_not_called()
        self.lease.load_bundle.assert_not_called()
        port = self.start_pair(0, 4)
        port.send(b"Q")
        self.lease.wet_reply([self.lease.slots[0].control])
        self.assertEqual(self.peer.recv(13), insert.FRAME.pack(insert.ACTIVATE | insert.REPLY, 4, 0))
        before = self.lease.counts()
        for seq, code in enumerate((0, 1 << 16, 2 << 16, 3 << 16, 11, 2 << 16 | 12), 5):
            self.exchange(insert.LOAD, seq, code=code, status=1)
        self.assertEqual(self.lease.counts(), before)
        self.assertEqual(self.lease.active_key(), "bx20st")
        self.assertEqual(self.owner.live_title.call_count, 1)
        self.assertEqual(self.stage.call_count, 1)
        self.exchange(insert.RELEASE, 4, code=11)
        self.assertIn("retired on DSP input 24", self.lease.counts().marker())
        self.exchange(insert.LOAD, 11, code=3 << 16)
        self.exchange(insert.ACTIVATE, 11, code=3 << 16)
        before = self.lease.counts()
        self.exchange(insert.LOAD, 12, code=11, status=1)
        self.assertEqual(self.lease.counts(), before)
        self.assertEqual(self.lease.active_key(), "1176")
        self.assertEqual(len(self.hosts), 2)
        self.assertEqual(self.owner.live_title.call_count, 2)
        self.assertEqual(self.stage.call_count, 2)
        self.exchange(insert.RELEASE, 11, code=3 << 16)
        counts = self.lease.counts()
        for events in (((4, True), (11, True), (4, False), (11, False)),
                       ((11, True), (4, True), (4, False), (11, False))):
            with self.assertRaisesRegex(RuntimeError, "isolated insert"):
                counts._replace(events=events).lane_events()

    def test_pair_and_two_monos_refresh_peer_occupancy_in_both_release_orders(self):
        self.paired()
        reverb = 2 << 16 | 57
        gray = 1 << 16 | 2
        for seq, first, last in ((1, reverb, gray), (4, gray, reverb)):
            self.exchange(insert.LOAD, seq, code=0)
            self.exchange(insert.ACTIVATE, seq, code=0)
            port = self.start_pair(2, seq + 1, "realverbst")
            port.send(b"Q")
            self.lease.wet_reply([self.lease.slots[2].control])
            self.assertEqual(self.peer.recv(13), insert.FRAME.pack(insert.ACTIVATE | insert.REPLY, seq + 1, 0))
            mono = self.hosts[-2]
            self.assertEqual(mono.peers(), (1, 2))
            self.exchange(insert.LOAD, seq + 2, code=gray)
            self.exchange(insert.ACTIVATE, seq + 2, code=gray)
            self.assertEqual([h.peers() for h in self.hosts[-3:]], [(2, 3), (2, 2), (2, 3)])
            ids = {reverb: seq + 1, gray: seq + 2}
            self.exchange(insert.RELEASE, ids[first], code=first)
            self.assertEqual(mono.peers(), (1, 2 if last == reverb else 1))
            self.exchange(insert.RELEASE, ids[last], code=last)
            self.assertEqual(mono.peers(), (0, 0))
            self.exchange(insert.RELEASE, seq, code=0)

    def test_pair_declined_on_dual_profile(self):
        self.paired(2)
        self.exchange(insert.LOAD, 1, code=11, status=1)
        self.exchange(insert.LOAD, 2, code=12, status=1)
        self.owner.live_title.assert_not_called()

    def test_pool_exhaustion_in_any_arrival_order_never_reaches_device(self):
        from itertools import permutations
        self.paired()
        for optical in (2, 3, 4):
            for fet in (6, 7):
                for a, b, last in permutations(((0, 11), (2, optical), (3, fet))):
                    active = []
                    for i, code in (a, b):
                        slot = self.lease.slots[i]
                        slot.host = Mock(code=code, bound=True)
                        active.append(slot)
                    self.exchange(insert.LOAD, self.lease.sequence + 1,
                                  code=last[0] << 16 | last[1], status=1)
                    for slot in active:
                        slot.host = None
        self.owner.live_title.assert_not_called()
        self.stage.assert_not_called()
        self.assertFalse(self.hosts)

    def test_held_spring_stays_exclusive_until_stopped_retirement(self):
        self.paired()
        port = self.start_pair(0, 1)
        port.send(b"T")
        self.lease.wet_reply([self.lease.slots[0].control])
        self.assertEqual(self.peer.recv(13), insert.FRAME.pack(insert.ACTIVATE | insert.REPLY, 1, 3))
        self.assertIsNone(self.lease.slots[0].control)
        self.exchange(insert.LOAD, 2, code=2 << 16 | 12, status=1)
        self.assertEqual(self.owner.live_title.call_count, 1)
        self.assertEqual(self.stage.call_count, 1)
        self.hosts[0].destroy.assert_not_called()
        self.lease.quiesce()
        self.lease.retire(started=True)
        self.hosts[0].destroy.assert_called_once_with(transported=True)

    def test_isolated_spring_cancellation_is_fully_accounted(self):
        self.paired()
        spring = self.profiles["bx20st"]
        spring.canceled = True
        spring.modules = dict.fromkeys("ab")
        self.exchange(insert.LOAD, 1, code=11, status=1)
        self.hosts[0].invalidate.assert_called_once()
        self.hosts[0].destroy.assert_not_called()
        self.assertIsNone(self.lease.slots[0].host)
        counts = self.lease.counts()
        item, = counts.previous
        self.assertTrue(item.canceled)
        self.assertEqual((item.shared_uploads, item.shared_releases), (0, 0))
        self.assertEqual(counts.lane_events(), [
            "plug-in host: plug-in 0x885 instance 1 placed on DSP 1 (not routed)",
            validation.release_receipt(2), "plug-in host: instance 1 retired on DSP input 24"])
        for changes in (dict(shared_uploads=1, shared_releases=1), dict(lane=2),
                        dict(shared_uploads=-1, shared_releases=-1), dict(bound=True), dict(edits=1)):
            with self.assertRaises(RuntimeError):
                counts._replace(previous=(item._replace(**changes),)).lane_events()
        with self.assertRaisesRegex(RuntimeError, "delayed"):
            counts._replace(events=((1, True),)).lane_events()

    def test_clean_allocation_refusal_then_reload_preserves_peer(self):
        self.paired()
        self.delay_pair("realverbst")
        self.exchange(insert.LOAD, 1)
        self.exchange(insert.ACTIVATE, 1)
        before = self.lease.counts()
        self.profiles["realverbst"].quota = True
        self.exchange(insert.LOAD, 2, code=2 << 16 | 57, status=1)
        self.hosts[1].invalidate.assert_called_once()
        self.hosts[1].destroy.assert_not_called()
        after = self.lease.counts()
        self.assertEqual(after.lane_events(), before.lane_events())
        self.assertEqual(after.sent(1, True, False), before.sent(1, True, False))
        self.assertEqual(after.sent(0, True, False), (4, 0, 0, 0, 0, 0, 0))
        self.assertEqual(self.lease.history, [validation.Insert(queries=2, key="realverbst",
                                                              lane=2, sequence=2, quota=True)])
        self.assertEqual(self.lease.active_key(), "gray")
        self.profiles["realverbst"].quota = False
        port = self.start_pair(2, 3, "realverbst")
        port.send(b"Q")
        self.lease.wet_reply([self.lease.slots[2].control])
        self.assertEqual(self.peer.recv(13), insert.FRAME.pack(insert.ACTIVATE | insert.REPLY, 3, 0))
        self.exchange(insert.RELEASE, 3, code=2 << 16 | 57)
        self.assertEqual(self.lease.active_key(), "gray")
        self.exchange(insert.RELEASE, 1)
        self.assertEqual(self.lease.events, [(1, True), (3, True), (3, False), (1, False)])
        self.assertEqual(self.lease.counts().sent(0, True, False)[0], 6)
        self.assertEqual(self.lease.counts().marker(), "plug-in host: instance 1 retired on DSP input 24")

    def test_overlap_before_activation_preserves_both_reservations(self):
        self.paired()
        code = 11
        self.exchange(insert.LOAD, 1, code=code)
        for seq, lane in enumerate((2, 3), 2):
            self.exchange(insert.LOAD, seq, code=lane << 16, status=1)
        self.assertEqual(self.owner.live_title.call_count, 1)
        self.exchange(insert.RELEASE, 1, code=code)
        self.exchange(insert.LOAD, 4, code=3 << 16)

    def settling_with_peer(self, key="realverbst"):
        self.paired()
        compressor = self.exchange(insert.LOAD, 1)
        self.exchange(insert.ACTIVATE, 1)
        port = self.start_pair(2, 2, key)
        edit = self.lease.slots[0].control
        self.hosts[0].service.side_effect = lambda: edit.recv(1)
        return compressor, port, edit, self.lease.slots[2].control

    def test_realverb_pair_before_activation_allows_unrelated_replacement(self):
        self.check_held_pair("realverbst")

    def test_cs1_pair_before_activation_allows_unrelated_replacement(self):
        self.check_held_pair("cs1st")

    def check_held_pair(self, key):
        self.paired()
        self.exchange(insert.LOAD, 1)
        self.exchange(insert.ACTIVATE, 1)
        code = self.delay_pair(key)
        port = self.exchange(insert.LOAD, 2, code=2 << 16 | code)
        pair = self.lease.slots[2]
        self.assertTrue(pair.pending())
        port.close()
        self.exchange(insert.LOAD, 3, code=1 << 16)
        self.exchange(insert.ACTIVATE, 3, code=1 << 16)
        self.assertIsNone(pair.control)
        self.assertFalse(pair.host.bound)
        self.assertEqual(self.lease.active_key(), "gray,1176")
        self.exchange(insert.LOAD, 4, code=3 << 16, status=1)
        self.exchange(insert.RELEASE, 3, code=1 << 16)
        self.exchange(insert.RELEASE, 1)
        self.hosts[1].destroy.assert_not_called()
        self.lease.quiesce()
        self.lease.retire(started=True)
        self.hosts[1].destroy.assert_called_once_with(transported=True)

    def test_cancel_after_wet_request_completes_quiet_then_releases_only_pair(self):
        compressor, port, edit, wet = self.settling_with_peer()
        client = object()
        for _ in range(3):
            compressor.send(b"a")
        port.send(b"Q")
        with patch.object(insert.select, "select", side_effect=[
                ([edit], [], []), ([], [], []), ([edit], [], []), ([], [], []),
                ([edit, wet], [], []), ([client], [], [])]):
            self.lease.wait(client)
        self.assertEqual(self.hosts[0].service.call_count, 2)
        self.assertEqual(self.peer.recv(13), insert.FRAME.pack(insert.ACTIVATE | insert.REPLY, 2, 0))
        self.exchange(insert.RELEASE, 2, code=2 << 16 | 57)
        self.assertEqual(self.lease.active_key(), "gray")
        self.hosts[0].destroy.assert_not_called()
        self.assertEqual(edit.recv(1), b"a")

    def test_persistent_reverb_signal_keeps_both_channels_until_stopped_retirement(self):
        compressor, port, edit, wet = self.settling_with_peer()
        port.send(b"T")
        self.lease.wet_reply([wet])
        self.assertEqual(self.peer.recv(13), insert.FRAME.pack(insert.ACTIVATE | insert.REPLY, 2, 3))
        pair = self.lease.slots[2]
        self.assertIsNone(pair.control)
        self.assertEqual(self.lease.active_key(), "gray")
        with self.assertRaisesRegex(RuntimeError, "held until stop"):
            self.lease.transition(pair, insert.RELEASE, 2, 57)
        self.exchange(insert.LOAD, 3, code=3 << 16, status=1)
        compressor.send(b"e")
        client = object()
        with patch.object(insert.select, "select", side_effect=[([edit], [], []), ([], [], []), ([client], [], [])]):
            self.lease.wait(client)
        self.hosts[0].service.assert_called_once()
        self.exchange(insert.RELEASE, 1)
        self.hosts[1].destroy.assert_not_called()
        self.lease.quiesce()
        self.lease.retire(started=True)
        self.hosts[1].destroy.assert_called_once_with(transported=True)

    def assert_wet_failure(self, *, unread_lifecycle=False):
        try:
            self.assertEqual(self.peer.recv(13), insert.FRAME.pack(insert.ACTIVATE | insert.REPLY, 2, 2))
        except ConnectionResetError:
            # Closing a seqpacket socket with an unread illegal request
            # can reset the peer before it receives the failure reply.
            self.assertTrue(unread_lifecycle)
        self.assertTrue(self.lease.inactive())
        self.assertIsNone(self.lease.wet_slot)
        for slot in self.lease.slots:
            self.assertIsNone(slot.control)
        for host in self.hosts:
            host.destroy.assert_not_called()
        self.lease.retire(started=True)
        for host in self.hosts:
            host.destroy.assert_called_once_with(transported=True)

    def test_peer_automation_does_not_defer_wet_timeout(self):
        started = 100.0
        with patch.object(insert.time, "monotonic", return_value=started) as clock:
            compressor, _, edit, _ = self.settling_with_peer()
            self.assertEqual(self.lease.wet_deadline, started + 15)
            compressor.send(b"a")
            compressor.send(b"b")

            def service():
                edit.recv(1)
                clock.return_value = started + 15

            self.hosts[0].service.side_effect = service
            with patch.object(insert.select, "select", side_effect=[
                    ([edit], [], []), ([], [], []), ([edit], [], [])]):
                self.lease.wait(object())
        self.assertEqual(self.hosts[0].service.call_count, 1)
        self.assert_wet_failure()

    def test_realverb_late_receipt_cannot_override_timeout(self):
        _, port, _, wet = self.settling_with_peer("realverbst")
        port.send(b"Q")
        with patch.object(insert.time, "monotonic", return_value=self.lease.wet_deadline):
            self.lease.wet_reply([wet])
        self.assert_wet_failure()

    def test_delay_pair_disappears_during_wet(self):
        _, port, _, wet = self.settling_with_peer("cs1st")
        port.close()
        self.lease.wet_reply([wet])
        self.assert_wet_failure()

    def test_worker_closes_pair_socket_during_wet(self):
        _, port, _, wet = self.settling_with_peer()
        port.close()
        with patch.object(insert.select, "select", return_value=([wet], [], [])):
            self.lease.wait(object())
        self.assert_wet_failure()

    def test_premature_edit_during_wet(self):
        _, port, _, wet = self.settling_with_peer()
        port.send(b"early edit")
        with patch.object(insert.select, "select", return_value=([wet], [], [])):
            self.lease.wait(object())
        self.assert_wet_failure()

    def test_lifecycle_during_wet_is_protocol_error(self):
        self.settling_with_peer()
        self.peer.send(insert.FRAME.pack(insert.RELEASE, 2, 2 << 16 | 57))
        with patch.object(insert.select, "select", return_value=([self.lease.port], [], [])):
            self.lease.wait(object())
        self.assert_wet_failure(unread_lifecycle=True)

    def test_peer_edits_continue_during_pair_settle_and_quiesce_wins(self):
        self.paired()
        compressor = self.exchange(insert.LOAD, 1)
        self.exchange(insert.ACTIVATE, 1)
        port = self.start_pair(2, 2, "realverbst")
        self.assertEqual(self.lease.active_key(), "gray")
        client = object()
        edit = self.lease.slots[0].control
        wet = self.lease.slots[2].control
        self.hosts[0].service.side_effect = lambda: edit.recv(1)
        for _ in range(3):
            compressor.send(b"a")
        port.send(b"Q")
        with patch.object(insert.select, "select", side_effect=[
                ([edit], [], []), ([], [], []), ([edit], [], []), ([], [], []),
                ([client, edit, wet], [], [])]):
            self.lease.wait(client)
        self.assertEqual(self.hosts[0].service.call_count, 2)
        self.assertTrue(self.lease.listening)
        self.assertIsNotNone(self.lease.wet_deadline)
        self.lease.quiesce()
        self.assertIsNone(self.lease.wet_slot)
        self.assertTrue(self.lease.inactive())
        for host in self.hosts:
            host.destroy.assert_not_called()

    def spring(self):
        self.lease.load_bundle.return_value = self.profiles["bx20"]
        port = self.exchange(insert.LOAD, 1, code=9)
        self.peer.send(insert.FRAME.pack(insert.ACTIVATE, 1, 9))
        self.lease.packet()
        self.assertEqual(port.recv(2), b"W")
        self.assertIsNone(self.lease.active_key())
        return port

    def test_shutdown_interrupts_spring_wait_without_hardware_retry(self):
        port = self.spring()
        stream = Stream(b"ping\nquiesce\ndetach\n")
        self.owner.detach = self.owner.revoke = Mock()
        with patch.object(insert.select, "select", return_value=([stream], [], [])):
            self.owner.serve(stream)
        self.assertEqual(stream.replies, [profile.GREETING, b"ok ping\n", b"ok quiesce\n", b"ok detach\n"])
        self.assertEqual(port.recv(2), b"")
        self.assertFalse(self.lease.failed)
        self.hosts[-1].destroy.assert_not_called()

    def test_spring_reply_only_after_quiet(self):
        port = self.spring()
        port.send(b"Q")
        self.lease.wet_reply([self.lease.slots[0].control])
        self.assertEqual(self.peer.recv(13), insert.FRAME.pack(insert.ACTIVATE | insert.REPLY, 1, 0))
        self.assertEqual(self.lease.active_key(), "bx20")

    def test_spring_timeout_disables_only_the_insert(self):
        self.spring()
        with patch.object(insert.select, "select", return_value=([], [], [])):
            self.lease.wait(object())
        self.assertEqual(self.peer.recv(13), insert.FRAME.pack(insert.ACTIVATE | insert.REPLY, 1, 2))
        self.assertTrue(self.lease.inactive())
        self.assertFalse(self.lease.failed)
        self.assertIsNone(self.lease.wet_deadline)
        self.assertTrue(self.lease.slots[0].host.bound)
        self.hosts[-1].destroy.assert_not_called()

    def test_quiesce_retains_host_until_final_stopped_release(self):
        raw = self.base / "raw"
        raw.touch()
        self.lease.fd = os.open(raw, os.O_RDONLY)
        self.exchange(insert.LOAD, 1)
        self.exchange(insert.ACTIVATE, 1)
        self.owner.request("quiesce")
        self.hosts[-1].destroy.assert_not_called()
        self.owner.proc = self.base
        for name in ("period_irq", "mixer_state", "clock", "dsp_state"):
            (self.base / name).touch()
        with patch.multiple(self.owner, bound=Mock(), private=Mock(), idle=Mock(), journal=Mock()), \
                patch.multiple(validation, idle_periods=Mock(return_value=True), control_count=Mock(),
                               idle_panel=Mock(), healthy_transport=Mock()):
            self.owner.retire_insert()
        self.hosts[-1].destroy.assert_called_once_with(transported=True)
        self.hosts[-1].invalidate.assert_called_once()
        self.assertIsNone(self.lease.fd)
        self.assertEqual(self.lease.counts().inserts, 1)

    def test_clean_local_refusals_preserve_exact_query_count(self):
        self.lease.load_bundle.side_effect = ValueError("wrong digest")
        self.exchange(insert.LOAD, 1, status=1)
        self.assertFalse(self.hosts)
        self.lease.load_bundle.side_effect = None
        self.stage.side_effect = insert.StageUnavailable("unavailable")
        self.exchange(insert.LOAD, 2, status=1)
        self.hosts[-1].start.assert_not_called()
        self.assertIsNone(self.lease.slots[0].host)
        self.stage.side_effect = None
        self.exchange(insert.LOAD, 3)
        self.exchange(insert.RELEASE, 3)
        self.assertEqual(self.lease.counts().sent(0, True, False)[0], 3)

    def test_cleanup_error_after_create_remains_terminal(self):
        self.stage.return_value.__exit__.side_effect = OSError("cleanup")
        self.peer.send(insert.FRAME.pack(insert.LOAD, 1, 2))
        supervisor, remote = socket.socketpair()
        with supervisor, remote:
            self.lease.wait(supervisor)
        self.assertTrue(self.lease.failed)
        self.hosts[-1].start.assert_called_once()
        self.hosts[-1].destroy.assert_not_called()

    def test_only_legacy_installed(self):
        self.profiles.clear()
        self.lease.load_bundle.return_value = SimpleNamespace(code=0, key="1176", modules={}, allowed=True)
        for seq in (1, 2):
            self.exchange(insert.LOAD, seq, code=0)
            self.exchange(insert.ACTIVATE, seq, code=0)
            self.assertEqual(self.lease.active_key(), "1176")
            self.exchange(insert.RELEASE, seq, code=0)
        self.assertEqual(self.lease.counts().sent(1, False, True), (221, 11, 50, 5, 162, 3, 11))

    def lost_reply(self, op):
        self.peer.send(insert.FRAME.pack(op, 1, 2))
        self.peer.close()
        self.lease.packet()
        self.assertTrue(self.lease.inactive())
        self.assertFalse(self.lease.failed)
        self.owner.request("quiesce")

    def test_lost_load_reply_preserves_stopped_retirement(self):
        self.lost_reply(insert.LOAD)
        self.assertIs(self.lease.slots[0].host, self.hosts[-1])
        self.lease.slots[0].host.destroy.assert_not_called()

    def test_lost_activate_reply_preserves_stopped_retirement(self):
        self.exchange(insert.LOAD, 1)
        self.lost_reply(insert.ACTIVATE)
        self.assertTrue(self.lease.slots[0].host.bound)
        self.lease.slots[0].host.destroy.assert_not_called()

    def test_lost_release_reply_preserves_confirmed_retirement(self):
        self.exchange(insert.LOAD, 1)
        self.lost_reply(insert.RELEASE)
        self.assertIsNone(self.lease.slots[0].host)
        self.hosts[-1].destroy.assert_called_once_with(running=True)
        self.assertEqual(self.lease.counts().releases(), 10)

    def test_spring_lost_control_peer_after_wet_restore(self):
        port = self.spring()
        port.close()
        self.lease.wet_reply([self.lease.slots[0].control])
        self.assertTrue(self.lease.inactive())
        self.assertFalse(self.lease.failed)
        self.assertTrue(self.lease.slots[0].host.bound)


def test_spring_layout_and_lane_policy():
    for lanes in (1, 2, 4):
        lease = insert.LiveInsertLease(lanes)
        for slot in lease.owners:
            assert lease.fits(slot, 11) == (lanes == 4 and slot is lease.slots[0])
            assert lease.fits(slot, 9) == (lanes == 1 and slot is lease.slots[0])
            assert not lease.fits(slot, 11, (13,))
            assert not lease.fits(slot, 13, (11,))


def test_reve_diagnostic_isolation():
    for lanes in (1, 2, 4):
        lease = insert.LiveInsertLease(lanes)
        for slot in lease.owners:
            assert lease.fits(slot, 8) == (lanes == 4 and slot is lease.slots[0])
            for code in (103, 104):
                assert lease.fits(slot, code) == (lanes == 4 and slot.physical)
                assert not lease.fits(slot, code, (code - 24,))
                assert not lease.fits(slot, code - 24, (code,))
        for code in (103, 104):
            lease.inputs[0].host = Mock(code=code)
            assert not lease.fits(lease.inputs[1], 13)
            assert not lease.fits(lease.slots[0], 6)
            lease.inputs[0].host = None
            lease.slots[0].host = Mock(code=6)
            assert not lease.fits(lease.inputs[0], code)
            lease.slots[0].host = None
        if lanes == 4:
            lease.slots[1].host = Mock(code=6)
            assert not lease.fits(lease.slots[0], 8)
            lease.slots[1].host = None
            lease.slots[0].host = Mock(code=8)
            assert not lease.fits(lease.slots[2], 6)
            assert not lease.fits(lease.inputs[0], 13)


def test_precision_diagnostic_isolation():
    assert profile.PRECISION_DAW == frozenset(range(129, 137))
    assert profile.PRECISION_INPUT == frozenset(range(105, 113))
    assert insert.HOLD_TAIL & profile.PRECISION_DAW == {130, 131, 132, 134, 135, 136}
    for lanes in (1, 2, 4):
        lease = insert.LiveInsertLease(lanes)
        for slot in lease.owners:
            for code in profile.PRECISION_DAW:
                assert lease.fits(slot, code) == (lanes == 4 and slot is lease.slots[0])
            for code in profile.PRECISION_INPUT:
                assert lease.fits(slot, code) == (lanes == 4 and slot.physical)
                assert not lease.fits(slot, code, (13,))
        if lanes == 4:
            lease.slots[1].host = Mock(code=6)
            assert not lease.fits(lease.slots[0], 129)
            assert not lease.fits(lease.inputs[0], 105)
            lease.slots[1].host = None
            lease.inputs[0].host = Mock(code=111)
            assert not lease.fits(lease.slots[0], 0)
            assert not lease.fits(lease.inputs[1], 13)
