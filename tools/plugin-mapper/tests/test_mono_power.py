"""Synthetic original setter and mapper sweep. No user files or device access."""
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plugin_mapper.executor import mono_power as power


class Capture:
    def __init__(self):
        self.profile = {'dll': {'sha256': power.DLL}, 'stereo_channel_request': False}
        self.host_channels = 1
        self.maxima = (1,) * 45
        self.values = [0] * 44 + [1]
        self.captured_properties = {44: {'Name': {'value': 'Power'}}, 26: {'Name': {'value': 'EQ Enable'}}}
        self.shadow = {power.MIX+i: 0 for i in range(-1, 11)}
        self.shadow[power.MIX+1] = power.BYPASS[1]
        self.calls = []

    def read_values(self):
        return tuple(self.values)

    def set_control(self, index, value):
        self.calls.append((index, value))
        self.shadow[power.MIX-1] = self.shadow[power.MIX+10] = 1
        self.shadow[power.MIX], self.shadow[power.MIX+1] = 123, 0
        return value, self.shadow.copy()


class TestMonoPower(unittest.TestCase):
    def test_only_the_affected_dll_invalidates_a_previously_cached_map(self):
        from plugin_mapper.__main__ import cache_key
        from unittest.mock import patch
        from executor import mono_power

        def revision(dll):
            return cache_key(dll, 'test-sdk', {})['known_good']

        unaffected = revision('another-dll')
        # An unrelated DLL has the same pre-fix mapper facts as 2190.
        with patch.object(mono_power, 'DLL', None):
            previous = revision(power.DLL)
            self.assertEqual(revision('another-dll'), unaffected)
        self.assertNotEqual(revision(power.DLL), previous)

    def test_only_cold_bypass(self):
        cap = Capture()
        power.settle(cap)
        power.settle(cap)
        self.assertEqual(cap.calls, [(44, 1)])
        self.assertEqual(cap.shadow[power.MIX], 123)
        cap = Capture()
        cap.values[44] = 0
        power.settle(cap)
        self.assertEqual(cap.calls, [])

    def test_stereo_requires_a_matching_host_and_request(self):
        cap = Capture()
        with self.assertRaises(ValueError):
            power.settle(cap, stereo=True)
        cap.host_channels = 2
        with self.assertRaises(ValueError):
            power.settle(cap, stereo=True)
        cap.profile['stereo_channel_request'] = True
        power.settle(cap, stereo=True)
        power.settle(cap, stereo=True)
        self.assertEqual(cap.calls, [(44, 1)])

    def test_wrong_profile(self):
        for change in ('dll', 'stereo', 'name'):
            cap = Capture()
            if change == 'dll':
                cap.profile['dll']['sha256'] = '0' * 64
            if change == 'stereo':
                cap.profile['stereo_channel_request'] = True
            if change == 'name':
                cap.captured_properties[44]['Name']['value'] = 'Other'
            with self.assertRaises(ValueError):
                power.settle(cap)
            self.assertEqual(cap.calls, [])

    def test_changes_outside_power(self):
        for change in ('vector', 'shadow', 'marker', 'bypass'):
            cap = Capture()

            def update(index, value):
                actual, shadow = Capture.set_control(cap, index, value)
                if change == 'vector':
                    cap.values[0] = 1
                elif change == 'shadow':
                    shadow[0] = 777
                elif change == 'marker':
                    shadow[power.MIX-1] = 3
                else:
                    shadow[power.MIX+1] = power.BYPASS[1]
                return actual, shadow

            cap.set_control = update
            with self.assertRaises(ValueError):
                power.settle(cap)

    def test_startup_matches_on_and_both_eq_positions(self):
        cap = Capture()
        power.settle(cap)
        startup = dict(integer_values=cap.values, shadow={hex(k): v for k, v in cap.shadow.items()})
        execution = dict(descriptor={'render_id': 2190}, startup=startup)
        bank = [cap.shadow[power.MIX+i] for i in range(10)]

        def sample(i, payload):
            return dict(integer=i, readback=i, events=[['write', power.MIX, list(payload)]])

        sweep = {44: dict(samples=[sample(0, [*power.BYPASS, *bank[2:]]), sample(1, bank)]),
                 26: dict(samples=[sample(0, bank), sample(1, bank)])}
        power.verify(execution, sweep)
        with self.assertRaisesRegex(ValueError, 'unexpected stereo Power startup'):
            power.verify(execution, sweep, stereo=True)
        for i in (-1, 10):
            startup['shadow'][hex(power.MIX+i)] = 63
        power.verify(execution, sweep, stereo=True)
        for invalid in (0, 0x7f800000, 0x7fc00000, 0xbf800000):
            startup['shadow'][hex(power.MIX)] = invalid
            with self.assertRaisesRegex(ValueError, 'invalid mono Power mix'):
                power.verify(execution, sweep)
        startup['shadow'][hex(power.MIX)] = bank[0]
        for group in sweep.values():
            for item in group['samples']:
                payload = item['events'][0][2]
                payload[0] ^= 1
                with self.assertRaises(ValueError):
                    power.verify(execution, sweep)
                payload[0] ^= 1


if __name__ == '__main__':
    unittest.main()
