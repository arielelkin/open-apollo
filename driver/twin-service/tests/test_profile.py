# SPDX-License-Identifier: GPL-2.0-only
import json
import re

from twin_fakes import HERE, Offline, config, dsp_snapshot, endpoint, profile, slot, validation, worker


class Profile(Offline):
    def test_exactly_one_supported_device(self):
        endpoint(self.pci / slot(8), "ABCD:1234")
        with self.assertRaises(RuntimeError):
            profile.discover()
        dev = endpoint(self.pci / slot(23))
        self.assertEqual(profile.discover(), dev)
        other = endpoint(self.pci / slot(31))
        for model in ("1A00:0002", "1A00:0001", "1A00:FFFF"):
            (other / "uevent").write_text(f"PCI_ID={model}\n")
            with self.assertRaises(RuntimeError):
                profile.discover()

    def test_wrong_device_or_slot_and_duplicate_keys(self):
        dev = endpoint(self.pci / slot(42))
        event = dev / "uevent"
        good = event.read_text()
        for bad in (
            good.replace(slot(42), slot(44)),
            good.replace("000D", "000C"),
            good.replace("0002", "0001"),
            good + "PCI_ID=1A00:0002\n",
            good + "PCI_SLOT_NAME=../path\n",
            good + "PCI_SUBSYS_ID=1A00:000D\n",
            "",
        ):
            event.write_text(bad)
            with self.assertRaises(RuntimeError):
                profile.discover()

    def test_slot_restriction_and_static_desktop_settings(self):
        a, b = slot(22), slot(88)
        params = profile.parameters(a)
        self.assertEqual(len(params), 39)
        self.assertEqual(params["mkii_test_bdf"], a)
        self.assertEqual(dict(params, mkii_test_bdf=b), profile.parameters(b))
        self.assertEqual(params["mkii_controls"], 3)
        for key in ("mkii_panel_test", "mkii_monitor_test", "mkii_mic_controls",
                    "mkii_source_switch", "input_strips_phantom", "plugin_host", "capture_slot_trace"):
            self.assertEqual(params[key], "N")
        with self.assertRaises(TypeError):
            params["mkii_controls"] = 2
        driver = "\n".join(p.read_text() for p in HERE.parent.glob("*.c"))
        self.assertLessEqual(params.keys(), set(re.findall(r"MODULE_PARM_DESC\((\w+),", driver)))
        rules = profile.isolation_rules(a)
        self.assertEqual(rules.count(f'KERNELS=="{a}"'.encode()), 2)
        self.assertEqual(rules.count(b'MODE:="0600"'), 2)
        for bad in ("", "any", a + "\n", a + '"', a[:-1] + "8", a + " mkii_controls=2"):
            with self.assertRaises(RuntimeError):
                profile.parameters(bad)
            with self.assertRaises(RuntimeError):
                profile.isolation_rules(bad)

    def test_recipe_pins_match_public_asset_catalog(self):
        path = HERE.parents[1] / "console-rs/crates/oa-assets/data/firmware-pins.json"
        modules = json.loads(path.read_text())["dsp_modules"]
        self.assertEqual(tuple(profile.PINS), ("0eb", "0da", "0a5", "0c2", "12b"))
        for key, pin in profile.PINS.items():
            item, = (m for m in modules if m["id"] == key and m["required"])
            self.assertIn(pin, [v["sha256"] for v in item["known"]])

    def test_pci_command_and_binding(self):
        dev = endpoint(self.pci / slot(32))
        (dev / "enable").write_text("0")
        for cmd in (0, 2):
            (dev / "config").write_bytes(config(cmd))
            worker.unbound(dev)
            with self.assertRaises(RuntimeError):
                validation.verify_config(config(cmd))
        validation.verify_config(config(6))
        for bad in (config(6), config(2, 0x100), b""):
            (dev / "config").write_bytes(bad)
            with self.assertRaises(RuntimeError):
                worker.unbound(dev)
        (dev / "config").write_bytes(config(0))
        (dev / "driver").symlink_to(self.base / "missing")
        with self.assertRaises(RuntimeError):
            worker.unbound(dev)


