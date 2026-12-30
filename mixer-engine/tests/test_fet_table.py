# SPDX-License-Identifier: GPL-2.0-only
"""FET bank tests using synthetic data, without emulator files or a device."""
import hashlib
import json
from pathlib import Path
import struct

import pytest

import fet_table as table
from tools.compile_fet import compile_records, grid, sweep


SPECS = json.loads((Path(__file__).parents[2] / "vst3/classics.json").read_bytes())


def fixture(key):
    spec = SPECS[key]
    spans = table._SE_SPANS if key == "1176se" else table._modern_spans(key)
    startup = [["create", {"render_id": spec["id"]}], ["start"]]
    startup.extend(["read", r, o, [1] * n] for r, o, n in spans)
    raw = table._HEADER.pack(table._MAGIC, key.encode(), table._startup_hash(startup), *spec["defaults"])
    for n, width in table._layout(key):
        raw += b"".join(struct.pack("<I", i+2) * width for i in range(n))
    return raw, startup


def load(key, raw, startup):
    return table.load_table(raw, hashlib.sha256(raw).hexdigest(), key=key, startup=startup)


def transactions(t, changes):
    for i, value in changes:
        target = list(t.values)
        target[i] = value
        edit = t.plan(tuple(target))
        if edit is None:
            continue
        assert edit.before == t.observations
        calls = [["read", *span] for span in edit.before] + [["write", edit.words]]
        calls.extend(["read", *span] for span in edit.after)
        t.commit(edit, edit.after)
        assert t.values == edit.values
        yield i, edit.values, calls


def samples(t):
    sequence = 12
    values = t.values
    for i, value in grid():
        target = list(values)
        target[i] = value
        target = t.quantize(tuple(target))
        if target != values:
            words, frames = table._modern_words(t._banks, i, target, {}, sequence)
            sequence += frames
            yield i, target, words
            values = target


@pytest.mark.parametrize("key", ("1176se", "reva", "ae", "reve"))
def test_sweep_rebuilds_every_cell_and_checks_transactions(key):
    raw, startup = fixture(key)
    spec = SPECS[key]
    records = list(transactions(load(key, raw, startup), sweep(key, spec)))
    data = () if key == "1176se" else samples(load(key, raw, startup))
    assert compile_records(key, spec, startup, records, data) == raw
    if key == "1176se":
        records[-1][2][-1][2] += 1
        with pytest.raises(ValueError, match="transaction differs"):
            compile_records(key, spec, startup, records)
    else:
        with pytest.raises(ValueError, match="incomplete"):
            compile_records(key, spec, startup, records)


@pytest.mark.parametrize("key", table._STEPS)
def test_admission_quantization_and_retirement(key):
    raw, startup = fixture(key)
    with pytest.raises(ValueError):
        table.load_table(raw, "0"*64, key=key, startup=startup)
    for malformed in (raw[:-4], raw[:-4] + struct.pack("<I", 0x7f800000)):
        with pytest.raises(ValueError):
            load(key, malformed, startup)
    with pytest.raises(ValueError):
        load(key, raw, startup[:-1])
    with pytest.raises(ValueError):
        load("ae" if key == "reva" else "reva", raw, startup)
    with pytest.raises(ValueError):
        load("unknown", raw, startup)
    t = load(key, raw, startup)
    initial = tuple(SPECS[key]["defaults"])
    assert t.values == initial
    step = table._STEPS[key][0]
    assert t.plan((round(initial[0]/step) * step, *initial[1:])) is None
    for bad in [(0,), (False, *initial[1:]), (32769, *initial[1:]), (*initial[:4], 11)]:
        with pytest.raises(ValueError):
            t.quantize(bad)
    with pytest.raises(ValueError):
        t.plan((0, 0, *initial[2:]))
    edit = t.plan((step//2, *initial[1:]))
    assert edit.values[0] == step
    with pytest.raises(RuntimeError):
        t.plan(initial)
    with pytest.raises(ValueError):
        t.commit(edit, edit.after[:-1])
    assert t.values == initial
    with pytest.raises(RuntimeError):
        t.plan(initial)


def test_se_sequence_and_subset_reads():
    t = load("1176se", *fixture("1176se"))
    changes = [(2, 0), (3, 0), (4, 4), (0, 0)]
    attack, release, ratio, gain = [calls for _, _, calls in transactions(t, changes)]
    assert attack[-1][1:3] == [6, 51]
    assert release[-1][1:3] == [6, 50]
    assert [span[2] for span in ratio[-6:]] == [12, 17, 20, 36, 50, 54]
    assert ratio[-6][3][0] == 14 and ratio[-4][3][0] == 15
    assert gain[-4][3][0] == 20


@pytest.mark.parametrize("key", ("ae", "reva", "reve"))
def test_double_frames_are_ordered_and_only_last_is_observed(key):
    t = load(key, *fixture(key))
    for index, seq in [(2, 12), (3, 18), (4, 24)]:
        values = list(t.values)
        values[index] = 0
        edit = t.plan(tuple(values))
        words = edit.words
        assert words[3] == seq
        if index != 4:
            half = len(words) // 2
            assert words[half-1] == seq
            assert words[half+3] == words[-1] == seq + 1
            assert words[4:half-1] == words[half+4:-1]
        assert edit.after[1][2][0] == edit.after[6][2][0] == words[-1]
        t.commit(edit, edit.after)


@pytest.mark.parametrize("key, width", (("reva", 7), ("ae", 7), ("reve", 9)))
def test_mapped_readback_width_and_retirement(key, width):
    t = load(key, *fixture(key))
    edit = t.plan((0, *t.values[1:]))
    for spans in (edit.before, edit.after):
        words, = (words for r, o, words in spans if (r, o) == (6, 153))
        assert len(words) == width
    changed = tuple((r, o, (*words[:-1], words[-1] ^ 1) if (r, o) == (6, 153) else words)
                    for r, o, words in edit.after)
    with pytest.raises(ValueError, match="retired"):
        t.commit(edit, changed)
    with pytest.raises(RuntimeError, match="retired"):
        t.plan(t.values)
