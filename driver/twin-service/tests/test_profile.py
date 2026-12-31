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

    def test_paired_classes_match_stereo_processors_and_have_no_input_route(self):
        specs = json.loads((HERE.parents[1] / "vst3/classics.json").read_bytes())
        pairs = {key: spec for key, spec in specs.items() if spec.get("channels") == 2}
        self.assertEqual(profile.PAIRED.keys(), pairs.keys())
        self.assertEqual(profile.input_profiles(pairs), ())
        for key, spec in pairs.items():
            self.assertEqual(profile.PAIRED_CODES[spec["code"]], key)
            self.assertEqual(profile.PAIRED[key].render_id, spec["id"])
            self.assertFalse(profile.valid_chain((spec["code"],)))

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
        insert = validation.Insert(queries=2, inserts=1, bound=True)
        virtual = messages[:-3] + [
            "plug-in host: plug-in 0x806 instance 1 placed on DSP 1 (not routed)",
            "plug-in host: instance 1 started on its DSP input",
            "DSP 1 teardown consumed: 0 stops, 3 releases since probe",
            "input strips: queued 3 stops and 5 releases (manual stop)",
            "DSP 1 teardown consumed: 3 stops, 8 releases since probe",
            "ua_remove: surprise=0",
        ]
        validation.log_check(log(virtual[:-4]), bdf, insert=validation.Insert(queries=2))
        validation.log_check(log(virtual[:-3]), bdf, insert=insert)
        validation.log_check(log(virtual[:-1]), bdf, True, insert=insert)
        validation.log_check(log(virtual), bdf, True, True, insert=insert)
        gray = insert._replace(charge=validation.Charge(2130, 10, 14, 59, 28))
        placed = log(virtual).replace("0x806", "0x852")
        released = placed.replace("3 releases", "10 releases").replace("8 releases", "15 releases")
        validation.log_check(released, bdf, True, True, insert=gray)
        # A second successful effect follows a clean authorization denial.
        twice = gray._replace(handle=2, previous=(insert._replace(handle=1), validation.Insert(1)))
        recurring = log(virtual[:-3] + [
            "plug-in host: plug-in 0x852 instance 2 placed on DSP 1 (not routed)",
            "plug-in host: instance 2 started on its DSP input",
            "DSP 1 teardown consumed: 0 stops, 13 releases since probe",
            virtual[-3], virtual[-2].replace("8 releases", "18 releases"), virtual[-1],
        ])
        validation.log_check(recurring, bdf, True, True, insert=twice)
        self.assertEqual(twice.marker(), "DSP 1 teardown consumed: 0 stops, 13 releases since probe")
        for bad in (recurring.replace("instance 2", "instance 1"),
                    recurring.replace("13 releases", "10 releases"),
                    recurring.replace("18 releases", "15 releases")):
            with self.assertRaises(RuntimeError):
                validation.log_check(bad, bdf, True, True, insert=twice)
        fields = dsp_snapshot("stopped", mixed_sent=(174, 18, 52, 5, 112, 3, 18), queries=5, admitted=2)
        validation.state(*fields, live=False, stopped=True, insert=twice)
        with self.assertRaises(RuntimeError):
            validation.state(*fields, live=False, stopped=True, insert=gray)
        # Two identical 1176s upload the same three modules once. The first
        # retirement still has a fence even though it releases no modules.
        left = insert._replace(handle=1, sequence=1, shared_releases=3)
        right = insert._replace(handle=2, sequence=2, lane=1, shared_uploads=3)
        dual = validation.Insert(lanes=2, previous=(left, right),
                                 events=((1, True), (2, True), (1, False), (2, False)))
        duplicate = log(virtual[:-4] + [
            "plug-in host: plug-in 0x806 instance 2 placed on DSP 1 (not routed)",
            "plug-in host: instance 2 started on its DSP input",
            "DSP 1 teardown consumed: 0 stops, 0 releases since probe",
            "plug-in host: instance 1 retired on DSP input 24",
            "DSP 1 teardown consumed: 0 stops, 3 releases since probe",
            "plug-in host: instance 2 retired on DSP input 25",
            "input strips: queued 4 stops and 5 releases (manual stop)",
            "DSP 1 teardown consumed: 4 stops, 8 releases since probe",
            "ua_remove: surprise=0",
        ])
        validation.log_check(duplicate, bdf, True, True, insert=dual)
        # A rolled back allocation has no kernel placement or teardown entry.
        quota = validation.Insert(queries=2, quota=True, sequence=2, lane=2, key="realverbst")
        four = dual._replace(lanes=4, previous=(left, quota, right._replace(sequence=3)),
                             events=((1, True), (3, True), (1, False), (3, False)))
        after_quota = duplicate.replace("4 stops", "6 stops")
        validation.log_check(after_quota, bdf, True, True, insert=four)
        with self.assertRaises(RuntimeError):
            validation.log_check(after_quota + "\n" + prefix + "plug-in host: instance 3 retired on DSP input 26",
                                 bdf, True, True, insert=four)
        for bad in (duplicate.replace("input 25", "input 24"),
                    duplicate.replace("0 releases", "3 releases"),
                    duplicate.replace("instance 1 retired", "instance 2 retired"),
                    duplicate.replace("8 releases", "11 releases")):
            with self.assertRaises(RuntimeError):
                validation.log_check(bad, bdf, True, True, insert=dual)
        for mismatch in (placed, released.replace("0x852", "0x806"),
                         released.replace("15 releases", "8 releases")):
            with self.assertRaises(RuntimeError):
                validation.log_check(mismatch, bdf, True, True, insert=gray)
        self.assertEqual(gray.sent(1, True, False), (67, 15, 40, 4, 34, 0, 10))
        self.assertEqual(gray.sent(1, False, True), (68, 15, 40, 4, 34, 3, 15))
        for entries, counts in (
            (virtual[:-3], validation.Insert(queries=2)),  # premature destroy
            (virtual[:-4], insert),  # no destroy fence
            (virtual[:-3] + [virtual[-4]], insert),
            (virtual[:-5] + [virtual[-5].replace("instance 1", "instance 2")], validation.Insert(2)),
        ):
            with self.assertRaises(RuntimeError):
                validation.log_check(log(entries), bdf, insert=counts)
        for bad in (log(messages), log(virtual).replace("0x806", "0x807"),
                    log(virtual[:-4] + virtual[-3:]), log(virtual).replace("8 releases", "5 releases"),
                    log(virtual[:-4] + [virtual[-3], virtual[-4], *virtual[-2:]])):
            with self.assertRaises(RuntimeError):
                validation.log_check(bad, bdf, True, True, insert=insert)
        for bad in (
            log(messages[:-1]), log(messages[:-2] + messages[-1:]),
            log(messages).replace(prefix + validation.RECEIPT, "other: " + validation.RECEIPT),
            log(messages).replace("surprise=0", "surprise=1"),
            log(messages[::-1]), log(messages + ["PCIe error detected"]),
        ):
            with self.assertRaises(RuntimeError):
                validation.log_check(bad, bdf, True, True)

    def test_desktop_insert_counts_match_a_licensed_instance(self):
        insert = validation.Insert()
        self.assertEqual(insert.sent(1, True, False), (8, 5, 26, 3, 6, 0, 0))
        # Two edits, six meter reads, thirteen reads to bind. No insert
        # writes to the analog strips. DSP 0 only sees two board queries.
        completed = validation.Insert(2, 1, True, 2, 6)
        self.assertEqual(completed.sent(0, False, True), (2, 0, 0, 0, 0, 0, 0))
        self.assertEqual(completed.sent(1, True, False), (174, 8, 38, 4, 148, 0, 3))
        self.assertEqual(completed.sent(1, False, True), (175, 8, 38, 4, 148, 3, 8))
        params = profile.parameters(slot(2), preamp_relays=True, insert=True)
        self.assertEqual(params["mkii_insert_render_id"], 2054)
        self.assertEqual((params["input_strips_mask"], params["input_strips_virtual"]), (3, 1))
        for key in ("mkii_desktop_insert", "plugin_host", "mkii_insert_virtual", "mkii_insert_record"):
            self.assertEqual(params[key], "Y")
        driver = "\n".join(p.read_text() for p in HERE.parent.glob("*.c"))
        self.assertLessEqual(params.keys(), set(re.findall(r"MODULE_PARM_DESC\((\w+),", driver)))
        with self.assertRaises(RuntimeError):
            profile.parameters(slot(2), insert=True)

    def test_mixed_strip_lifetime(self):
        # Five shared modules. Adding two analog strips to the Virtual-only
        # session adds two transactions, twenty fills, two specs and four writes.
        plain = (8, 5, 26, 3, 6, 0, 0)
        # Virtual-only after 11 edits and 272 polls had 681 transactions,
        # 18 fills, 2 specs, 432 writes and 3 releases after DESTROY.
        played = validation.Insert(2, 1, True, 11, 272)
        for phase, counts, sent in (
            ("idle", validation.Insert(), (0,) * 7),
            ("live", validation.Insert(), plain),
            ("live", validation.Insert(1), plain),
            ("stopped", validation.Insert(1), (9, 5, 26, 3, 6, 3, 5)),
            ("live", validation.Insert(2, 1), (101, 8, 38, 4, 84, 0, 3)),
            ("live", validation.Insert(2, 1, True), (114, 8, 38, 4, 84, 0, 3)),
            ("live", played, (683, 8, 38, 4, 436, 0, 3)),
            ("stopped", played, (684, 8, 38, 4, 436, 3, 8)),
        ):
            with self.subTest(phase=phase, counts=counts):
                fields = dsp_snapshot(phase, mixed_sent=sent, queries=counts.queries,
                                      admitted=counts.inserts)
                validation.state(*fields, live=phase == "live", stopped=phase == "stopped",
                                 insert=counts)

    def test_mixed_controls_require_a_bound_insert_even_with_matching_totals(self):
        for counts, sent in (
            (validation.Insert(1, 0, True), (8, 5, 26, 3, 6, 0, 0)),
            (validation.Insert(2, 1, False, 1), (128, 8, 38, 4, 116, 0, 3)),
            (validation.Insert(2, 1, False, 0, 1), (102, 8, 38, 4, 84, 0, 3)),
            (validation.Insert(2, 1, True, -1), (87, 8, 38, 4, 52, 0, 3)),
            (validation.Insert(2, 1, True, 0, -1), (113, 8, 38, 4, 84, 0, 3)),
        ):
            fields = dsp_snapshot("live", mixed_sent=sent, queries=counts.queries,
                                  admitted=counts.inserts)
            with self.subTest(counts=counts), self.assertRaises(RuntimeError):
                validation.state(*fields, live=True, insert=counts)

    def test_mixed_state_after_destroy_requires_exact_placement_counts_and_references(self):
        counts = validation.Insert(2, 1, True, 11, 272)
        for phase, sent in (("live", (683, 8, 38, 4, 436, 0, 3)),
                            ("stopped", (684, 8, 38, 4, 436, 3, 8))):
            live = phase == "live"
            fields = dsp_snapshot(phase, mixed_sent=sent, queries=2, admitted=1)
            validation.state(*fields, live=live, stopped=not live, insert=counts)
            bad = [
                (1, "failures 0", "failures 1"), (1, "6 of 448", "4 of 448"),
                (2, "users 1", "users 2"), (2, "instances: 0", "instances: 1"),
                (2, "0 failed", "1 failed"), (2, "0 refused", "1 refused"),
                (2, "transactions 2,", "transactions 1,"), (2, "0 leaked", "1 leaked"),
                (2, "writes 436", "writes 404"), (2, f"transactions {sent[0]},",
                                                  f"transactions {sent[0] - 1},"),
            ]
            if live:
                bad += [(1, "0x9d1b0", "0x9d15c"), (1, "0x9d15c", "0x9d108"),
                        (1, "0x9d108", "0x9d1b0"), (1, "DSP input 24", "DSP input 25"),
                        (2, "used 206", "used 168"), (2, "holds 14", "holds 15"),
                        (2, "releases 3", "releases 2")]
            else:
                bad += [(2, "holds 0", "holds 1"), (2, "stops 3", "stops 2"),
                        (2, "releases 8", "releases 5")]
            for index, before, after in bad:
                with self.subTest(phase=phase, field=before):
                    changed = list(fields)
                    self.assertIn(before, changed[index])
                    changed[index] = changed[index].replace(before, after, 1)
                    with self.assertRaises(RuntimeError):
                        validation.state(*changed, live=live, stopped=not live, insert=counts)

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
        def layout(playback_stride=46, record_slot=18, playback_slot=20, lanes=1):
            text = [
                "io_map 1 (descriptor layout)", "model Apollo Twin MkII (device type 0x92)",
                "public_type 0x12", "rate 48000 Hz",
            ]
            for name, count, stride, slots, ids in (
                ("record", 16, 34, [0, 1, 26, 27, record_slot], [1, 2, 0x901, 0x902, 0x701]),
                ("playback", 10, playback_stride, [0, 1, 30, 31, playback_slot],
                 [0x901, 0x902, 0xa03, 0xa04, 0x701]),
            ):
                for lane in range(1, lanes):
                    slots.append(slots[-1] + 1)
                    ids.append(0x701 + lane)
                descriptor = dict(zip(slots, ids))
                slots.extend(i for i in range(stride) if i not in descriptor)
                text += ["", f"{name}: {count} ALSA channels, DMA frame {stride} slots, S/PDIF mode"]
                text.extend(f"  ch {i} slot {s} 0x{descriptor.get(s, 0):04x}"
                            for i, s in enumerate(slots[:count]))
                text.append(f"{name} descriptor: {stride} slots, word5 0x0")
                text.extend(f"  slot {i} 0x{descriptor.get(i, 0):04x}" for i in range(stride))
            return "\n".join(text)

        for lanes in (2, 4):
            full = layout(lanes=lanes)
            validation.desktop_layout(full, insert=True, lanes=lanes)
            for bad in (layout(lanes=lanes - 1), full.replace("slot 19", "slot 17"),
                        full.replace(f"0x{0x700 + lanes:04x}", "0x0701")):
                with self.assertRaises(ValueError):
                    validation.desktop_layout(bad, insert=True, lanes=lanes)
        validation.desktop_layout(layout())
        validation.desktop_layout(layout(), insert=True)
        for bad in (layout(record_slot=19), layout(playback_slot=21),
                    layout().replace("0x0a03", "0x0a01"), layout().replace("0x0701", "0x0702")):
            validation.desktop_layout(bad)
            with self.assertRaises(ValueError):
                validation.desktop_layout(bad, insert=True)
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

    def test_two_virtual_strips_require_exact_carrier_allocations(self):
        clock, dsp, host = dsp_snapshot("live", mixed_sent=(9, 5, 32, 4, 8, 0, 0))
        dsp = dsp.replace("virtual 0x1", "virtual 0x3").replace("6 of 448", "8 of 448")
        dsp += "\n  strip 3: Virtual 2 (DSP input 25), instance 0x9d0e2, live (taken)"
        host = host.replace("used 206", "used 244").replace("used 17440", "used 18464")
        host = host.replace("allocations 10 holds 10", "allocations 12 holds 12")
        host = host.replace("allocations 14 holds 14", "allocations 18 holds 18")
        counts = validation.Insert(lanes=2)
        validation.state(clock, dsp, host, True, insert=counts)
        for bad in (dsp.replace("8 of 448", "6 of 448"), dsp.replace("input 25", "input 24"),
                    dsp.replace("0x9d0e2", "0x9d108"), dsp.replace("virtual 0x3", "virtual 0x1")):
            with self.assertRaises(RuntimeError):
                validation.state(clock, bad, host, True, insert=counts)
        for bad in (host.replace("used 244", "used 206"), host.replace("holds 18", "holds 14"),
                    host.replace("transactions 9", "transactions 8")):
            with self.assertRaises(RuntimeError):
                validation.state(clock, dsp, bad, True, insert=counts)

    def test_four_virtual_strips_require_exact_carrier_allocations(self):
        counts = validation.Insert(lanes=4)
        clock, dsp, host = dsp_snapshot("live", mixed_sent=(11, 5, 44, 6, 12, 0, 0))
        dsp = dsp.replace("virtual 0x1", "virtual 0xf").replace("6 of 448", "12 of 448")
        dsp += "\n  strip 3: Virtual 2 (DSP input 25), instance 0x9d0e2, live (taken)"
        dsp += "\n  strip 4: Virtual 3 (DSP input 26), instance 0x9d0bc, live (taken)"
        dsp += "\n  strip 5: Virtual 4 (DSP input 27), instance 0x9d096, live (taken)"
        host = host.replace("used 206", "used 320").replace("used 17440", "used 20512")
        host = host.replace("allocations 10 holds 10", "allocations 16 holds 16")
        host = host.replace("allocations 14 holds 14", "allocations 26 holds 26")
        validation.state(clock, dsp, host, True, insert=counts)
        quota = validation.Insert(queries=2, quota=True, sequence=1, key="bx20st", lane=0)
        rolled = counts._replace(previous=(quota,))
        granted = host.replace("transactions 0,", "transactions 2,", 1)
        granted = granted.replace("0 board queries", "2 board queries").replace("0 admitted", "1 admitted")
        validation.state(clock, dsp, granted, True, insert=rolled)
        # A canceled stage has the same authorization but also a completed
        # placement and retirement, with no route or control transactions.
        stage = quota._replace(quota=False, canceled=True, handle=1, inserts=1,
                               charge=validation.Charge(2181, 7, 14, 12, 28))
        canceled = counts._replace(previous=(stage,), events=((1, True), (1, False)))
        retired = granted.replace("transactions 11, uploads 5 (replies ok 5", "transactions 23, uploads 12 (replies ok 12")
        retired = retired.replace("zero-fills 44, memspecs 6, writes 12, stops 0, releases 0",
                                  "zero-fills 58, memspecs 7, writes 40, stops 0, releases 7")
        validation.state(clock, dsp, retired, True, insert=canceled)
        for bad in (granted, retired.replace("1 admitted", "0 admitted"),
                    retired.replace("transactions 23,", "transactions 24,")):
            with self.assertRaises(RuntimeError):
                validation.state(clock, dsp, bad, True, insert=canceled)
        for bad in (host, granted.replace("1 admitted", "0 admitted"),
                    granted.replace("transactions 11,", "transactions 12,")):
            with self.assertRaises(RuntimeError):
                validation.state(clock, dsp, bad, True, insert=rolled)
        with self.assertRaises(RuntimeError):
            validation.state(clock, dsp, granted, True,
                             insert=counts._replace(previous=(quota._replace(handle=1),)))
        for bad in (dsp.replace("12 of 448", "8 of 448"), dsp.replace("input 27", "input 26"),
                    dsp.replace("0x9d096", "0x9d0bc"), dsp.replace("virtual 0xf", "virtual 0x3")):
            with self.assertRaises(RuntimeError):
                validation.state(clock, bad, host, True, insert=counts)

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
