# SPDX-License-Identifier: GPL-2.0-only
"""Cold clock gate using synthetic proc files, journal messages and sysfs writes."""

import re
from unittest.mock import Mock, call, patch

from twin_fakes import Offline, dsp_snapshot, endpoint, profile, slot, validation, worker
from twin_service.insert import InsertLease, LiveInsertLease


PANEL = """readback generation 12
headphone_focus monitor
selected_input 0
altmon_select 0
direct monitor unknown
monitor raw 0 mute 1 dim 0 mono 0
headphone raw 0 talk 0
meter words 00000000 00000000
switches 1 pad 0 lowcut 0 phase 0 link 0
input 1 line 1 phantom 0 gain 20 hiz1 0
switches 2 pad 0 lowcut 0 phase 0 link 0
input 2 line 1 phantom 0 gain 20 hiz1 0
"""
PERIODS = """transport 0
transport_gen 0
period_irq 0
rate 48000
buffer_frames 8192
fallbacks 0
irq_dead 0
stops 0
owner_rec idle
owner_play idle
elapsed_hrtimer_rec 0
elapsed_hrtimer_play 0
elapsed_irq_rec 0
elapsed_irq_play 0
timer_irqs 0
eob_irqs 0
thread_runs 0
settles 0
"""
CONNECT = [
    "Apollo Twin MkII: FPGA rev 0x9c0c852b", validation.BOOT,
    "2 DSP(s) polled, 0 not ready", "all 2 DSPs connected",
    "mixer firmware stage skipped", "cold start, DSPs this driver may use: 0x3",
    "rate ack 44100 Hz to the DSPs (connect)", "registered as /dev/ua_apollo0",
]
CHANGE = [
    "  clock ack: notif_status=0x00400020 (bit5=1 bit22=1 bit4=0) after 10 ms",
    "clock lost lock (rate info 0x00000100)", "clock locked (rate info 0x00000201)",
    "rate ack 48000 Hz to the DSPs (MkII idle clock)",
    "MkII idle clock verified at 48000 Hz (2 changes)",
]
NO_UNLOCK = [CHANGE[0], CHANGE[3], CHANGE[4].replace("2 changes", "0 changes")]


def snapshot(phase="idle", changes=None, *, lanes=0):
    clock, dsp, host = dsp_snapshot(phase, mixed_sent=(0,) * 7 if lanes else None)
    if changes is None:
        if lanes:
            dsp = dsp.replace("virtual 0x1", f"virtual {(1 << lanes) - 1:#x}")
        else:
            clock = clock.replace("201 (rate index 2)", "101 (rate index 1)").replace(
                "last 48000", "last 44100")
        acks = "bit5 0  bit22 0  bit4 0  last status 0x00000000"
        positions = [3, 0, 2, 0]
    else:
        clock = clock.replace("0 changes", f"{changes} changes").replace("1, last", "2, last")
        acks = "bit5 1  bit22 1  bit4 0  last status 0x00400020"
        positions = [4, 0, 3, 0]
    clock += f"""
rate mask 0xC08C[7:0] 0x7e
source mask 0xC08C 0x1421
clock acks (clock_ack_bit5=0): {acks}
adopt_fw_rate=0
AX_CONTROL fault flags: bit 7 seen 0 times, bit 8 seen 0 times (latched now: 0x0)
"""
    dsp = re.sub(r"ring: .*", lambda m: m[0].replace("1", str(positions.pop(0))), dsp)
    dsp += "\nbus_enable mask 0x7f enabled, known 0x00"
    if not lanes:
        dsp += "\nbus_coef_cache 0 of 448 cells, 0 replay(s)"
    return clock, dsp, host


