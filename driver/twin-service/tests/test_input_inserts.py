# SPDX-License-Identifier: GPL-2.0-only
"""Console and Virtual inserts on the same simulated service owner."""

import socket
from types import SimpleNamespace
from unittest.mock import call

from test_worker import LiveOwner
from twin_fakes import dsp_snapshot
from twin_service import insert, validation


PANEL = """readback generation 1
direct monitor off
switches 1 pad 0 lowcut 0 phase 0 link 0
input 1 line 1 phantom 0 gain 20 hiz1 0
switches 2 pad 0 lowcut 0 phase 0 link 0
input 2 line 0 phantom 0 gain 20 hiz1 0
"""
REC, MON = 13, 14
SECOND = 1 << 16


class PhysicalInserts(LiveOwner):
    def setUp(self):
        super().setUp()
        self.multi(4)
        self.owner.params = {"mkii_live_inputs": "Y"}
        self.owner.proc = self.base
        self.panel = self.base / "mixer_state"
        self.panel.write_text(PANEL)
        for key, code in (("1176-rec", REC), ("1176-mon", MON)):
            self.profiles[key] = SimpleNamespace(key=key, code=code, render_id=2054, allowed=True,
                                                 modules=self.profiles["1176"].modules)
        self.profiles["eqpst"] = SimpleNamespace(key="eqpst", code=12, render_id=2067, allowed=True,
                                                modules={"eq": None})
        self.lease.load_bundle.side_effect = lambda key, **kwargs: self.profiles[key]

    def test_virtual_and_analog_share_uploads_but_keep_their_own_routes(self):
        self.exchange(4, 1, code=REC)
        self.assertIsNone(self.lease.active_key())
        self.exchange(4, 2, code=SECOND | MON)
        self.assertEqual(self.owner.live_title.call_args_list, [call("1176-rec"), call("1176-mon")])
        self.assertEqual(self.lease.load_bundle.call_args_list, [call("1176-rec"), call("1176-mon")])
        self.assertTrue(all(slot.control is None for slot in self.lease.inputs))
        for host in self.hosts:
            host.live.assert_not_called()
            host.service.assert_not_called()
        control = self.exchange(1, 3, code=0)
        self.exchange(2, 3, code=0)
        self.assertEqual(self.lease.active_key(), "1176")
        self.assertEqual([h.peers() for h in self.hosts], [(2, 2)] * 3)
        self.exchange(5, 2, code=SECOND | MON)
        self.assertEqual(self.lease.counts().marker(), "plug-in host: instance 2 retired on DSP input 1")
        control.send(b"Q")
        self.assertEqual(self.lease.slots[0].control.recv(1), b"Q")
        self.exchange(3, 3, code=0)
        self.assertEqual(self.lease.counts().releases(), 0)
        self.assertEqual(self.hosts[0].peers(), (0, 0))
        self.exchange(5, 1, code=REC)
        self.hosts[0].destroy.assert_called_once_with(running=True)
        counts = self.lease.counts()
        self.assertEqual(counts.marker(), "plug-in host: instance 1 retired on DSP input 0")
        self.assertEqual(counts.sent(0, True, False), (6, 0, 0, 0, 0, 0, 0))
        self.assertEqual(counts.sent(1, True, False), (189, 8, 88, 9, 127, 0, 3))
        self.assertEqual(counts.sent(1, False, True), (190, 8, 88, 9, 127, 6, 8))
        clock, dsp, host = dsp_snapshot("stopped", mixed_sent=(190, 8, 88, 9, 127, 6, 8),
                                        queries=6, admitted=3)
        dsp = dsp.replace("virtual 0x1", "virtual 0xf").replace("6 of 448", "12 of 448")
        validation.state(clock, dsp, host, False, stopped=True, insert=counts)
        with self.assertRaisesRegex(RuntimeError, "transaction counts"):
            validation.state(clock, dsp, host.replace("writes 127", "writes 126"), False,
                             stopped=True, insert=counts)

    def test_pair_and_two_inputs_use_four_units_and_never_evict(self):
        self.exchange(1, 1, code=12)
        self.exchange(4, 2, code=REC, status=1)  # Pending activation.
        self.exchange(2, 1, code=12)
        self.exchange(4, 3, code=REC)
        self.exchange(4, 4, code=MON, status=1)  # Already occupied by REC.
        self.exchange(4, 5, code=SECOND | REC)
        self.exchange(1, 6, code=2 << 16, status=1)
        self.exchange(1, 7, code=2 << 16 | 12, status=1)
        self.assertEqual(self.owner.live_title.call_count, 3)
        self.assertEqual([h.peers() for h in self.hosts], [(2, 2), (2, 3), (2, 3)])
        for host in self.hosts:
            host.destroy.assert_not_called()
        self.exchange(5, 3, code=REC)
        self.exchange(1, 8, code=2 << 16)
        self.exchange(2, 8, code=2 << 16)
        self.exchange(4, 9, code=REC, status=1)
        self.assertEqual(self.owner.live_title.call_count, 4)
        self.lease.quiesce()
        self.assertTrue(self.lease.inactive())
        self.hosts[2].destroy.assert_not_called()
        self.lease.retire(True)
        self.hosts[2].destroy.assert_called_once_with(transported=True)
        counts = self.lease.counts()
        self.assertEqual(counts.marker(), "plug-in host: instance 1 retired on DSP input 24")
        # A forged timeline putting the replacement before the release
        # exceeds capacity despite distinct DSP inputs.
        with self.assertRaisesRegex(RuntimeError, "capacity"):
            counts._replace(events=(*counts.events[:3], (8, True), (3, False), *counts.events[5:])).lane_events()

    def test_guards_before_board_queries_and_target_only_release(self):
        self.owner.params.clear()
        self.exchange(4, 1, code=REC, status=1)
        self.owner.params["mkii_live_inputs"] = "Y"
        for seq, bad in enumerate(("input1", "on", "changing", "unknown", "off\ndirect monitor off"), 2):
            self.panel.write_text(PANEL.replace("off", bad))
            self.exchange(4, seq, code=REC, status=1)
        self.panel.write_text(PANEL.replace("link 0", "link 1"))
        self.exchange(4, 7, code=REC, status=1)
        self.panel.write_text(PANEL.replace("hiz1 0", "hiz1 1"))
        self.exchange(4, 8, code=REC, status=1)
        self.owner.live_title.assert_not_called()
        self.panel.write_text(PANEL.replace("hiz1 0", "hiz1 1").replace("off", "input1"))
        self.exchange(4, 9, code=SECOND | MON)
        self.panel.write_text(PANEL.replace("off", "input2"))
        self.exchange(5, 9, code=SECOND | MON, status=1)
        self.hosts[0].destroy.assert_not_called()
        self.assertFalse(self.lease.history)
        self.panel.write_text(PANEL.replace("off", "input1"))
        self.exchange(5, 9, code=SECOND | MON)

    def test_routing_conflicts_keep_peer_and_confirmed_input(self):
        control = self.exchange(1, 1, code=0)
        self.exchange(2, 1, code=0)

        def refuse_create():
            host = self.hosts[-1]
            host.conflict = True
            host.start.side_effect = lambda: False

        self.stage.return_value.__enter__.side_effect = refuse_create
        self.exchange(4, 2, code=REC, status=1)
        self.stage.return_value.__enter__.side_effect = None
        denial, = self.lease.history
        self.assertEqual((denial.queries, denial.handle, denial.quota), (1, None, False))
        self.assertIsNone(self.lease.inputs[0].host)
        self.exchange(4, 3, code=REC)
        host = self.hosts[-1]
        previous = self.lease.counts()
        retire = host.destroy.side_effect
        host.destroy.side_effect = lambda **kwargs: False
        self.exchange(5, 3, code=REC, status=1)
        self.assertEqual(self.lease.counts(), previous)
        self.assertIs(self.lease.inputs[0].host, host)
        host.invalidate.assert_not_called()
        self.assertFalse(self.lease.failed)
        control.send(b"Q")
        self.assertEqual(self.lease.slots[0].control.recv(1), b"Q")
        host.destroy.side_effect = retire
        self.exchange(5, 3, code=REC)
        self.exchange(3, 1, code=0)

    def test_exact_key_license_quota_and_staged_cancellation(self):
        self.owner.live_title.return_value = False
        self.exchange(4, 1, code=MON, status=1)
        self.owner.live_title.return_value = True
        rec = self.profiles["1176-rec"]
        rec.render_id = 2130
        self.exchange(4, 2, code=REC, status=1)
        self.hosts[-1].authorize.assert_not_called()
        rec.render_id, rec.allowed = 2054, False
        self.exchange(4, 3, code=REC, status=1)
        self.hosts[-1].start.assert_not_called()
        rec.allowed, rec.quota = True, True
        self.exchange(4, 4, code=REC, status=1)
        self.assertEqual(self.lease.counts().sent(0, True, False)[0], 3)
        rec.quota, rec.canceled = False, True
        self.exchange(4, 5, code=REC, status=1)
        self.assertEqual(self.lease.counts().sent(1, True, False), (42, 8, 60, 7, 30, 0, 3))
        self.exchange(4, 6, code=SECOND | MON)
        self.exchange(4, 7, code=REC, status=1)
        counts = self.lease.counts()
        canceled = self.lease.history[-1]
        self.assertEqual((canceled.shared_uploads, canceled.shared_releases), (3, 3))
        self.assertEqual(canceled.usage(), validation.Charge(2054, 3, 16, 30, 18))
        self.assertEqual(counts.sent(1, True, False), (69, 8, 76, 8, 48, 0, 3))
        self.assertEqual(counts.lane_events()[-2:], [
            "plug-in host: plug-in 0x806 instance 6 placed on DSP 1 (not routed)",
            "plug-in host: instance 6 retired on DSP input 0"])
        for changes in (dict(lane=2), dict(bound=True), dict(edits=1), dict(shared_releases=2),
                        dict(charge=canceled.charge._replace(writes=19))):
            with self.assertRaises(RuntimeError):
                canceled._replace(**changes).check_cancellation(4)
        self.exchange(5, 6, code=SECOND | MON)
        self.assertEqual(self.lease.counts().releases(), 6)

    def test_stale_and_cross_namespace_requests_cannot_retire_a_peer(self):
        self.exchange(4, 1, code=REC)
        for op, seq, code in ((4, 2, 2 << 16 | REC), (4, 2, 0), (1, 2, REC),
                              (3, 1, REC), (5, 2, REC), (5, 1, MON), (5, 1, SECOND | REC)):
            self.exchange(op, seq, code=code, status=2)
        self.hosts[0].destroy.assert_not_called()

    def test_only_four_lane_transport_can_authorize_an_input(self):
        self.multi(2)
        self.exchange(4, 1, code=MON, status=1)
        self.owner.live_title.assert_not_called()
        self.exchange(1, 2, code=0)

    def test_unconfirmed_start_never_publishes_or_retries(self):
        self.stage.return_value.__exit__.side_effect = lambda *_: setattr(self.hosts[-1], "bound", False)
        self.peer.send(insert.FRAME.pack(4, 1, REC))
        client, remote = socket.socketpair()
        with client, remote:
            self.lease.wait(client)
        self.assertEqual(self.peer.recv(13), insert.FRAME.pack(4 | insert.REPLY, 1, 2))
        self.assertTrue(self.lease.failed)
        self.assertIs(self.lease.inputs[0].host, self.hosts[0])
        self.hosts[0].start.assert_called_once()
        self.hosts[0].destroy.assert_not_called()
        self.assertFalse(self.lease.events)

    def test_failed_release_latches_and_withdraws_all_controls(self):
        control = self.exchange(1, 1, code=0)
        self.exchange(2, 1, code=0)
        self.exchange(4, 2, code=REC)
        self.hosts[1].destroy.side_effect = None  # No retirement confirmation.
        self.peer.send(insert.FRAME.pack(5, 2, REC))
        client, remote = socket.socketpair()
        with client, remote:
            self.lease.wait(client)
        self.assertEqual(self.peer.recv(13), insert.FRAME.pack(5 | insert.REPLY, 2, 2))
        self.assertTrue(self.lease.failed)
        self.assertIs(self.lease.inputs[0].host, self.hosts[1])
        self.assertEqual(control.recv(1), b"")
        self.hosts[0].destroy.assert_not_called()
        self.assertFalse(self.lease.history)

    def test_broker_loss_keeps_confirmed_overlay_for_stopped_retirement(self):
        self.peer.send(insert.FRAME.pack(4, 1, MON))
        self.peer.close()
        self.lease.packet()
        self.assertTrue(self.lease.inactive())
        self.assertFalse(self.lease.failed)
        self.hosts[0].destroy.assert_not_called()
        self.lease.retire(True)
        self.hosts[0].destroy.assert_called_once_with(transported=True)
        self.hosts[0].invalidate.assert_called_once()

    def test_lost_release_reply_never_retires_twice(self):
        self.exchange(4, 1, code=REC)
        self.peer.send(insert.FRAME.pack(5, 1, REC))
        self.peer.close()
        self.lease.packet()
        self.assertTrue(self.lease.inactive())
        self.lease.retire(True)
        self.hosts[0].destroy.assert_called_once_with(running=True)
        self.assertEqual(self.lease.counts().releases(), 3)
