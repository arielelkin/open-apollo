# SPDX-License-Identifier: GPL-2.0-only
from itertools import product
import unittest

from twin_fakes import HERE  # noqa: F401  import the checkout's service package
from twin_service.profile import INPUT_FX_CODES, pack_control, pack_input, unpack_control, unpack_input, valid_chain


class Packets(unittest.TestCase):
    def test_orders_bounded_by_create_and_one_tap(self):
        for index in (0, 1):
            self.assertEqual(pack_input(index, [14]), index << 16 | 14)
            for n in range(1, 5):
                for codes in product((13, 14, 17, 18, 19, 20), repeat=n):
                    mixed = len({c % 2 for c in codes}) > 1
                    modern = sum(c in (19, 20) for c in codes)
                    legacy = sum(c in (17, 18) for c in codes)
                    fits = not mixed and (not modern or n <= 2) and modern <= 1
                    self.assertEqual(valid_chain(codes), fits and (n < 4 or legacy < 2))
                    if valid_chain(codes):
                        self.assertEqual(unpack_input(pack_input(index, codes)), (index, codes))
            for bad in (0, 12, 21, 14 << 17, 1 << 31 | 14, 1 << 31 | 14 | 14 << 14,
                        1 << 31 | 14 | 14 << 7 | 1 << 29, 1 << 31 | 13 | 14 << 7):
                with self.assertRaises(ValueError):
                    unpack_input(bad)

    def test_physical_classic_packets(self):
        for rec in range(65, 103, 2):
            for mode in (0, 1):
                codes = (rec + mode, 69 + mode)
                if rec == 95:
                    self.assertFalse(valid_chain(codes))
                    self.assertTrue(valid_chain(codes[:1]))
                    continue
                self.assertEqual(unpack_input(pack_input(1, codes)), (1, codes))
                self.assertFalse(valid_chain((codes[0], codes[1] ^ 1)))
        self.assertTrue(valid_chain((65, 13, 69)))
        self.assertTrue(valid_chain((70, 78, 84, 86)))
        self.assertFalse(valid_chain((65, 67)))
        self.assertFalse(valid_chain((68, 66)))
        self.assertFalse(valid_chain((113,)))
        for code in range(103, 113):
            for index in (0, 1):
                self.assertEqual(unpack_input(pack_input(index, (code,))), (index, (code,)))
            self.assertFalse(valid_chain((code, code)))
            self.assertFalse(valid_chain((code, code - 24)))
            self.assertFalse(valid_chain((code - 24, code)))
        self.assertFalse(valid_chain((101, 101, 101, 93)))  # 209 samples
        self.assertTrue(valid_chain((102, 102, 102, 94)))  # same chain, dry capture
        self.assertTrue(valid_chain((101, 101, 99, 93)))  # SE has no printed delay

    def test_all_positions_and_large_knobs(self):
        self.assertEqual(pack_control(1, 13, 0, 3, 2048), 13 << 20 | 1 << 19 | 3 << 16 | 2048)
        for args in product((0, 1), INPUT_FX_CODES, range(4), range(64), (0, 32768)):
            self.assertEqual(unpack_control(pack_control(*args)), args)

    def test_classic_control_order_and_costs_match_catalog(self):
        import json
        from pathlib import Path
        from twin_service import profile, validation

        source = Path(__file__).resolve().parents[3]
        specs = json.loads((source / "vst3/classics.json").read_bytes())
        self.assertEqual(len(profile.PHYSICAL_CLASSICS), 24)
        for key in profile.PHYSICAL_CLASSICS:
            spec = specs[key]
            cost = validation.INPUT_COST[key]
            self.assertEqual(cost.startup.render_id, spec["id"])
            self.assertEqual(len(cost.edits), len(spec["ordinals"]))
            self.assertEqual(validation.INPUT_MAXIMA[key], tuple(spec["maxima"]))
            self.assertEqual(len(set(validation._INPUT_MODULES[key])), cost.startup.modules)
            self.assertEqual(profile.input_profiles({key}), (key + "-rec", key + "-mon"))