class ClockStart(Offline):
    def setUp(self):
        super().setUp()
        d = self.device = worker.Device(42)
        d.dev = endpoint(self.pci / slot(42))
        d.params = profile.parameters(d.dev.name)
        d.phase = "isolate"
        d.upstream = ()
        d.proc = self.base / "proc"
        d.proc.mkdir()
        (d.proc / "io_map").touch()
        self.use(patch.object(validation, "desktop_layout"))
        for name in ("bound", "idle", "private", "active_seat", "lease", "endpoint", "profile"):
            setattr(d, name, Mock())
        self.run = self.use(patch.object(worker, "run"))
        self.use(patch.object(worker, "unbound"))
        self.use(patch.object(worker, "trusted"))
        worker.ROOT.mkdir()
        worker.MODULE.write_bytes(b"synthetic module")
        worker.HOLD.touch()
        d.hold_id = worker.identity(worker.HOLD)
        self.marker = worker.ROOT / "idle-clock"
        self.marker.write_text(worker.digest(worker.MODULE))
        self.marker.chmod(0o600)
        self.prime = d.dev / "mkii_clock_48k"
        self.prime.touch()
        self.strips = d.dev / "mkii_strips_start"
        (d.proc / "mixer_state").write_text(PANEL)
        (d.proc / "period_irq").write_text(PERIODS)
        self.install_snapshot(snapshot())
        self.events = CONNECT.copy()
        d.messages = Mock(side_effect=self.journal)

    def install_snapshot(self, parts):
        for name, data in zip(("clock", "dsp_state", "plugin_host"), parts):
            (self.device.proc / name).write_text(data)

    def journal(self, marker, deadline):
        if marker == validation.VERIFIED:
            self.assertEqual(self.prime.read_bytes(), b"48000")
            self.assertFalse(self.strips.exists())
            self.install_snapshot(snapshot(changes=2))
            self.events.extend(CHANGE)
        if marker == "ua_remove:":
            self.events.append("ua_remove: surprise=0")
        if marker == validation.REMOVED:
            self.events.extend(["ua_remove: surprise=0", "left unit group 0 (was master)",
                                "quiescing device (full_shutdown=0)", "Twin MkII removal complete"])
        return "\n".join(f"ua_apollo {self.device.dev.name}: {item}" for item in self.events)

    def native_insert(self, lanes=4, panel=PANEL.replace("raw 0 mute 1", "raw 94 mute 0")):
        d = self.device
        d.phase = "isolate"
        d.params = dict(profile.parameters(d.dev.name, preamp_relays=True, insert=True))
        if lanes is None:
            with patch.object(InsertLease, "load_bundle"):
                d.insert = InsertLease("1176")
        else:
            d.insert = LiveInsertLease(lanes=lanes)
            d.params.update(input_strips_virtual=(1 << lanes) - 1, mkii_live_insert="Y", mkii_classic=0)
            if lanes == 4:
                d.params.update(mkii_live_lanes=4, mkii_live_direct="Y", mkii_live_inputs="Y")
                panel += "input_fx 1 none\ninput_fx 2 none\n"
        self.events = CONNECT.copy()
        self.events[-2] = self.events[-2].replace("44100", "48000")
        self.install_snapshot(snapshot(lanes=d.insert.lanes))
        self.panel = d.proc / "mixer_state"
        self.panel.write_text(panel)
        d.profile.side_effect = lambda: self.panel.write_text(panel.replace("generation 12", "generation 13"))
        worker.HOLD.touch()
        d.hold_id = worker.identity(worker.HOLD)
        worker.RULE.parent.mkdir(exist_ok=True)
        d.rules = profile.isolation_rules(d.dev.name)
        worker.RULE.write_bytes(d.rules)
        d.rule_id = worker.identity(worker.RULE)
        d.lease = worker.Device.lease.__get__(d)
        d.messages.reset_mock()
        self.run.reset_mock()

    def test_native_unparked_insert_retires_before_any_gate(self):
        self.native_insert()
        with self.assertRaisesRegex(RuntimeError, "insert start refused, idle driver removed"):
            self.device.request("start")
        self.assertEqual(self.device.messages.call_count, 3)
        self.assertEqual(self.run.call_args_list, [call("/usr/sbin/rmmod", "ua_apollo"),
                                                  call("/usr/bin/udevadm", "control", "--reload")])
        self.assertFalse(worker.RULE.exists())
        self.assertFalse(worker.HOLD.exists())
        self.assertFalse(self.strips.exists())
        self.assertFalse((self.device.dev / "mkii_strips_stop").exists())
        self.assertEqual(self.prime.read_bytes(), b"")
        with self.assertRaisesRegex(RuntimeError, "out-of-order"):
            self.device.request("start")

    def test_native_fixed_and_live_starts_and_refusals(self):
        for lanes in (None, 1, 2, 4):
            with self.subTest(lanes=lanes):
                self.native_insert(lanes, PANEL)
                self.device.request("start")
                self.assertEqual(self.strips.read_bytes(), "".join(profile.PINS.values()).encode())
                self.assertEqual(self.device.messages.call_count, 1)
                self.run.assert_not_called()
                self.strips.unlink()
                self.native_insert(lanes)
                with self.assertRaisesRegex(RuntimeError, "idle driver removed"):
                    self.device.request("start")
                self.assertFalse(worker.RULE.exists())
                self.assertFalse(worker.HOLD.exists())
                self.assertFalse(self.strips.exists())
                self.assertEqual(self.prime.read_bytes(), b"")

    def test_other_valid_unparked_settings_also_retire(self):
        for old, new in (("mute 1", "mute 0"), ("raw 0 talk", "raw 1 talk"),
                         ("altmon_select 0", "altmon_select 1"), ("altmon_select 0", "altmon_select 3"),
                         ("dim 0", "dim 1"), ("mono 0", "mono 1"), ("talk 0", "talk 1"),
                         ("1 line 1 phantom 0", "1 line 1 phantom 1"),
                         ("2 line 1 phantom 0", "2 line 1 phantom 1")):
            with self.subTest(field=old):
                self.native_insert(panel=PANEL.replace(old, new))
                with self.assertRaisesRegex(RuntimeError, "idle driver removed"):
                    self.device.request("start")
                self.assertFalse(worker.HOLD.exists())
                self.assertFalse(worker.RULE.exists())
                self.assertFalse(self.strips.exists())
                self.assertEqual(self.prime.read_bytes(), b"")

    def test_transport_during_panel_wait_blocks_unload(self):
        self.native_insert()
        d = self.device
        advance, d.profile.side_effect = d.profile.side_effect, None

        def start_transport(_):
            advance()
            (d.proc / "period_irq").write_text(PERIODS.replace("transport_gen 0", "transport_gen 1"))

        with patch.object(worker.time, "sleep", start_transport), self.assertRaisesRegex(
                RuntimeError, "earlier transport"):
            d.request("start")
        self.assertEqual(d.messages.call_count, 2)
        self.assertTrue(worker.RULE.exists())
        self.assertTrue(worker.HOLD.exists())
        self.run.assert_not_called()

    def test_late_generation_after_delayed_wakeup_stays_isolated(self):
        self.native_insert()
        d = self.device
        advance, d.profile.side_effect = d.profile.side_effect, None
        with patch.object(worker, "time") as clock:
            clock.monotonic.return_value = 0

            def late(_):
                advance()
                clock.monotonic.return_value = 0.201

            clock.sleep.side_effect = late
            with self.assertRaisesRegex(RuntimeError, "stale panel"):
                d.request("start")
        self.run.assert_not_called()
        self.assertTrue(worker.HOLD.exists())

    def test_refusal_needs_a_new_panel_sample(self):
        for generation in (11, 12):
            with self.subTest(generation=generation):
                self.native_insert()
                d = self.device
                d.profile.side_effect = lambda: self.panel.write_text(
                    self.panel.read_text().replace("generation 12", f"generation {generation}"))
                with self.assertRaisesRegex(RuntimeError, "stale panel"):
                    d.request("start")
                self.run.assert_not_called()
                self.assertTrue(worker.HOLD.exists())
                self.assertTrue(worker.RULE.exists())

    def test_termination_during_refusal_keeps_driver_isolated(self):
        self.native_insert()
        d = self.device

        def terminate():
            self.panel.write_text(self.panel.read_text().replace("generation 12", "generation 13"))
            if d.profile.call_count == 2:
                d.terminate(Mock())

        d.profile.side_effect = terminate
        with self.assertRaisesRegex(RuntimeError, "insert start interrupted"):
            d.request("start")
        self.assertTrue(worker.RULE.exists())
        self.assertTrue(worker.HOLD.exists())
        self.run.assert_not_called()

    def test_native_insert_still_requires_verified_removal(self):
        self.native_insert()
        def partial(marker, deadline):
            log = self.journal(marker, deadline)
            return log.rsplit("\n", 1)[0] if marker == validation.REMOVED else log

        self.device.messages.side_effect = partial
        with self.assertRaisesRegex(RuntimeError, "incomplete idle insert removal"):
            self.device.request("start")
        self.run.assert_called_once_with("/usr/sbin/rmmod", "ua_apollo")
        self.assertTrue(worker.RULE.exists())
        self.assertTrue(worker.HOLD.exists())

    def test_only_retirement_requires_default_insert_counts(self):
        self.native_insert()
        d = self.device
        log = self.journal("", None)
        tagged = d.insert.counts()._replace(key="live")
        self.assertEqual(validation.log_check(log, d.dev.name, preflight=True, insert=tagged),
                         validation.NATIVE)
        with self.assertRaisesRegex(RuntimeError, "earlier insert activity"):
            validation.log_check(log, d.dev.name, preflight=True, insert=tagged, retiring=True)

    def test_native_idle_removal_needs_retirement_and_no_late_activity(self):
        self.native_insert()
        d = self.device
        log = self.journal(validation.REMOVED, None)
        with self.assertRaisesRegex(RuntimeError, "unclean remove"):
            validation.log_check(log, d.dev.name, finished=True, preflight=True, insert=d.insert.counts())
        self.events.insert(-4, "MkII PCM prepared")
        with self.assertRaisesRegex(RuntimeError, "unexpected activity"):
            validation.log_check(self.journal("", None), d.dev.name, finished=True, preflight=True,
                                 insert=d.insert.counts(), retiring=True)

    def test_late_dsp_warning_prevents_clean_receipt(self):
        self.native_insert()
        d = self.device
        self.journal(validation.REMOVED, None)
        self.events.insert(-1, "test disconnect failed")
        with self.assertRaises(RuntimeError):
            validation.log_check(self.journal("", None), d.dev.name, finished=True, preflight=True,
                                 insert=d.insert.counts(), retiring=True)

    def test_native_unparked_insert_never_retires_uncertain_state(self):
        self.native_insert()
        d = self.device
        for name, old, new in (
            ("mixer_state", "raw 94", "raw 193"), ("mixer_state", "mute 0", "mute 2"),
            ("mixer_state", "input_fx 1 none", "input_fx 1 mon"),
            ("mixer_state", "direct monitor unknown", "direct monitor off"),
            ("mixer_state", "generation 12", "generation 12\ncontrols attempted 1"),
            ("period_irq", "gen 0", "gen 1"), ("period_irq", "settles 0", "settles 1"),
            ("clock", "bit22 0", "bit22 1"), ("clock", "bit 7 seen 0", "bit 7 seen 1"),
            ("dsp_state", "passes 0", "passes 1"), ("dsp_state", "known 0x00", "known 0x01"),
            ("dsp_state", "bus_coef_cache 0", "bus_coef_cache 1"),
            ("dsp_state", "write 3, last pos 3; hw WRITE_PTR 3 DOORBELL 3 POSITION 3",
             "write 4, last pos 4; hw WRITE_PTR 4 DOORBELL 4 POSITION 4"),
            ("plugin_host", "uploads 0", "uploads 1"), ("plugin_host", "0 board", "1 board"),
        ):
            path = d.proc / name
            original = path.read_text()
            self.assertIn(old, original)
            path.write_text(original.replace(old, new, 1))
            d.phase = "isolate"
            with self.subTest(field=old), self.assertRaises(RuntimeError):
                d.request("start")
            path.write_text(original)
        for event in ("input strips: started", "MkII PCM prepared", CHANGE[0], "PCIe error detected"):
            self.events.append(event)
            d.phase = "isolate"
            with self.subTest(event=event), self.assertRaises(RuntimeError):
                d.request("start")
            self.events.pop()
        self.run.assert_not_called()
        self.assertTrue(worker.HOLD.exists())
        self.assertTrue(worker.RULE.exists())
        self.assertFalse(self.strips.exists())
        self.assertEqual(self.prime.read_bytes(), b"")

    def test_parking_during_second_check_retires_without_retry(self):
        self.native_insert()
        d = self.device
        d.profile.side_effect = lambda: self.panel.write_text(
            PANEL.replace("generation 12", "generation 13") + "input_fx 1 none\ninput_fx 2 none\n")
        with self.assertRaisesRegex(RuntimeError, "idle driver removed"):
            d.request("start")
        self.assertFalse(worker.HOLD.exists())
        self.assertFalse(self.strips.exists())

    def test_native_clock_never_writes_or_requires_parked(self):
        self.events[-2] = self.events[-2].replace("44100", "48000")
        self.install_snapshot(dsp_snapshot("idle"))
        (self.device.proc / "mixer_state").write_text(PANEL.replace("mute 1", "mute 0"))
        self.device.request("start")
        self.assertEqual(self.prime.read_bytes(), b"")
        self.assertTrue(self.strips.exists())

    def test_disabled_change_retires_only_the_proven_never_started_driver(self):
        self.marker.unlink()
        with self.assertRaisesRegex(RuntimeError, "idle driver removed"):
            self.device.request("start")
        self.run.assert_called_once_with("/usr/sbin/rmmod", "ua_apollo")
        self.assertFalse(worker.HOLD.exists())
        self.assertFalse(self.strips.exists())
        self.assertEqual(self.prime.read_bytes(), b"")
        self.assertEqual(self.device.messages.call_count, 3)

    def test_unconfirmed_removal_keeps_lease(self):
        self.marker.unlink()
        self.device.messages.side_effect = lambda *args: self.journal("", None)
        with self.assertRaisesRegex(RuntimeError, "unexpected remove"):
            self.device.request("start")
        self.run.assert_called_once_with("/usr/sbin/rmmod", "ua_apollo")
        self.assertTrue(worker.HOLD.exists())

    def test_unqualified_or_busy_never_writes_or_removes(self):
        for name, old, new in (
            ("clock", "0x0c", "0x05"), ("clock", "0 changes", "2 changes"),
            ("clock", "last 44100", "last 48000"), ("clock", "1, last", "2, last"),
            ("clock", "0x00000101", "0x00000100"), ("clock", "bit22 0", "bit22 1"),
            ("clock", "0x7e", "0x02"), ("clock", "adopt_fw_rate=0", "adopt_fw_rate=1"),
            ("mixer_state", "mute 1", "mute 0"), ("mixer_state", "raw 0 mute", "raw 1 mute"),
            ("mixer_state", "raw 0 talk", "raw 1 talk"), ("mixer_state", "phantom 0", "phantom 1"),
            ("mixer_state", "monitor unknown", "monitor off"),
            ("period_irq", "gen 0", "gen 1"), ("period_irq", "elapsed_irq_play 0", "elapsed_irq_play 1"),
            ("dsp_state", "known 0x00", "known 0x01"), ("dsp_state", "passes 0", "passes 1"),
            ("dsp_state", "POSITION 3", "POSITION 2"), ("plugin_host", "uploads 0", "uploads 1"),
        ):
            path = self.device.proc / name
            original = path.read_text()
            self.assertIn(old, original)
            path.write_text(original.replace(old, new, 1))
            self.device.phase = "isolate"
            with self.subTest(field=old), self.assertRaises(RuntimeError):
                self.device.request("start")
            path.write_text(original)
        self.marker.write_text("unrelated")
        self.device.phase = "isolate"
        with self.assertRaisesRegex(RuntimeError, "invalid clock authorization"):
            self.device.request("start")
        self.assertTrue(worker.HOLD.exists())
        self.assertEqual(self.prime.read_bytes(), b"")
        self.assertFalse(self.strips.exists())
        self.run.assert_not_called()

    def test_exact_change_then_frozen_clock_through_shutdown(self):
        d = self.device
        d.request("start")
        self.assertEqual(self.strips.read_bytes(), "".join(profile.PINS.values()).encode())
        self.assertEqual(d.clock, validation.Clock(48000, 2, 0x400020))
        self.install_snapshot(snapshot("live", 2))
        (d.proc / "mixer_state").write_text(PANEL.replace("unknown", "off"))
        d.check(live=True)
        d.request("stop")
        self.events.extend(["input strips: queued 2 stops and 5 releases (manual stop)", validation.RECEIPT])
        self.install_snapshot(snapshot("stopped", 2))
        (d.proc / "mixer_state").write_text(PANEL)
        d.request("remove")
        self.assertFalse(worker.HOLD.exists())

    def test_changed_lock_history_blocks_grant_even_with_matching_proc(self):
        d = self.device
        d.request("start")
        self.events = CONNECT + NO_UNLOCK
        self.install_snapshot(snapshot("live", 0))
        (d.proc / "mixer_state").write_text(PANEL.replace("unknown", "off"))
        with self.assertRaisesRegex(RuntimeError, "clock history changed"):
            d.request("grant")
        self.run.assert_not_called()

    def test_preamp_relay_profile_can_use_authorized_cold_clock_change(self):
        d = self.device
        d.params = profile.parameters(d.dev.name, preamp_relays=True)
        d.request("start")
        self.assertEqual(self.prime.read_bytes(), b"48000")
        self.assertEqual(d.clock, validation.Clock(48000, 2, 0x400020))
        self.assertTrue(self.strips.is_file())

    def test_native_session_accepts_retained_mic_pad_at_start_and_shutdown(self):
        d = self.device
        d.params = profile.parameters(d.dev.name, preamp_relays=True)
        self.events[-2] = self.events[-2].replace("44100", "48000")
        self.install_snapshot(dsp_snapshot("idle"))
        mixer = d.proc / "mixer_state"
        retained = (PANEL.replace("input 1 line 1", "input 1 line 0")
                    .replace("switches 1 pad 0", "switches 1 pad 1")
                    .replace("gain 20", "gain 22"))
        mixer.write_text(retained)
        d.request("start")
        self.assertEqual(self.prime.read_bytes(), b"")
        self.assertTrue(self.strips.is_file())

        self.install_snapshot(dsp_snapshot("live"))
        (d.proc / "period_irq").write_text(
            PERIODS.replace("transport_gen 0", "transport_gen 1")
            .replace("elapsed_hrtimer_rec 0", "elapsed_hrtimer_rec 2")
            .replace("elapsed_hrtimer_play 0", "elapsed_hrtimer_play 3")
        )
        controls = "controls attempted 2 published 2 verified 2 busy 0 invalid 0\n"
        live = retained.replace("monitor unknown", "monitor off")
        mixer.write_text(live + controls.replace("verified 2", "verified 1"))
        with self.assertRaisesRegex(RuntimeError, "unconfirmed panel transaction"):
            d.check(live=True, shutdown=True)
        mixer.write_text(live + controls)
        d.request("stop")
        self.assertEqual((d.dev / "mkii_strips_stop").read_bytes(), b"stop")

        self.events.extend(["input strips: queued 2 stops and 5 releases (manual stop)", validation.RECEIPT])
        self.install_snapshot(dsp_snapshot("stopped"))
        mixer.write_text(retained + controls)
        d.request("remove")
        self.assertFalse(worker.HOLD.exists())

    def test_missing_receipt_after_write_never_retries_or_unloads(self):
        self.device.messages.side_effect = lambda *args: self.journal("", None)
        with self.assertRaisesRegex(RuntimeError, "missing or repeated clock event"):
            self.device.request("start")
        self.assertEqual(self.prime.read_bytes(), b"48000")
        with self.assertRaisesRegex(RuntimeError, "out-of-order"):
            self.device.request("start")
        self.assertTrue(worker.HOLD.exists())
        self.assertFalse(self.strips.exists())
        self.run.assert_not_called()

    def interrupt_start(self, marker):
        d = self.device

        def terminate_during_check(event, deadline):
            log = self.journal(event, deadline)
            if event == marker and d.messages.call_count >= 2:
                self.strips.touch()
                d.terminate(Mock())
            return log

        d.messages.side_effect = terminate_during_check
        with self.assertRaisesRegex(RuntimeError, "worker terminating"):
            d.request("start")
        with self.assertRaisesRegex(RuntimeError, "out-of-order"):
            d.request("start")
        self.assertEqual(self.strips.read_bytes(), b"")
        self.assertTrue(worker.HOLD.exists())
        self.run.assert_not_called()

    def test_termination_during_second_preflight_prevents_clock_write(self):
        self.interrupt_start("registered as ")
        self.assertEqual(self.prime.read_bytes(), b"")

    def test_termination_during_clock_verification_prevents_strip_upload(self):
        self.interrupt_start(validation.VERIFIED)
        self.assertEqual(self.prime.read_bytes(), b"48000")

    def test_missing_kernel_gate_and_failed_write_never_start_strips(self):
        self.prime.unlink()
        with self.assertRaises(FileNotFoundError):
            self.device.request("start")
        self.device.phase = "isolate"
        self.prime.touch()
        with patch.object(worker.os, "open", return_value=123), patch.object(worker.os, "fdopen") as fd:
            write = fd.return_value.__enter__.return_value.write
            write.return_value = 4
            with self.assertRaisesRegex(RuntimeError, "short clock write"):
                self.device.request("start")
            write.assert_called_once_with(b"48000")
        with self.assertRaisesRegex(RuntimeError, "out-of-order"):
            self.device.request("start")
        self.assertTrue(worker.HOLD.exists())
        self.assertFalse(self.strips.exists())
        self.run.assert_not_called()

    def test_cold_is_preflight_only_and_change_evidence_is_exact(self):
        d = self.device
        log = self.journal("", None)
        with self.assertRaises(RuntimeError):
            validation.log_check(log, d.dev.name)
        with self.assertRaises(RuntimeError):
            validation.state(*snapshot("live"), live=True, expected=validation.COLD)
        for events, changes in ((CHANGE, 2), (NO_UNLOCK, 0)):
            self.events = CONNECT + events
            clock = validation.log_check(self.journal("", None), d.dev.name, primed=True)
            validation.state(*snapshot(changes=changes), live=False, expected=clock)
            for incorrect in (None, 4):
                with self.assertRaises(RuntimeError):
                    validation.state(*snapshot(changes=incorrect), live=False, expected=clock)
        for invalid in (CHANGE[:-1], CHANGE + [CHANGE[-1]], CHANGE[::-1], CHANGE[1:],
                        [CHANGE[0].replace("bit22=1", "bit22=0"), *CHANGE[1:]],
                        [*CHANGE[:-1], NO_UNLOCK[-1]], [*CHANGE, CONNECT[-2]]):
            self.events = CONNECT + invalid
            with self.assertRaises(RuntimeError):
                validation.log_check(self.journal("", None), d.dev.name, primed=True)
