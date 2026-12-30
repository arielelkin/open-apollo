"""Private-data-free BX 20 calibration, table and exact replay tests."""
import hashlib
import struct

import pytest

import bx20_table as table
from tools.compile_bx20 import ORDINALS, compile_records, sweep


def load():
    startup = [["create", {"render_id": 2181}], ["start"]]
    startup.extend(["read", r, o, [1] * n] for r, o, n in table._SPANS)
    raw = table._HEADER.pack(table._MAGIC, table._startup_hash(startup))
    for n, width in table._LAYOUT:
        raw += b"".join(struct.pack("<I", i+2) * width for i in range(n))
    t = table.load_table(raw, hashlib.sha256(raw).hexdigest(), key="bx20", startup=startup)
    return t, startup, raw


def test_bx20_two_step_calibration_only_once():
    t, _, _ = load()
    with pytest.raises(RuntimeError):
        t.plan(table._INITIAL)
    with pytest.raises(RuntimeError):
        next(t.calibration(wet=True))
    for wet in (False, True):
        for step, edit in enumerate(t.calibration(wet=wet), int(wet) * 2):
            assert edit.before == t.observations
            assert edit.values == table._INITIAL
            assert edit.words[3] == edit.words[-1] == 23 + 3 * step
            assert edit.words[-3] == (33 << 24) + 633954
            with pytest.raises(RuntimeError):
                t.plan(table._INITIAL)
            t.commit(edit, edit.after)
    with pytest.raises(RuntimeError):
        next(t.calibration(wet=False))
    assert t.plan(table._INITIAL) is None
    with pytest.raises(ValueError):
        t.plan((1, 0, *table._INITIAL[2:]))
    edit = t.plan((0, 512, *table._INITIAL[2:]))
    assert edit.values[1] == 1024 and edit.words[-1] == 35
    t.commit(edit, edit.after)
    assert t.values == edit.values


def test_bx20_bad_readback_cannot_resume():
    t, _, _ = load()
    moves = t.calibration(wet=False)
    edit = next(moves)
    with pytest.raises(ValueError):
        t.commit(edit, edit.after[:-1])
    with pytest.raises(RuntimeError):
        next(moves)
    with pytest.raises(RuntimeError):
        next(t.calibration(wet=False))


def test_bx20_rebuild_all_cells_and_mixed_history():
    t, startup, raw = load()
    records = []

    def record(i, edit):
        calls = [["read", *span] for span in edit.before] + [["write", edit.words]]
        calls.extend(["read", *span] for span in edit.after)
        records.append((i, edit.values, calls))
        t.commit(edit, edit.after)

    moves = sweep()
    for wet in (False, True):
        for edit in t.calibration(wet=wet):
            record(next(moves)[0], edit)
    for i, value in moves:
        target = list(t.values)
        target[ORDINALS.index(i)] = value
        edit = t.plan(tuple(target))
        if edit is not None:
            record(i, edit)
    assert compile_records(startup, records) == raw
    records[-1][2][-1][2] += 1
    with pytest.raises(ValueError, match="transaction differs"):
        compile_records(startup, records)


@pytest.mark.parametrize("bad", [(1,), (1, 0, -1, 0, 0), (False, 0, 1, 2, 0), (1, 0, 0, 32769, 0)])
def test_bx20_quantization_rejects_non_positions(bad):
    with pytest.raises(ValueError):
        table.quantize(bad)
