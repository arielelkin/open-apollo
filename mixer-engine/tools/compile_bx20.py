# SPDX-License-Identifier: GPL-2.0-only
"""Capture the BX 20 calibration transitions and control grids offline."""
import json
from pathlib import Path
import random
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.compile_classic import v, build_controls

ORDINALS = (3, 4, 5, 8, 9)


def sweep():
    yield from ((7, 0), (6, 0), (6, 16384), (7, 1))
    yield 3, 1
    yield 3, 0
    for bass in range(33):
        yield 4, 1024 * bass
        for treble in range(33):
            yield 5, 1024 * treble
    for i in (8, 9):
        for cell in range(513):
            yield i, 64 * cell
    rng = random.Random(2181)
    for _ in range(350):
        i = rng.choice(ORDINALS)
        step = 1024 if i in (4, 5) else 64
        yield i, rng.randrange(2) if i == 3 else step * rng.randrange(32768 // step + 1)
    for n in range(32):
        for j, i in enumerate(ORDINALS):
            yield i, (1 if i == 3 else 32768) if (n ^ (n >> 1)) & (1 << j) else 0


def learn(key, path, module_store, dsp, startup):
    spec = json.loads((v.ROOT / "vst3/classics.json").read_bytes())[key]
    entry = v.checked_entry(json.loads((module_store / "manifest.json").read_bytes()), key, spec)
    provider = v.check_inputs(path, entry, module_store, dsp)
    state, driver, tx, confirm = v.offline_session(provider, spec["id"], v.Rehearsal)
    if v.encoded(driver.calls) != startup:
        raise ValueError("cold startup differs from approved transcript")

    def position(i):
        value = state.get_value(f"{v.VIRTUAL_SLOT}/parameters/{i}/NormalizedValue")
        return round(value * provider.maxima[i])

    if (tuple(spec["ordinals"]) != ORDINALS or [position(i) for i in ORDINALS] != spec["defaults"]
            or (position(7), position(6)) != (1, 16384)):
        raise ValueError("unexpected BX 20 default positions")
    records = []
    for i, raw in sweep():
        if position(i) == raw:
            continue
        before = [position(j) for j in range(len(provider.maxima))]
        driver.calls.clear()
        confirm(tx.control(v.VIRTUAL_SLOT, f"parameters/{i}/NormalizedValue", raw / provider.maxima[i]))
        after = [position(j) for j in range(len(provider.maxima))]
        v.check_change(key, before, after, i, raw)
        records.append((i, tuple(after[j] for j in ORDINALS), driver.calls.copy()))
    confirm(tx.unload(v.VIRTUAL_SLOT))
    return spec, records


def compile_records(startup, records, *, key="bx20"):
    import struct
    import bx20_table as table
    from tools.compile_classic import _readback

    layout = table._STEREO_LAYOUT if key == "bx20st" else table._LAYOUT
    banks = [[None] * n for n, _ in layout]
    magic = table._STEREO_MAGIC if key == "bx20st" else table._MAGIC
    raw = table._HEADER.pack(magic, table._startup_hash(startup))
    trajectory = []
    for n, (i, values, calls) in enumerate(records):
        split, = (p for p, call in enumerate(calls) if call[0] == "write")
        words = tuple(calls[split][1])
        trajectory.append(table.Edit(tuple(values), words, _readback(calls[:split]), _readback(calls[split+1:])))
        data = tuple(w for block in v.carrier.blocks(words) for w in block[3:])
        if n < 4:
            if i != (7, 6, 6, 7)[n]:
                raise ValueError("unexpected BX 20 calibration order")
            banks[0][n] = data[2:6]
        elif i == 3:
            banks[1][values[0]] = data
        elif i in (4, 5):
            bass, treble = values[1] // 1024, values[2] // 1024
            banks[i-2][bass if i == 4 else treble] = data[:1]
            banks[4][33 * bass + treble] = data[3:-2]
        elif i in (8, 9):
            banks[i-3][values[i-5] // 64] = data
        elif i == 13 and key == "bx20st":
            banks[7][values[5]] = data[2:6] + data[10:14]
        else:
            raise ValueError("unexpected BX 20 control")
    for (_, width), bank in zip(layout, banks):
        if any(cell is None or len(cell) != width for cell in bank):
            raise ValueError("incomplete BX 20 sweep")
        raw += b"".join(struct.pack(f"<{width}I", *cell) for cell in bank)
    replay = table.load_table(raw, v.digest(raw), key=key, startup=startup)

    def verify(n, edit):
        expected = trajectory[n]
        if edit != expected:
            raise ValueError(f"BX 20 transaction differs at step {n}, positions {expected.values}")
        replay.commit(edit, expected.after)

    for wet in (False, True):
        for n, edit in enumerate(replay.calibration(wet=wet), 2 if wet else 0):
            verify(n, edit)
    for n, expected in enumerate(trajectory[4:], 4):
        verify(n, replay.plan(expected.values))
    return raw


def compile_data(key, path, module_store, dsp, startup):
    _, records = learn(key, path, module_store, dsp, startup)
    return compile_records(json.loads(startup), records)


if __name__ == "__main__":
    build_controls(v.arguments(__doc__, ("bx20",), "plan"), compile_data)
