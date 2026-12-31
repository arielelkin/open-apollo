# SPDX-License-Identifier: GPL-2.0-only
"""Synthetic mono strip transactions and optional local pin verification."""
import hashlib
import json
import os
from pathlib import Path
import struct
from types import SimpleNamespace

import pytest

import neve_table as table
from legacy_1176 import VirtualControls
from tools.compile_neve import ORDINALS, _visible, samples, sweep, verify_records


def synthetic(key):
    spans = table._LEGACY if key == "neve88legacy" else table._MODERN[:-1]
    startup = [["create", {"render_id": table._IDS[key], "input_pair": [24, 32]}]]
    startup.extend(["read", r, o, [0] * n] for r, o, n in spans)
    startup.append(["start"])
    raw = table._HEADER.pack(table._MAGIC, key.encode(), table._startup_hash(startup))
    sizes = tuple(map(len, table.grid(key)))
    preset = tuple(table._position(v, s) for v, s in zip(table.defaults(key), table.strides(key)))
    for axes, refs in table._layout(key):
        neutral = table._index(axes, sizes, preset)
        count = table.prod(sizes[i] for i in axes)
        pack = struct.Struct(f"<{len(refs)}I").pack
        def row(cell):
            if key == "neve88" and axes == table._ROUTES:
                return pack(32 + cell // 16, 0)
            if key == "neve88legacy" and axes == table._ROUTES:
                return pack(0, (cell // 16) * 0x3f800000, 0, 0)
            return pack(*([cell ^ neutral] * len(refs)))
        raw += b"".join(map(row, range(count)))
    return raw, startup


def load(key, raw, startup):
    return table.load_table(raw, hashlib.sha256(raw).hexdigest(), key=key, startup=startup)


def transactions(t):
    for i, value in sweep(t._key):
        target = list(t.values)
        target[i] = value
        edit = t.plan(tuple(target))
        if edit is None:
            continue
        assert edit.before == t.observations
        # The offline provider omits the switch read supplied by the owner.
        calls = [["read", *x] for x in edit.before if x[:2] not in ((22, 0), (26, 0))]
        calls.append(["write", edit.words])
        calls.extend(["read", *x] for x in edit.after if x[:2] not in ((22, 0), (26, 0)))
        t.commit(edit, edit.after)
        yield i, edit.values, calls


@pytest.mark.parametrize("key", table._IDS)
def test_direct_setters_cover_every_bank_cell_and_restore_preset(key):
    ids = ORDINALS[key]
    preset = table.defaults(key)
    positions = dict(zip(ids, preset))
    events = []

    def setter(ordinal, value):
        assert positions[ordinal] != value
        positions[ordinal] = value
        events.append((ordinal, value))
        return value, None

    cap = SimpleNamespace(events=events, set_control=setter,
                          read_values=lambda: [positions.get(i) for i in range(max(ids) + 1)])
    grid = tuple(table.grid(key))
    seen = {axes: set() for axes, _ in table._layout(key)}
    for index, values, batch in samples(key, SimpleNamespace(cap=cap)):
        assert batch == [(ids[index], values[index])]
        assert values[index] in grid[index]
        # The compiler fills a cell only when one of its axes changes.
        for axes, cells in seen.items():
            if index in axes:
                cells.add(tuple(values[i] for i in axes))
    assert tuple(positions[i] for i in ids) == preset
    for axes, cells in seen.items():
        assert len(cells) == table.prod(len(grid[i]) for i in axes)


@pytest.mark.parametrize("key", table._IDS)
def test_all_positions_and_charges(key):
    import sys
    from unittest.mock import patch

    root = Path(__file__).parents[2]
    with patch.object(sys, "path", [str(root / "driver/twin-service"), *sys.path]):
        from twin_service.validation import INPUT_COST
    spec = json.loads((root / "vst3/classics.json").read_bytes())[key]
    assert tuple(spec["ordinals"]) == ORDINALS[key]
    assert tuple(spec["defaults"]) == table.defaults(key)
    assert tuple(spec["maxima"]) == table.maxima(key)
    assert tuple(spec["strides"]) == table.strides(key)
    assert len(set(spec["ids"])) == len(spec["labels"]) == len(spec["ordinals"])
    t = load(key, *synthetic(key))
    costs = INPUT_COST[key]
    assert len(costs.edits) == len(t.values)
    seen = set()
    for i, values, calls in transactions(t):
        seen.add(i)
        before = next(j for j, c in enumerate(calls) if c[0] == "write")
        words = calls[before][1]
        cursor = count = 0
        while cursor < len(words):
            count += 1
            cursor += words[cursor] & 0xffff
        supplemental = 0 if key == "neve88legacy" else 1 + (i in table._ROUTES)
        assert before + (key == "neve88") == costs.before_write
        assert (len(calls) + 4 + supplemental, count) == costs.edits[i]
    assert seen == set(range(len(t.values)))
    assert t.values == table.defaults(key)


@pytest.mark.parametrize("key", table._IDS)
def test_independent_grids_and_gate_switch(key):
    t = load(key, *synthetic(key))
    for i, stride in enumerate(table.strides(key)):
        for raw in tuple(table.grid(key))[i]:
            target = list(t.values)
            target[i] = raw
            assert t.quantize(tuple(target)) == tuple(target)
        if stride > 1:
            raw = table.defaults(key)[i]
            target = list(t.values)
            target[i] = table._position(raw, stride) * stride
            assert t.quantize(tuple(target)) == t.values
    for i in (5, 12, 14, 15, 17, 26, 27, 24, 25, 28, 29, 30, 0, 4):
        target = list(t.values)
        target[i] = table.maxima(key)[i]
        edit = t.plan(tuple(target))
        assert edit and edit.values == tuple(target)
        t.commit(edit, edit.after)
    assert t.values[5] == t.values[12] == t.values[4] == 1
    assert t.values[0] == t.values[28] == 32768


@pytest.mark.parametrize("key", table._IDS)
def test_bank_binding_and_retirement(key):
    raw, startup = synthetic(key)
    with pytest.raises(ValueError):
        table.load_table(raw, "0"*64, key=key, startup=startup)
    for malformed in (raw[:-4], raw[:-4] + struct.pack("<I", 0x7f800000)):
        with pytest.raises(ValueError):
            load(key, malformed, startup)
    with pytest.raises(ValueError):
        load(key, raw, startup[:-1])
    with pytest.raises(ValueError):
        load("unknown", raw, startup)
    t = load(key, raw, startup)
    for bad in [(0,), (False, 1, 2, 3, 0), (0, 0, 0, 0, 2), (32769, 1, 2, 3, 0)]:
        with pytest.raises(ValueError):
            t.plan(bad)
    assert t.plan((16511, *t.values[1:])) is None
    with pytest.raises(ValueError):
        t.plan((0, 0, *t.values[2:]))
    edit = t.plan((16512, *t.values[1:]))
    assert edit.values[0] == 16640
    with pytest.raises(RuntimeError):
        t.plan(t.values)
    with pytest.raises(ValueError):
        t.commit(edit, edit.after[:-1])
    assert t.values == table.defaults(key)
    with pytest.raises(RuntimeError):
        t.plan(t.values)


def test_legacy_retains_partner_and_sequence_order():
    key = "neve88legacy"
    t = load(key, *synthetic(key))
    first = t.plan((0, *t.values[1:]))
    assert len(first.words) == 30 and first.words[3] == first.words[-1] == 130
    t.commit(first, first.after)
    second = t.plan((0, 32768, *t.values[2:]))
    assert second.words[7:15] == first.words[7:15]
    t.commit(second, second.after)
    switch = t.plan((*t.values[:4], 1, *t.values[5:]))
    assert len(switch.words) == 206
    assert switch.words[3] == 136 and switch.words[-1] == 141
    assert switch.after[0][2][6] == 0x3f800000
    t.commit(switch, switch.after)
    assert t.plan(table.defaults(key)[:1] + t.values[1:]).words[3] == 154


def test_newer_owner_checks_switch_on_bind_before_and_after():
    key = "neve88"
    t = load(key, *synthetic(key))
    checks = []
    memory = {(r, o+j): w for r, o, data in t.observations for j, w in enumerate(data)}

    def service(instance, *, read=None, writes=None):
        if read:
            row, offset, n = read
            if (row, offset) == (22, 0):
                checks.append(memory[row, offset])
            return tuple(memory[row, offset+j] for j in range(n))
        assert len(writes) == 44
        assert writes[3] == 33 and writes[7] == 64 and writes[-1] == 65
        memory[17, 7] = memory[17, 18] = 64
        memory[20, 7] = memory[20, 16] = 65
        # An unchanged switch must fail even when both marker pairs advanced.

    controls = VirtualControls(service, SimpleNamespace(dsp=1), t)
    controls.verify()
    with pytest.raises(ValueError, match="unconfirmed"):
        controls.service((*t.values[:4], 1, *t.values[5:]))
    assert checks == [32, 32, 32]
    with pytest.raises(RuntimeError, match="retired"):
        controls.verify()


@pytest.mark.parametrize("key", table._IDS)
def test_private_replay(key):
    root = os.environ.get("OA_TEST_NEVE")
    if not root:
        pytest.skip("optional local mono 88RS profiles")
    import desktop_classics

    folder = Path(root) / key
    data = (folder / "startup.json").read_bytes()
    for name, digest in desktop_classics.files(key, data).items():
        assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == digest
    startup = desktop_classics.startup(key, data)
    raw = (folder / "controls.bin").read_bytes()
    t = desktop_classics.load_table(key, startup, raw)
    if key == "neve88":
        from native_chain_composer import _shadow

        shadow = _shadow(startup[0][1]["commands"])
        # A freshly resumed 2190 may advertise Power On while the DSP
        # matrix still passes dry. Check both the wet and dry assignments.
        wet = shadow[17, 8]
        assert 0 < wet < 0x7f800000 and shadow[17, 9] == 0
        assert shadow[22, 0] == 32
        assert t.observations[-1] == (22, 0, (32,))
    examples = json.loads((folder / "examples.json").read_bytes())
    assert len(examples) == 4 * len(t.values)
    for example in examples:
        edit = t.plan(tuple(example["values"][i] for i in ORDINALS[key]))
        calls = [["read", r, o, list(data)] for r, o, data in _visible(edit.before, (22, 0))]
        calls.append(["write", list(edit.words)])
        calls.extend(["read", r, o, list(data)] for r, o, data in _visible(edit.after, (22, 0)))
        assert calls == example["calls"]
        t.commit(edit, edit.after)
        if key == "neve88":
            assert t.observations[0][2][1] > 0 and t.observations[0][2][2] == 0
    assert t.values == table.defaults(key)
    if key == "neve88":
        assert t.observations[0][2][1:3] == (wet, 0)


def physical_fixture(key, tap):
    raw, startup = synthetic(key)
    rid = table._IDS[key]
    mask = (0x140006, (6 << 24) | 1, 2, 1, 1, 4)
    def blocks(shift):
        for _, r, o, values in startup[1:-1]:
            yield from table._encode(r + shift, o, values)

    initial = tuple(blocks(0))
    moved = tuple(blocks(4))
    startup[0][1].update(resources=["stub"], scratch=[0, 0, 0],
                         commands=[*initial, *table._encode(6, 8, (1,)), *table._encode(22, 0, (32,)), *mask])
    startup[1:1] = [["read", 6, 1, [1, 1]], ["read", 6, 4, [4]]]
    startup.extend([["read", 6, 1, [1, 1]], ["read", 6, 4, [4]]])
    raw = table._HEADER.pack(table._MAGIC, key.encode(), table._startup_hash(startup)) + raw[table._HEADER.size:]
    route = [["read", 0, 7, [2118]], ["read", 0, 9, [rid]], ["read", 1, 4, [4-tap]],
             ["read", 10, 1, [1, 1]], ["read", 10, 4, [tap]]]
    delay = 145 if key == "neve88" and tap == 4 else 200
    recipe = dict(startup[0][1], input_pair=[1, 32], chain=True, stage=True, dsp=1,
                  commands=[*moved, *table._encode(10, 8, (1,)), *table._encode(26, 0, (32,)),
                            0x140006, (10 << 24) | 1, 2, 1, 1, tap])
    data = [["read", r+4, o, values] for _, r, o, values in startup[3:-3]]
    return raw, startup, [["create", recipe], ["read", 1, 16, [delay]], *route, *data, ["start"], *route]


@pytest.mark.parametrize("key", table._IDS)
@pytest.mark.parametrize("tap", (0, 4))
def test_physical_binding(key, tap):
    raw, startup, physical = physical_fixture(key, tap)

    def bind():
        return table.load_input_table(raw, hashlib.sha256(raw).hexdigest(),
                                      key=key, startup=startup, physical=physical)

    t = bind()
    assert t.observations[0][0] == (10 if key == "neve88legacy" else 21)
    assert t.plan((*t.values[:4], 1, *t.values[5:])).words[1] >> 24 == (10 if key == "neve88legacy" else 26)
    physical[0][1]["commands"][3] ^= 1
    with pytest.raises(ValueError, match="initializer"):
        bind()
    physical[0][1]["commands"][3] ^= 1
    physical[-1][3] = [4-tap]
    with pytest.raises(ValueError, match="taps"):
        bind()


@pytest.mark.parametrize("key", table._IDS)
@pytest.mark.parametrize("mode", ("rec", "mon"))
def test_private_input_transactions(key, mode):
    root = os.environ.get("OA_TEST_NEVE")
    if not root:
        pytest.skip("optional local mono 88RS profiles")
    import desktop_classics
    from desktop_1176 import input_files

    folder = Path(root) / key
    path = Path(root).parent / "inputs" / f"{key}-{mode}" / "startup.json"
    startup = desktop_classics.startup(key, (folder / "startup.json").read_bytes())
    raw = (folder / "controls.bin").read_bytes()
    data = path.read_bytes()
    for name, digest in input_files(f"{key}-{mode}", data).items():
        assert hashlib.sha256((path.parent / name).read_bytes()).hexdigest() == digest
    physical = json.loads(data)
    moved = table.load_input_table(raw, desktop_classics.PROFILES[key].controls, key=key,
                                   startup=startup, physical=physical)
    evidence = Path(root).parent / "captures" / f"{key}-{mode}.jsonl"
    with evidence.open() as stream:
        verify_records(key, moved, physical, map(json.loads, stream))
    assert moved.values == table.defaults(key)


def test_reject_incomplete_or_different_physical_mapper_transaction():
    key = "neve88"
    raw, startup, physical = physical_fixture(key, 0)

    def bind():
        return table.load_input_table(raw, hashlib.sha256(raw).hexdigest(),
                                      key=key, startup=startup, physical=physical)

    records = list(transactions(bind()))
    verify_records(key, bind(), physical, records)
    with pytest.raises(ValueError, match="missing"):
        verify_records(key, bind(), physical, records[:-1])
    first_write = next(call for call in records[0][2] if call[0] == "write")
    first_write[1] = (*first_write[1][:-1], 17)
    with pytest.raises(ValueError, match="mapper transaction"):
        verify_records(key, bind(), physical, records)


@pytest.mark.parametrize("key", table._IDS)
def test_cancel_only_exact_unpublished_input_proposal(key):
    raw, startup, physical = physical_fixture(key, 0)
    t = table.load_input_table(raw, hashlib.sha256(raw).hexdigest(),
                               key=key, startup=startup, physical=physical)
    before = t.observations
    target = (*t.values[:4], 1, *t.values[5:])
    first = t.plan(target)
    t.cancel_unpublished(first)
    assert t.values == table.defaults(key) and t.observations == before
    second = t.plan(target)
    assert first == second and first is not second
    with pytest.raises(ValueError):
        t.cancel_unpublished(first)
    with pytest.raises(RuntimeError):
        t.plan(target)
    v = load(key, raw, startup)
    with pytest.raises(ValueError):
        v.cancel_unpublished(v.plan(target))
