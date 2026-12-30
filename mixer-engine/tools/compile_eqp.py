# SPDX-License-Identifier: GPL-2.0-only
"""Capture the coupled EQP-1A Legacy grid offline and replay all edits."""
import json
from pathlib import Path
import random
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.compile_classic import v, build_controls, _readback
import eqp_table as table


ORDINALS = (0, 2, 4)
_DEFAULTS = (0, 0, 3, 0, 0, 1, 0, 1, 1, 1)


def sweep():
    # Keep one setter per transition, reversing direction at each edge.
    for freq in range(4):
        for j in range(33):
            low = 32 - j if freq % 2 else j
            yield 2, freq
            yield 0, low * 1024
            for k in range(33):
                high = 32 - k if low % 2 else k
                yield 4, high * 1024
    rng = random.Random(2067)
    for _ in range(192):
        ordinal = rng.choice((0, 2, 4))
        yield ordinal, rng.randrange(4) if ordinal == 2 else 1024 * rng.randrange(33)
    yield 0, 0
    yield 2, 3
    yield 4, 0


def capture(provider, state, driver, tx, confirm):
    def positions():
        return tuple(round(state.get_value(f"{provider.slot}/parameters/{i}/NormalizedValue") * top)
                     for i, top in enumerate(provider.maxima))

    before = positions()
    if before != _DEFAULTS:
        raise ValueError("unexpected EQP preset")
    for ordinal, raw in sweep():
        if before[ordinal] == raw:
            continue
        driver.calls.clear()
        field = f"parameters/{ordinal}/NormalizedValue"
        confirm(tx.control(provider.slot, field, raw / provider.maxima[ordinal]))
        after = positions()
        v.check_change("eqp", before, after, ordinal, raw)
        yield tuple(after[j] for j in ORDINALS) + (0, 0), driver.calls.copy()
        before = after


def compile_records(startup, records, *, key="eqp"):
    cells = [None] * table._COUNT
    trajectory = []
    for values, calls in records:
        split, = (p for p, call in enumerate(calls) if call[0] == "write")
        words = tuple(calls[split][1])
        trajectory.append(table.Edit(values, words, _readback(calls[:split]), _readback(calls[split+1:])))
        if table.quantize(values) != values:
            raise ValueError("off-grid EQP position")
        _, block, _ = v.carrier.blocks(words)
        index = table._index(values)
        cell = tuple(block[4:])
        if len(cell) != 16 or cells[index] not in (None, cell):
            raise ValueError("unexpected or history-dependent EQP response")
        cells[index] = cell
    if None in cells or trajectory[-1].values != table._INITIAL:
        raise ValueError("incomplete EQP sweep or missing restore")
    raw = table._HEADER.pack(table._MAGIC, table._startup_hash(startup))
    raw += b"".join(table._CELL.pack(*cell) for cell in cells)
    replay = table.load_table(raw, v.digest(raw), key=key, startup=startup)
    for n, expected in enumerate(trajectory, 1):
        edit = replay.plan(expected.values)
        if edit != expected:
            raise ValueError(f"EQP transaction differs at step {n}, positions {expected.values}")
        replay.commit(edit, expected.after)
    return raw


def compile_data(key, path, module_store, dsp, startup):
    spec = json.loads((v.ROOT / "vst3/classics.json").read_bytes())[key]
    entry = v.checked_entry(json.loads((module_store / "manifest.json").read_bytes()), key, spec)
    provider = v.check_inputs(path, entry, module_store, dsp)
    state, driver, tx, confirm = v.offline_session(provider, spec["id"], v.Rehearsal)
    if (v.encoded(driver.calls) != startup or tuple(spec["ordinals"]) != ORDINALS
            or spec["maxima"] != [32768, 3, 32768] or spec["defaults"] != [0, 3, 0]
            or [provider.maxima[i] for i in ORDINALS] != spec["maxima"]):
        raise ValueError("unexpected EQP startup or class")
    raw = compile_records(json.loads(startup), capture(provider, state, driver, tx, confirm))
    confirm(tx.unload(v.VIRTUAL_SLOT))
    return raw


if __name__ == "__main__":
    build_controls(v.arguments(__doc__, ("eqp",), "plan"), compile_data)
