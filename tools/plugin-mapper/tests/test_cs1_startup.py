"""Cold CS-1 callback contracts. No DLL, device or private data required."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plugin_mapper.executor import cs1_startup as cs


def receiver(stereo):
    p = dict(dll=dict(sha256=cs.DLL), stereo_channel_request=stereo,
             parameter_block=dict(constructor=dict(kind='inline_span')),
             descriptor=dict(status='original_secondary_body_discovered',
                             secondary_vtable='0x1802dae70', secondary_object_offset=240,
                             receiver_from_parameter_block=-0x4ef48))
    mem = {0x1802dae70 + 0x88: 0x1800d4170}
    return SimpleNamespace(profile=p, sdk_sha256=cs.SDK, host_channels=1 + stereo,
                           carrier_channels=1 + stereo, maxima=[1]*54, parent_bound=None,
                           parent=0x1000, this=0x10f0 + 0x4ef48,
                           rq=lambda addr: mem.get(addr, 0), wq=mem.__setitem__)


class TestCS1Startup(unittest.TestCase):
    def test_direct_use_rejects_stale_profiles(self):
        profile = receiver(False).profile
        with self.assertRaises(ValueError):
            cs.use_handler(profile)
        profile['cs1_startup'] = True
        self.assertTrue(cs.use_handler(profile))
        profile['dll']['sha256'] = 'other'
        with self.assertRaises(ValueError):
            cs.use_handler(profile)
        del profile['cs1_startup']
        self.assertFalse(cs.use_handler(profile))

    def test_invalidate_only_affected_cache_entries(self):
        from plugin_mapper.__main__ import cache_key
        from executor import cs1_startup
        for dll, rid, changed in ((cs.DLL, 2064, True), (cs.DLL, 0, True),
                                  ('different', 2064, True), ('other', 2066, False)):
            with patch.multiple(cs1_startup, DLL=None, RENDER_ID=None):
                old = cache_key(dll, cs.SDK, {}, render_id=rid)
            self.assertEqual(changed, old != cache_key(dll, cs.SDK, {}, render_id=rid))

    def test_inconsistent_dll_or_manifest_never_enters_discovery(self):
        from plugin_mapper import __main__ as mapper
        for dll, rid in ((cs.DLL, 2066), ('new-build', 2064)):
            with TemporaryDirectory() as work, patch.object(mapper, 'run') as worker:
                entry = dict(family='generic', record=dict(render_id_manifest=rid))
                builder = mapper.Mapper(SimpleNamespace(work=Path(work)), {}, {}, {'CS': entry}, cs.SDK)
                result = builder.map('CS', mapper.cache_key(dll, cs.SDK, {}, render_id=rid))
                worker.assert_not_called()
                self.assertEqual(result['built'], [])
                self.assertIn('unsupported CS-1', result['failures']['mapper'])

    def test_receiver_is_cold_and_matches_host_width(self):
        for stereo in (False, True):
            cap = receiver(stereo)
            cs.prepare(cap)
            self.assertEqual(cap.rq(0x10f0), 0x1802dae70)
            with self.assertRaises(ValueError):
                cs.prepare(cap)
            for name, value in (('sdk_sha256', 'other'), ('this', 0x10f0),
                                ('parent_bound', 1), ('carrier_channels', 2 - stereo)):
                cap = receiver(stereo)
                setattr(cap, name, value)
                with self.assertRaises(ValueError):
                    cs.prepare(cap)
                self.assertEqual(cap.rq(0x10f0), 0)

    def test_five_eq_writes_even_when_their_values_were_already_present(self):
        eq = [['write', offset, [0]*10] for offset in range(23, 64, 10)]
        times = [['timing', 5, 60], ['timing', 98, 16], ['timing', 151, 18]]
        cs.check_blocks(eq + times)
        for partial in (eq[4:] + times, eq + times[:-1], eq + times + times):
            with self.assertRaises(ValueError):
                cs.check_blocks(partial)

    def test_reject_duplicate_delay_resume_and_invalid_writes(self):
        rows = [[1, 320, 0xffffffff, 0]] + [[1, 1, i, 0] for i in range(31)]
        desc = dict(rows=rows, render_id=2064, sample_rate=48000, configured_input_channels=2)
        shadow = {**dict.fromkeys(range(31, 306), 0),
                  **dict.fromkeys((i << 24 for i in range(1, 32)), 0), 105: 27, 122: 27}
        cap = SimpleNamespace(carrier_channels=2, defaults=shadow, shadow=shadow,
                              events=[], startup_events=[])
        cs.check_descriptor(cap, desc, desc)
        shadow[105] = shadow[122] = 31
        with self.assertRaises(ValueError):
            cs.check_descriptor(cap, desc, desc)
        shadow[105] = shadow[122] = 27
        del shadow[31]
        for addr in (0, 320, 32 << 24):
            shadow[addr] = 0
            with self.assertRaises(ValueError):
                cs.check_descriptor(cap, desc, desc)
            del shadow[addr]
        shadow[31] = 0
        rows[1][3] = 2
        with self.assertRaises(ValueError):
            cs.check_descriptor(cap, desc, desc)
