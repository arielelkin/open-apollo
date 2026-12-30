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
                for codes in product(INPUT_FX_CODES, repeat=n):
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

    def test_all_positions_and_large_knobs(self):
        self.assertEqual(pack_control(1, 13, 0, 3, 2048), 13 << 20 | 1 << 19 | 3 << 16 | 2048)
        for args in product((0, 1), INPUT_FX_CODES, range(4), range(64), (0, 32768)):
            self.assertEqual(unpack_control(pack_control(*args)), args)
