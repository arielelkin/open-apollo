# SPDX-License-Identifier: GPL-2.0-only
"""Console and Virtual inserts on the same simulated service owner."""

import socket
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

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
        self.owner.title_authorized = self.owner.live_title
        self.owner.proc = self.base
        self.panel = self.base / "mixer_state"
        self.panel.write_text(PANEL)
        for key, code in (("1176-rec", REC), ("1176-mon", MON)):
            self.profiles[key] = SimpleNamespace(key=key, code=code, render_id=2054, allowed=True,
                                                 modules=self.profiles["1176"].modules)
        self.profiles["eqpst"] = SimpleNamespace(key="eqpst", code=12, render_id=2067, allowed=True,
                                                modules={"eq": None})
        self.lease.load_bundle.side_effect = lambda key, **kwargs: self.profiles[key]

    def test_physical_classic_needs_explicit_grant_and_matching_virtual_bank(self):
        from twin_service import worker

        self.owner.active_seat = Mock()
        self.owner.relay_module_digest = "module"
        self.owner.params["mkii_live_direct"] = "Y"
        self.lease.input_chains = self.lease.input_controls = True

        def permitted(key):
            return worker.Device.title_authorized(self.owner, key)

        grants = {"desktop-live-inputs", "desktop-live-controls", "desktop-live-chains", "desktop-gray"}
        with patch.object(worker, "authorized", side_effect=lambda path, *_: path.name in grants) as auth:
            self.assertTrue(permitted("gray"))
            self.assertFalse(permitted("gray-rec"))
            grants.add("desktop-input-gray")
            self.assertTrue(permitted("gray-mon"))
            self.assertIn(call(worker.ROOT / "desktop-input-gray", "physical insert", "module"),
                          auth.call_args_list)
            for name in sorted(grants):
                grants.remove(name)
                self.assertFalse(permitted("gray-mon"))
                grants.add(name)

    def test_paired_spring_rejects_physical_peers_before_authorization(self):
        slot = self.lease.inputs[0]
        self.lease.slots[0].host = SimpleNamespace(code=11)
        self.assertFalse(self.lease.fits(slot, 65, (69,)))
        self.assertFalse(self.lease.fits(slot, 65, (79,)))
        self.assertFalse(self.lease.fits(slot, 81, (71,)))
        self.exchange(4, 1, code=REC, status=1)
        self.lease.slots[0].host = None
        slot.host = SimpleNamespace(code=73)
        self.exchange(1, 2, code=11, status=1)
        slot.additional = (79,)
        self.assertFalse(self.lease.fits(self.lease.slots[0], 11))
        slot.host = None
        slot.additional = ()
        self.owner.live_title.assert_not_called()
        self.lease.load_bundle.assert_not_called()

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

    def test_memory_preflight_preserves_current_chain_and_ignores_only_its_cost(self):
        from twin_service.profile import pack_input

        self.lease.input_chains = self.lease.input_controls = True
        self.exchange(1, 1, code=0)
        self.exchange(2, 1, code=0)
        self.exchange(4, 2, code=MON)
        daw, active = self.hosts
        # A proposed chain can replace a full bank even when old+new do
        # not fit together. An unrelated DAW insert must still count.
        slot = self.lease.inputs[0]
        slot.pool_request = ({}, [(2, 5000, 0, 0)], [0, 0, 0])
        self.lease.slots[0].pool_request = ({}, [(2, 2000, 0, 0)], [0, 0, 0])
        current = self.lease.counts()
        events = self.lease.events.copy()
        self.owner.live_title = Mock(side_effect=AssertionError("device access during check"))
        self.owner.title_authorized = Mock(return_value=True)
        value = pack_input(0, (MON, MON, MON))
        self.exchange(8, 1, code=value, status=1)  # old generation
        self.exchange(8, 2, code=SECOND | MON, status=1)  # wrong strip
        self.assertEqual(len(self.hosts), 2)
        self.profiles["1176-mon"].request = ({}, [(2, 3000, 0, 0)], [0, 0, 0])
        self.exchange(8, 2, code=value)
        self.profiles["1176-mon"].request = ({}, [(2, 7000, 0, 0)], [0, 0, 0])
        self.exchange(8, 2, code=value, status=3)
        self.assertIs(slot.host, active)
        self.assertEqual(self.lease.sequence, 2)
        self.assertEqual(self.lease.counts(), current)
        self.assertEqual(self.lease.events, events)
        self.assertEqual(self.stage.call_count, 2)
        self.assertEqual(len(self.hosts), 4)
        for probe in self.hosts[2:]:
            probe.invalidate.assert_called_once_with()
            probe.authorize.assert_not_called()
            probe.start.assert_not_called()
        for host in (daw, active):
            host.invalidate.assert_not_called()
            host.destroy.assert_not_called()
        self.exchange(5, 2, code=MON)
        self.exchange(3, 1, code=0)

    def test_three_effect_chain_uses_one_handle_and_tracks_repeated_positions(self):
        from twin_service.profile import pack_input, pack_control

        self.lease.input_controls = True
        value = pack_input(1, (MON, MON, MON))
        self.exchange(4, 1, code=value, status=1)  # No chain grant.
        self.lease.input_chains = True
        self.exchange(4, 2, code=value)
        mic = self.hosts[0]
        self.assertEqual(len(mic.additional), 2)
        track = self.exchange(1, 3, code=0)
        self.exchange(2, 3, code=0)
        self.assertEqual(self.hosts[-1].peers(), (1, 3))
        self.exchange(4, 4, code=MON, status=1)
        self.exchange(1, 5, code=1 << 16, status=1)
        self.exchange(6, 2, code=pack_control(1, MON, 3, 0, 0), status=1)
        self.exchange(6, 2, code=pack_control(1, MON, 1, 8, 0), status=1)
        self.exchange(6, 2, code=pack_control(1, REC, 2, 0, 0), status=1)
        mic.input_set.assert_not_called()

        def edit(knob, value, *, effect):
            self.assertEqual((effect, knob), (2, 1))
            mic.edits += 1
            mic.writes += 32
            mic.tx += 35
            return value

        mic.input_set.side_effect = edit
        self.exchange(6, 2, code=pack_control(1, MON, 2, 1, 512), status=insert.CONFIRMED | 512)
        self.exchange(5, 2, code=SECOND | MON, status=2)
        mic.destroy.assert_not_called()
        self.exchange(5, 2, code=value)
        receipt = self.lease.history[-1]
        self.assertEqual(receipt.input_edits[11], 1)
        self.assertEqual(receipt.usage(), validation.Charge(2054, 3, 28, 153, 73))
        self.assertTrue(self.lease.counts().marker().endswith("retired on DSP input 1"))
        self.exchange(3, 3, code=0)
        self.assertEqual(self.lease.counts().releases(), 3)
        track.close()

    def test_input_set_follows_only_a_verified_relay_on_the_existing_chain(self):
        from twin_service.profile import pack_input, pack_control

        self.lease.input_chains = self.lease.input_controls = True
        value = pack_input(1, (MON, MON, MON))
        self.exchange(4, 1, code=value)
        slot = self.lease.inputs[1]
        host = slot.host
        updated = PANEL.replace("2 line 0", "2 line 1") + (
            "controls attempted 1 published 1 verified 1 busy 0 invalid 0\n"
            "relay_mode parked_pair\ninput_fx_live_edit 1\n"
            "input_fx 1 none\ninput_fx 2 mon\ninput_fx_source 1 none\ninput_fx_source 2 line\n")
        command = pack_control(1, MON, 1, 1, 512)
        for bad in (updated.replace("2 line\n", "2 mic\n"), updated.replace("2 line\n", "2 unknown\n"),
                    updated + "input_fx_source 2 line\n", updated.replace("2 mon", "2 rec"),
                    updated.replace("busy 0", "busy 1"), updated.replace("invalid 0", "invalid 1"),
                    updated.replace("verified 1", "verified 0"), updated.replace("link 0", "link 1"),
                    updated.replace("relay_mode parked_pair\n", ""), updated.replace("input_fx_live_edit 1\n", "")):
            self.panel.write_text(bad)
            self.exchange(6, 1, code=command, status=1)
            self.assertEqual(slot.source, "0")
        host.input_set.assert_not_called()
        # The next explicit edit may arrive after the send is enabled.
        self.panel.write_text(updated.replace("monitor off", "monitor input2"))
        host.input_set.return_value = 512
        self.exchange(6, 1, code=command, status=insert.CONFIRMED | 512)
        self.assertEqual(slot.source, "1")
        self.assertIs(slot.host, host)
        host.input_set.assert_called_once_with(1, 512, effect=1)
        self.panel.write_text(updated)
        self.exchange(5, 1, code=value)

    def test_input_adjustments_share_the_owner_with_a_running_track(self):
        self.lease.input_controls = True
        port = self.exchange(1, 1, code=0)
        self.exchange(2, 1, code=0)
        self.exchange(4, 2, code=SECOND | MON)
        mic = self.hosts[1]
        self.assertIs(mic.input_bank, self.profiles["1176"])
        target = MON << 20 | 1 << 19
        for seq, bad in ((1, target), (2, REC << 20 | 1 << 19), (2, target | 5 << 16),
                         (2, target | 4 << 16 | 5), (2, target | 32769), (2, MON << 20)):
            self.exchange(6, seq, code=bad, status=1)
        self.exchange(7, 2, code=target | 1, status=1)
        mic.input_meter.assert_not_called()
        live = PANEL.replace("monitor off", "monitor on") + "input_fx_live_edit 1\n"
        for changed in (PANEL.replace("monitor off", "monitor input2"), PANEL.replace("2 line 0", "2 line 1"),
                        live + "input_fx_live_edit 1\n", live.replace("2 line 0", "2 line 1"),
                        live.replace("link 0", "link 1"), live.replace("phantom 0", "phantom 2"),
                        live.replace("monitor on", "monitor changing")):
            self.panel.write_text(changed)
            self.exchange(6, 2, code=target | 512, status=1)
        mic.input_set.assert_not_called()
        self.panel.write_text(PANEL)
        self.owner.title_authorized.return_value = False
        self.exchange(6, 2, code=target | 512, status=1)
        self.exchange(7, 2, code=target, status=1)
        self.owner.title_authorized.return_value = True
        mic.input_meter.assert_not_called()
        mic.input_set.assert_not_called()

        def edit(knob, value):
            mic.edits += 1
            mic.writes += 32
            mic.tx += 31
            return value

        def sample():
            mic.tx += 1
            mic.polls += 1
            return 65536

        mic.input_set.side_effect = edit
        mic.input_meter.side_effect = sample
        self.panel.write_text(live)
        self.exchange(6, 2, code=target | 512, status=insert.CONFIRMED | 512)
        self.exchange(7, 2, code=target, status=insert.CONFIRMED | 65536)
        self.assertEqual(self.lease.sequence, 2)
        self.exchange(5, 2, code=SECOND | MON, status=1)
        self.assertFalse(validation.input_ready(live, 1, loading=True))
        self.panel.write_text(PANEL)
        self.exchange(5, 2, code=SECOND | MON)
        item = self.lease.history[-1]
        self.assertEqual(item.usage(), validation.Charge(2054, 3, 16, 84, 51))
        with self.assertRaises(RuntimeError):
            item._replace(polls=0).check_input(4)
        self.exchange(4, 3, code=SECOND | MON)
        self.exchange(6, 2, code=target | 512, status=1)
        self.hosts[-1].input_set.assert_not_called()
        self.exchange(5, 3, code=SECOND | MON)
        port.send(b"Q")
        self.assertEqual(self.lease.slots[0].control.recv(1), b"Q")
        self.exchange(3, 1, code=0)

    def test_neve_change_counts_and_no_misrouted_gr_read(self):
        self.lease.input_controls = True
        for seq, (code, key, family, modules, position, cost, blocks) in enumerate((
                (17, "neve88legacy-rec", 2080, 8, 4, 23, 41),
                (18, "neve88legacy-mon", 2080, 8, 3, 18, 4),
                (19, "neve88-rec", 2190, 14, 0, 54, 16),
                (20, "neve88-mon", 2190, 14, 4, 37, 7)), start=1):
            base = key.split("-")[0]
            self.profiles[base] = SimpleNamespace(key=base)
            self.profiles[key] = SimpleNamespace(code=code, key=key, modules=dict.fromkeys(range(modules)),
                                                 allowed=True, render_id=family)
            self.exchange(4, seq, code=code)
            host = self.hosts[-1]
            self.assertIs(host.input_bank, self.profiles[base])
            self.exchange(7, seq, code=code << 20, status=1)
            self.exchange(6, seq, code=code << 20 | 4 << 16 | 2, status=1)
            host.input_meter.assert_not_called()
            host.input_set.assert_not_called()

            def sample():
                host.tx += 1
                host.polls += 1
                return 28

            host.input_meter.side_effect = sample
            with patch.dict(self.lease.neve_meters, {family: {}}):
                self.exchange(7, seq, code=code << 20 | 1, status=1)
                self.exchange(7, seq, code=code << 20, status=insert.CONFIRMED | 28)
                host.input_meter.assert_called_once_with()

            def decline(knob, value):
                host.tx += 10 if family == 2080 else 29
                return None

            host.input_set.side_effect = decline
            self.exchange(6, seq, code=code << 20 | position << 16 | 1, status=1)

            def edit(knob, value):
                host.edits += 1
                host.tx += cost
                host.writes += blocks
                return value

            host.input_set.side_effect = edit
            raw = 1 if position == 4 else 16384
            self.exchange(6, seq, code=code << 20 | position << 16 | raw, status=insert.CONFIRMED | raw)
            self.exchange(5, seq, code=code)
            item = self.lease.history[-1]
            self.assertEqual(item.input_edits[position], 1)
            self.assertEqual(item.input_refusals, 1)
            with self.assertRaises(RuntimeError):
                item._replace(input_refusals=0).check_input(4)
            with self.assertRaises(RuntimeError):
                item._replace(charge=item.charge._replace(writes=host.writes - 1)).check_input(4)

    def test_prepublication_conflict_and_missing_needle_keep_the_input_live(self):
        self.lease.input_controls = True
        self.exchange(4, 1, code=REC)
        host = self.hosts[0]

        def decline(knob, value):
            host.tx += 13
            return None

        def sample():
            host.tx += 1
            host.polls += 1
            return None if host.polls == 1 else 512

        host.input_set.side_effect = decline
        host.input_meter.side_effect = sample
        target = REC << 20
        self.exchange(6, 1, code=target | 64, status=1)
        host.input_set.assert_called_once_with(0, 64)
        self.exchange(7, 1, code=target, status=1)
        self.exchange(7, 1, code=target, status=insert.CONFIRMED | 512)
        self.exchange(5, 1, code=REC)
        item = self.lease.history[-1]
        self.assertEqual((item.edits, item.input_refusals, item.polls), (0, 1, 2))
        self.assertEqual(item.usage(), validation.Charge(2054, 3, 16, 67, 18))
        self.assertEqual(self.lease.inputs[0].input_refusals, 0)

    def test_failed_edit_preserves_ownership_without_retry(self):
        self.lease.input_controls = True
        self.exchange(4, 1, code=REC)
        host = self.hosts[0]
        host.input_set.side_effect = RuntimeError("unconfirmed coefficients")
        self.peer.send(insert.FRAME.pack(6, 1, REC << 20 | 64))
        client, remote = socket.socketpair()
        with client, remote:
            self.lease.wait(client)
        self.assertEqual(self.peer.recv(13), insert.FRAME.pack(6 | insert.REPLY, 1, 2))
        self.assertTrue(self.lease.failed)
        self.assertIs(self.lease.inputs[0].host, host)
        host.input_set.assert_called_once_with(0, 64)
        host.destroy.assert_not_called()

    def test_physical_load_reports_capacity_only_for_proven_memory_refusal(self):
        rec = self.profiles["1176-rec"]
        rec.request = ({}, [(0, 16382, 0, 0)], [0, 0, 0])
        self.exchange(4, 1, code=REC, status=1)
        self.exchange(4, 2, code=REC | insert.LOAD_STATUS, status=3)
        for host in self.hosts:
            host.authorize.assert_not_called()
        self.assertFalse(self.lease.history)

        # EDQUOT can also mean the input source changed after admission.
        rec.request = ({}, [], [0, 0, 0])
        rec.quota = True
        self.exchange(4, 3, code=REC | insert.LOAD_STATUS, status=1)
        denial, = self.lease.history
        self.assertEqual((denial.queries, denial.handle, denial.quota), (2, None, True))
        self.assertIsNone(self.lease.inputs[0].host)
        rec.quota = False
        self.exchange(4, 4, code=REC | insert.LOAD_STATUS)
        self.exchange(5, 4, code=REC)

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
