# SPDX-License-Identifier: GPL-2.0-only
"""Synthetic data only. Private owner sweeps run separately in compile_grid."""
import hashlib
import json
from pathlib import Path
import struct

import pytest

import grid_table as grid
from tools.compile_grid import compile_records, sweep


CATALOG = json.loads((Path(__file__).parents[2] / "vst3/classics.json").read_bytes())
TITLES = tuple(grid.LAYOUTS)


def fixture(key):
    spec = CATALOG[grid.STEREO.get(key, key)]
    layout = grid.layout_for(key)
    axes = tuple(zip(spec["maxima"], spec["strides"], spec["defaults"], strict=True))
    plan = grid.Grid(layout, axes)
    calls = [["create", {"render_id": spec["id"], "input_pair": [24, 32]}],
             *(["read", r, o, [0]*n] for r, o, n in layout.before), ["start"]]
    if key == "ampeg":
        calls.insert(-1, ["read", 13, 0, [0, 0, 0]])
    data = grid.header(key, calls) + b"".join(grid._AXIS.pack(*axis) for axis in axes)
    for group in layout.groups:
        cell = group.cell()
        initial = plan.index(group, plan.initial)
        data += b"".join(cell.pack(*([0 if n == initial else n+1] * (cell.size//4)))
                         for n in range(plan.size(group)))
    return calls, data


def load(key, calls, raw):
    return grid.load_table(raw, hashlib.sha256(raw).hexdigest(), key=key, startup=calls)


@pytest.mark.parametrize("key", TITLES)
def test_preset_and_retirement(key):
    spec = CATALOG[key]
    calls, raw = fixture(key)
    table = load(key, calls, raw)
    assert table.values == grid.Grid.padded(tuple(spec["defaults"]))
    assert table.plan(table.values) is None
    for target in ((True, *table.values[1:]), (-1, *table.values[1:]), table.values[:-1],
                   (spec["maxima"][0] + 1, *table.values[1:])):
        with pytest.raises(ValueError):
            table.plan(target)
    target = list(table.values)
    for i in [0, 1]:
        target[i] = 0 if target[i] else spec["maxima"][i]
    with pytest.raises(ValueError):
        table.plan(tuple(target))
    target[1] = table.values[1]
    edit = table.plan(tuple(target))
    assert edit.before == table.observations and edit.values != table.values
    with pytest.raises(RuntimeError):
        table.plan(tuple(target))
    with pytest.raises(ValueError):
        table.commit(edit, edit.after[:-1])
    with pytest.raises(RuntimeError):
        table.plan(tuple(target))


@pytest.mark.parametrize("key", TITLES)
def test_title_bound_exact_extent_and_cold_cells(key):
    calls, raw = fixture(key)
    for bad in (raw[:-1], raw + bytes(4), raw[:-4] + struct.pack("<I", 0x7f800000)):
        with pytest.raises(ValueError):
            load(key, calls, bad)
    with pytest.raises(ValueError):
        grid.load_table(raw, "0"*64, key=key, startup=calls)
    calls[0][1]["input_pair"] = [0, 32]
    with pytest.raises(ValueError):
        load(key, calls, grid.header(key, calls) + raw[grid._HEADER.size:])
    calls[0][1]["input_pair"] = [24, 32]
    row, offset = grid.LAYOUTS[key].groups[0].addresses()[0]
    span, = (c for c in calls if c[0] == "read" and c[1] == row and c[2] <= offset < c[2] + len(c[3]))
    span[3][offset-span[2]] = 42
    with pytest.raises(ValueError, match="cold"):
        load(key, calls, grid.header(key, calls) + raw[grid._HEADER.size:])


def test_compile_preserves_full_setters_and_rejects_reordered_writes():
    key = "maag"
    calls, raw = fixture(key)
    table = load(key, calls, raw)
    groups = tuple(g.indices for g in table.layout.groups)
    records = []
    for index, value in sweep(CATALOG[key], groups):
        target = list(table.values)
        target[index] = value
        edit = table.plan(tuple(target))
        if edit is None:
            continue
        service = [*(["read", *span] for span in edit.before), ["write", list(edit.words)],
                   *(["read", *span] for span in edit.after)]
        records.append((index, tuple(target), service))
        table.commit(edit, edit.after)
    assert compile_records(key, CATALOG[key], calls, records) == raw
    with pytest.raises(ValueError):
        compile_records(key, CATALOG[key], calls, records[:15])
    air = next(record for record in records if record[0] == 5)
    batch = air[2][1][1]
    batch[:] = batch[8:] + batch[:8]
    with pytest.raises(ValueError, match="transaction differs"):
        compile_records(key, CATALOG[key], calls, records)


def test_double_bank_keeps_companion_and_off_grid_factory_position():
    table = load("helios", *fixture("helios"))
    target = list(table.values)
    target[5] = 21 * 1024
    assert table.quantize(tuple(target))[5] == 21846
    target[5] = 32768
    level = table.plan(tuple(target))
    assert level.words[3] == 24 and level.words[37] == 25
    table.commit(level, level.after)
    target[0] = 2
    eq = table.plan(tuple(target))
    assert eq.words[3] == 30 and eq.words[37] == 31
    assert eq.words[41:46] == level.words[41:46]


def test_raw_distortion_and_volume_advance_independently():
    table = load("raw", *fixture("raw"))
    for index, value, tags in ((2, 0, (14, 15)), (0, 0, (6,)), (1, 0, ()),
                               (0, 32768, (12,)), (3, 0, (23, 24))):
        target = list(table.values)
        target[index] = value
        edit = table.plan(tuple(target))
        if index == 0:
            assert edit.words[39] == edit.words[94] == tags[0]
        elif index == 1:
            assert len(edit.words) == 4
        else:
            assert (edit.words[3], edit.words[15]) == (edit.words[11], edit.words[23]) == tags
        table.commit(edit, edit.after)


def test_restored_cell_pin_binds_both_cold_and_returned_values(monkeypatch):
    key = "raw"
    calls, raw = fixture(key)
    table = load(key, calls, raw)
    group = table.group(0)
    cell = group.cell()
    start = grid._HEADER.size + len(table.axes) * grid._AXIS.size + table.index(group, table.initial) * cell.size
    warm = struct.pack("<I", 17) + bytes(cell.size - 4)
    changed = raw[:start] + warm + raw[start+cell.size:]
    with pytest.raises(ValueError, match="cold"):
        load(key, calls, changed)
    pin = hashlib.sha256(bytes(cell.size) + warm).hexdigest()
    monkeypatch.setitem(grid._RESTORES, (2169, (0,)), pin)
    table = load(key, calls, changed)
    initial = table.initial
    drive = table.plan((0, *initial[1:]))
    table.commit(drive, drive.after)
    restore = table.plan(initial)
    assert restore.words[3] == 17
    calls[1][3][1] = 18
    with pytest.raises(ValueError, match="cold"):
        load(key, calls, grid.header(key, calls) + changed[grid._HEADER.size:])


def test_moog_resonance_uses_the_variant_bank():
    calls, raw = fixture("moog")
    with pytest.raises(ValueError):
        load("moogse", calls, raw)
    for key in ("moog", "moogse"):
        table = load(key, *fixture(key))
        target = list(table.values)
        target[1] = 0
        edit = table.plan(tuple(target))
        assert len(edit.words) == (68 if key == "moogse" else 4)
        assert edit.words[-3] == (6 << 24) + 44
        table.commit(edit, edit.after)
        target[2] = 0
        bank = table.plan(tuple(target))
        first = 27 if key == "moogse" else 21
        assert bank.words[3] == bank.words[15] == first
        if key == "moogse":
            assert bank.words[59] == edit.words[59] != 0
        assert bank.words[19] == bank.words[63] == first + 1


def test_moogxl_republishes_confirmed_output_and_both_rate_copies():
    table = load("moogxl", *fixture("moogxl"))
    target = list(table.values)
    target[8] = 0
    volume = table.plan(tuple(target))
    table.commit(volume, volume.after)
    target[7] = 1
    boost = table.plan(tuple(target))
    assert boost.words[8:] == volume.words
    table.commit(boost, boost.after)
    target[15] = 1
    rate = table.plan(tuple(target))
    assert rate.words[:8] == rate.words[8:]
    assert [(r, o) for r, o, data in rate.after] == [(6, 69), (6, 73)]


def test_realverb_triplet_and_cs1_unsequenced_modulation():
    table = load("realverb", *fixture("realverb"))
    edit = table.plan((0, *table.values[1:]))
    assert edit.words[3::15] == (397, 398, 399)
    table.commit(edit, edit.after)
    assert table.plan(table.initial).words[3] == 406

    table = load("cs1", *fixture("cs1"))
    edit = table.plan((*table.values[:3], 0, 0))
    assert len(edit.words) == 16
    table.commit(edit, edit.after)
    assert table.plan((0, *table.values[1:])).words[3] == 28


def test_cs1_delay_readouts_only_follow_modulation():
    from tools.build_virtual import check_change

    before = [0] * 54
    before[30:34] = [11531, 11777, 15506, 3276]
    after = before.copy()
    after[30:33] = [11530, 11776, 8192]
    check_change("cs1", before, after, 32, 8192)
    for i in (0, 30, 31, 33):
        altered = after.copy()
        altered[i] += 10
        with pytest.raises(ValueError, match="coupling"):
            check_change("cs1", before, altered, 32, 8192)


def test_ampeg_cabinet_sentinel_is_written_only_at_the_end_of_the_last_block():
    from native_carrier import blocks

    table = load("ampeg", *fixture("ampeg"))
    values = list(table.values)
    values[2] = 1
    edit = table.plan(tuple(values))
    commands = tuple(blocks(edit.words))
    assert len(edit.words) == 220 and len(commands) == 8
    assert commands[5][1] == (10 << 24) + 186 and len(commands[5]) == 31
    assert commands[5][-1] == 0xffffffff and edit.words.count(0xffffffff) == 1
    assert not any(row == 10 and offset <= 213 < offset + len(data)
                   for row, offset, data in (*edit.before, *edit.after))
    table.commit(edit, edit.after)
    values[9] = 1
    edit = table.plan(tuple(values))
    assert len(edit.words) == 4 and edit.words[1] == 13 << 24
    assert edit.after == ((13, 0, (edit.words[3],)),)