class Checks(Offline):
    def test_journal_filters_faults_by_pci_route(self):
        bdf, port, other = slot(25), slot(24), slot(37)
        probe = f"ua_apollo {bdf}: Apollo Twin MkII: FPGA rev 0x9c0c852b\n"
        unrelated = [
            "eno1: NIC Link is Down", "thunderbolt device disconnected",
            f"pcieport {other}: AER: error", f"DMAR: [DMA Read] Request device [{other[5:]}] fault",
            f"IOMMU {other}: fault", f"DMAR: fault on {bdf.replace('abcd', 'dcba')}",
            f"AMD-Vi: Event logged [IO_PAGE_FAULT device={other}]",
            f"pci {port}: AMD-Vi: Event logged [IO_PAGE_FAULT]",
        ]
        validation.verify_log(probe + "\n".join(unrelated), bdf, (port,))
        for error in (
            f"pcieport {port}: AER: error", f"pcieport {port}: DPC: fatal",
            f"pci {bdf}: link down", f"DMAR: [DMA Read] Request device [{bdf[5:]}] fault",
            f"IOMMU {bdf}: fault", "ua_apollo: ring full",
            f"pci {bdf}: AMD-Vi: Event logged [IO_PAGE_FAULT domain=0x0001]",
            f"AMD-Vi: Event logged [IO_PAGE_FAULT device={bdf[5:]} domain=0x0001]",
        ):
            with self.assertRaisesRegex(RuntimeError, "Kernel health"):
                validation.verify_log(probe + error, bdf, (port,))

    def test_normal_teardown_requires_ordered_receipts_from_same_slot(self):
        bdf = slot(25)
        prefix = f"ua_apollo {bdf}: "
        messages = [
            "Apollo Twin MkII: FPGA rev 0x9c0c852b", validation.BOOT,
            "2 DSP(s) polled, 0 not ready", "all 2 DSPs connected",
            "mixer firmware stage skipped", "cold start, DSPs this driver may use: 0x3",
            "rate ack 48000 Hz to the DSPs (connect)", "registered as /dev/ua_apollo7",
            "queued 2 stops and 5 releases (manual stop)", validation.RECEIPT,
            "ua_remove: surprise=0",
        ]

        def log(entries):
            return "\n".join(prefix + item for item in entries)

        validation.log_check(log(messages[:-3]), bdf)
        validation.log_check(log(messages[:-1]), bdf, True)
        validation.log_check(log(messages), bdf, True, True)
        for bad in (
            log(messages[:-1]), log(messages[:-2] + messages[-1:]),
            log(messages).replace(prefix + validation.RECEIPT, "other: " + validation.RECEIPT),
            log(messages).replace("surprise=0", "surprise=1"),
            log(messages[::-1]), log(messages + ["PCIe error detected"]),
        ):
            with self.assertRaises(RuntimeError):
                validation.log_check(bad, bdf, True, True)

    def test_idle_endpoints_accept_physical_controls_but_require_inactive_sends(self):
        mixer = """readback generation 1
headphone_focus unset
selected_input 0
altmon_select 0
direct monitor off
monitor raw 0 mute 1 dim 0 mono 0
headphone raw 0 talk 0
meter words 00000000 00000000
switches 1 pad 0 lowcut 0 phase 0 link 0
input 1 line 1 phantom 0 gain 20 hiz1 0
switches 2 pad 0 lowcut 0 phase 0 link 0
input 2 line 1 phantom 0 gain 20 hiz1 0
"""
        validation.idle_panel(mixer, True)
        playing = (mixer.replace("monitor raw 0 mute 1 dim 0 mono 0", "monitor raw 192 mute 0 dim 1 mono 1")
                   .replace("headphone raw 0 talk 0", "headphone raw 192 talk 1")
                   .replace("line 1 phantom 0 gain 20 hiz1 0", "line 0 phantom 1 gain 65 hiz1 1")
                   .replace("link 0", "link 1").replace("altmon_select 0", "altmon_select 1"))
        validation.idle_panel(playing, True)
        validation.idle_panel(playing.replace("monitor off", "monitor unknown"), False)
        for bad in (
            playing.replace("mute 0", "mute 2"), playing.replace("talk 1", "talk 2"),
            playing.replace("monitor raw 192", "monitor raw 193"),
            playing.replace("headphone raw 192", "headphone raw 193"),
            playing.replace("off", "input1"), playing + "selected_input 1\n",
            playing.replace("generation 1", "generation 0"),
            playing.replace("phantom 1", "phantom 2"), playing.replace("gain 65", "gain 66"),
        ):
            with self.assertRaises(RuntimeError):
                validation.idle_panel(bad, True)

    def test_controls_and_duplex_periods_must_be_confirmed(self):
        ack = "controls attempted 3 published 3 verified 3 busy 0 invalid 0"
        self.assertEqual(validation.control_count(ack), 3)
        with self.assertRaises(RuntimeError):
            validation.control_count(ack.replace("verified 3", "verified 2"))
        counters = """transport 0
transport_gen 1
period_irq 0
rate 48000
buffer_frames 8192
fallbacks 0
irq_dead 0
stops 0
owner_rec idle
owner_play idle
elapsed_hrtimer_rec 2
elapsed_hrtimer_play 3
"""
        self.assertTrue(validation.idle_periods(counters))
        self.assertFalse(validation.idle_periods(counters.replace("transport_gen 1", "transport_gen 0")))
        for bad in (counters + "stops 1\n", counters.replace("rate 48000", "rate 44100"),
                    counters.replace("rec 2", "rec 0"), counters.replace("gen 1", "gen 2"),
                    counters.replace("idle", "hrtimer"), counters.replace("transport 0", "transport 1")):
            with self.assertRaises(RuntimeError):
                validation.idle_periods(bad)

    def test_desktop_layout_checks_real_slot_references_and_stride(self):
        def layout(playback_stride=46):
            text = [
                "io_map 1 (descriptor layout)", "model Apollo Twin MkII (device type 0x92)",
                "public_type 0x12", "rate 48000 Hz",
            ]
            for name, count, stride, ids in (
                ("record", 16, 34, [1, 2, 0x901, 0x902]),
                ("playback", 10, playback_stride, [0x901, 0x902]),
            ):
                ids.extend([0] * (stride - len(ids)))
                text += ["", f"{name}: {count} ALSA channels, DMA frame {stride} slots, S/PDIF mode"]
                text.extend(f"  ch {i} slot {i} 0x{ids[i]:04x}" for i in range(count))
                text.append(f"{name} descriptor: {stride} slots, word5 0x0")
                text.extend(f"  slot {i} 0x{value:04x}" for i, value in enumerate(ids))
            return "\n".join(text)

        validation.desktop_layout(layout())
        for bad in (layout(45), layout().replace("slot 1 0x0002", "slot 1 0x0001"),
                    layout().replace("ch 1 slot 1", "ch 1 slot 2"), layout() + "\nstale"):
            with self.assertRaises((ValueError, RuntimeError)):
                validation.desktop_layout(bad)

    def test_dsp_rings_must_be_live_and_consumed(self):
        clock, dsp, _ = dsp_snapshot("live")
        validation.healthy_transport(clock, dsp)
        for bad in (dsp.replace("DOORBELL 1", "DOORBELL 2", 1), dsp + "not live",
                    dsp.replace("AX faults 0", "AX faults 1"), dsp + "0xffffffff"):
            with self.assertRaises(RuntimeError):
                validation.healthy_transport(clock, bad)

    def test_strip_lifecycle_requires_the_matching_dsp_and_host_state(self):
        for phase in ("idle", "live", "stopped"):
            clock, dsp, host = dsp_snapshot(phase)
            for expected in ("idle", "live", "stopped"):
                with self.subTest(phase=phase, expected=expected):
                    if phase == expected:
                        validation.state(clock, dsp, host, phase == "live", phase == "stopped")
                    else:
                        with self.assertRaises(RuntimeError):
                            validation.state(clock, dsp, host, expected == "live", expected == "stopped")

    def test_bad_geometry_upload_or_teardown_blocks_the_gate(self):
        for phase, field, before, after in (
            ("idle", 1, "pool 0x00004000", "pool 0x00000000"),
            ("idle", 2, "allocations 0", "allocations 1"),
            ("live", 2, "replies ok 5, bad 0", "replies ok 4, bad 1"),
            ("live", 1, "resident at 0xe006c", "resident at 0xe006d"),
            ("stopped", 2, "stops 2, releases 5", "stops 2, releases 4"),
            ("stopped", 2, "0 awaiting replies", "1 awaiting replies"),
        ):
            with self.subTest(phase=phase, field=before):
                snapshot = list(dsp_snapshot(phase))
                self.assertIn(before, snapshot[field])
                snapshot[field] = snapshot[field].replace(before, after, 1)
                with self.assertRaises(RuntimeError):
                    validation.state(*snapshot, live=phase == "live", stopped=phase == "stopped")
