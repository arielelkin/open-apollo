"""Synthetic cold handler tests. No user files or device access."""
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plugin_mapper.executor import bx20_startup as bx


def profile():
    return dict(dll=dict(sha256=bx.DLL), stereo_channel_request=True,
                descriptor=dict(status='original_adjustor_discovered', secondary_vtable='0x1802cf8f8',
                                secondary_object_offset=240, receiver_from_parameter_block=-656),
                parameter_block=dict(constructor=dict(kind='standalone_pb_constructor',
                                                      parent_constructor_va='0x1800d6ff0')))


def cold_body():
    first, last = bx.FIRST, bx.LAST
    events = [None] * 430 + [['begin', first, last, 24]]
    events += [['write', first + 2, [0]]] * 374
    events += [['write', first + 512 * i, [0] * 512] for i in range(1, 89)]
    return SimpleNamespace(events=events, atomic=(first, last, 24), shadow={first: 24, last: 23},
                           arg={1: first, 2: last, 3: 999}.__getitem__, rd=lambda addr: 24)


class TestStartup(unittest.TestCase):
    def test_only_bx_cache_invalidated(self):
        from plugin_mapper.__main__ import cache_key
        from executor import bx20_startup
        with patch.object(bx20_startup, 'DLL', None):
            old = cache_key(bx.DLL, 'sdk', {})
            other = cache_key('other', 'sdk', {})
        self.assertNotEqual(old, cache_key(bx.DLL, 'sdk', {}))
        self.assertEqual(other, cache_key('other', 'sdk', {}))

    def test_topology_and_first_start(self):
        for stereo in (False, True):
            p = profile()
            p['stereo_channel_request'] = stereo
            bx.configure(p, 2181)
            self.assertEqual(p['carrier_channels'], 2 if stereo else 1)
            mem = {0x1802cf8f8 + 0x88: 0x1800d6f50}
            cap = SimpleNamespace(profile=p, sdk_sha256=bx.SDK, host_channels=1 + stereo,
                                  carrier_channels=p['carrier_channels'], parent=0x1000, this=0x1380,
                                  rq=lambda addr: mem.get(addr, 0), wq=mem.__setitem__, imports=[],
                                  uc=SimpleNamespace(mem_write=mem.__setitem__), maxima=[1]*17)
            bx.prepare(cap)
            self.assertEqual(mem[0x10f0], 0x1802cf8f8)
            self.assertEqual(mem[0x20d0], b'\x01')
            with self.assertRaises(ValueError):
                bx.prepare(cap)
            del mem[0x10f0]
            cap.host_channels = 2 - stereo
            with self.assertRaises(ValueError):
                bx.prepare(cap)
            cap.host_channels = 1 + stereo
            cap.sdk_sha256 = 'different'
            with self.assertRaises(ValueError):
                bx.prepare(cap)
        with self.assertRaises(ValueError):
            bx.configure(profile(), 2190)

    def test_repeated_begin_preserves_first_marker_without_inventing_an_end(self):
        cap = cold_body()
        body = cap.events[431:]
        bx.restart(cap)
        self.assertIsNone(cap.atomic)
        self.assertEqual(cap.events[430], ['write', bx.FIRST, [24]])
        self.assertEqual(cap.events[431:], body)
        self.assertEqual(cap.shadow[bx.LAST], 23)
        for field in ('scope', 'missing', 'counter', 'range', 'end'):
            cap = cold_body()
            if field == 'scope':
                cap.atomic = (bx.FIRST, bx.LAST, 23)
            elif field == 'missing':
                cap.events.pop()
            elif field == 'counter':
                cap.rd = lambda addr: 23
            elif field == 'range':
                cap.events[-1][1] = bx.LAST - 511
            else:
                cap.shadow[bx.LAST] = 24
            with self.assertRaises(ValueError):
                bx.restart(cap)
            self.assertIsNotNone(cap.atomic)

    def test_array_size_and_bounds(self):
        self.assertTrue(bx.forced_array(bx.LAST - 512, 512, 1, 1))
        for ref in (0, bx.FIRST, bx.LAST - 511):
            self.assertFalse(bx.forced_array(ref, 512, 1, 1))
        for args in ((511, 1, 1), (513, 1, 1), (512, 2, 1), (512, 1, 2)):
            self.assertFalse(bx.forced_array(bx.FIRST + 1, *args))

    def test_validate_inactive_memory(self):
        rows = [[1, 16, 0xffffffff, 0]] + [[1, 8, 3, 0]] * 69
        rows[27] = [3, 633955, 4, 0]
        rows[28] = [3, 2048, 5, 2]
        desc = dict(rows=rows, sample_rate=48000, configured_input_channels=2, render_id=2181)
        cap = SimpleNamespace(defaults={bx.LAST: 36}, shadow={bx.LAST: 36},
                              events=[], startup_events=[], carrier_channels=2)
        bx.check_descriptor(cap, desc, desc.copy())
        with self.assertRaises(ValueError):
            bx.check_descriptor(cap, desc, dict(desc, scratch=[1, 2, 3]))
        for ref in (4, bx.LAST + 1, 28 << 24, 70 << 24):
            cap.defaults[ref] = cap.shadow[ref] = 0
            with self.assertRaises(ValueError):
                bx.check_descriptor(cap, desc, desc)
            del cap.defaults[ref], cap.shadow[ref]
        cap.events.append(['write', bx.LAST, [36]])
        with self.assertRaises(ValueError):
            bx.check_descriptor(cap, desc, desc)

    def test_incomplete_tank_is_rejected(self):
        class Shadow(dict):
            def __len__(self):
                return 318276

        shadow = Shadow({bx.FIRST: 36, bx.LAST: 36})
        tail = []
        for n in (23, *range(25, 37)):
            tail.extend([['begin', bx.FIRST, bx.LAST, n], ['end', bx.LAST, n]])
        tail += [['timing', r, 1, 4, .05] for r in (0x1000000, 0x4000000)]
        blocks = [['write', bx.FIRST + 512 * i, [0] * 512] for i in range(1, 617)]
        tail += blocks + blocks[88:]
        tail += [['write', 7, [1]]] * (6177 - len(tail))
        events = [None] * 168 + tail
        bx.verify(events, shadow)
        events[196] = ['write', 7, [1]]
        with self.assertRaises(ValueError):
            bx.verify(events, shadow)
        with self.assertRaises(ValueError):
            bx.verify(events[:168], shadow)

    def test_changed_dll_or_manifest_fails_only_that_title(self):
        from tempfile import TemporaryDirectory
        from plugin_mapper import __main__ as mapper

        updated = 'f' * 64
        supported = mapper.cache_key(bx.DLL, bx.SDK, {}, render_id=2181)
        for digest, rid in ((updated, 2181), (bx.DLL, 2190), (bx.DLL, None)):
            key = mapper.cache_key(digest, bx.SDK, {}, render_id=rid)
            self.assertNotEqual(key, supported)
            if digest == updated:
                self.assertNotEqual(key, mapper.cache_key(updated, bx.SDK, {}))
            with TemporaryDirectory() as work, patch.object(mapper, 'run') as worker:
                item = dict(family='generic', record=dict(render_id_manifest=rid))
                builder = mapper.Mapper(SimpleNamespace(work=Path(work)), {}, {}, {'BX': item}, bx.SDK)
                result = builder.map('BX', key)
                worker.assert_not_called()
                self.assertEqual(result['built'], [])
                self.assertIn('unsupported BX 20', result['failures']['mapper'])
                index = mapper.load_index(work)
                index['bundles'] = [{'name': 'BX'}, {'name': 'peer'}]
                mapper.merge(index, result)
                self.assertEqual(index['bundles'], [{'name': 'peer'}])
                self.assertEqual(list(index['failures']), ['BX'])
