# SPDX-License-Identifier: GPL-2.0-only
"""Capture both mono 88RS EQ banks offline, then replay complete transactions."""
import json
from pathlib import Path
import random
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.compile_classic import _readback, build_controls, v


ORDINALS = {"neve88legacy": (16, 20, 23, 26, 15), "neve88": (37, 34, 31, 27, 26)}


def sweep():
    for i in range(4):
        for x in range(0, 32769, 256):
            yield i, x
        yield i, 16384
    for n in range(32):
        bits = n ^ (n >> 1)
        for i in range(5):
            yield i, (1 if i == 4 else 32768) if bits >> i & 1 else 0
    rng = random.Random(2080)
    for _ in range(128):
        i = rng.randrange(5)
        yield i, rng.randrange(2) if i == 4 else rng.randrange(129) * 256
    for i, raw in enumerate((16384, 16384, 16384, 16384, 0)):
        yield i, raw


def capture(key, provider, state, driver, tx, confirm, *, switch_row=22):
    def positions():
        return tuple(round(state.get_value(f"{provider.slot}/parameters/{i}/NormalizedValue") * top)
                     for i, top in enumerate(provider.maxima))

    ids = ORDINALS[key]
    before = positions()
    initial = before
    if key == "neve88" and driver.memory.get((switch_row, 0)) != 32:
        raise ValueError("unexpected cold 88RS EQ switch")
    for index, raw in sweep():
        ordinal = ids[index]
        if before[ordinal] == raw:
            continue
        driver.calls.clear()
        field = f"parameters/{ordinal}/NormalizedValue"
        confirm(tx.control(provider.slot, field, raw / provider.maxima[ordinal]))
        after = positions()
        v.check_change(key, before, after, ordinal, raw)
        if key == "neve88" and driver.memory.get((switch_row, 0)) != 32 + after[ids[4]]:
            raise ValueError("88RS switch differs from the accepted position")
        yield index, tuple(after[j] for j in ids), driver.calls.copy()
        before = after
    if before != initial:
        raise ValueError("88RS preset did not restore")


def verify_input_records(key, table, physical, records):
    """Match an independent, parameter-enabled Mic strip sweep, in wire order."""
    from native_chain_composer import _shadow

    memory = _shadow(physical[0][1]["commands"])
    records = iter(records)
    for index, value in sweep():
        if table.values[index] == value:
            continue
        target = list(table.values)
        target[index] = value
        record = next(records, None)
        if record is None or record[0] != index or tuple(record[1]) != tuple(target):
            raise ValueError("missing or reordered physical 88RS edit")
        calls = record[2]
        split, = (i for i, call in enumerate(calls) if call[0] == "write")
        words = tuple(calls[split][1])
        before, after = _readback(calls[:split]), _readback(calls[split+1:])
        if key == "neve88":
            # The mapper excludes word zero. Compare its actual initialized
            # and updated values too, from the independently recorded batches.
            before += ((26, 0, (memory[26, 0],)),)
            memory.update(_shadow(words))
            if index == 4:
                after += ((26, 0, (memory[26, 0],)),)
        edit = table.plan(tuple(target))
        if (edit.before, edit.words, edit.after) != (before, words, after):
            raise ValueError("physical 88RS mapper transaction differs from the bank")
        table.commit(edit, after)
    if next(records, None) is not None:
        raise ValueError("extra physical 88RS edit")


def compile_records(key, startup, records):
    import neve_table as table

    banks = [[None] * 129 for _ in range(4)]
    raw = table._HEADER.pack(table._MAGIC, key.encode(), table._startup_hash(startup))
    trajectory = []
    previous = table._INITIAL
    for index, values, calls in records:
        values = tuple(values)
        if (table.quantize(values) != values
                or [i for i in range(5) if previous[i] != values[i]] != [index]):
            raise ValueError("unexpected 88RS position or coupling")
        split, = (i for i, call in enumerate(calls) if call[0] == "write")
        words = tuple(calls[split][1])
        before, after = _readback(calls[:split]), _readback(calls[split+1:])
        if key == "neve88":
            # The live owner must also verify this private switch word.
            # Keep those supplemental reads distinct from mapper evidence.
            before += ((22, 0, (32 + previous[4],)),)
            if index == 4:
                after += ((22, 0, (32 + values[4],)),)
        trajectory.append(table.Edit(values, words, before, after))
        previous = values
        if index < 4:
            payload = {block[1]: tuple(block[3:]) for block in v.carrier.blocks(words)}
            data = tuple(w for r, o, _ in table._gain(key, index) for w in payload[(r << 24) | o])
            position = values[index] // 256
            if banks[index][position] not in (None, data):
                raise ValueError("history-dependent 88RS coefficients")
            banks[index][position] = data
    if previous != table._INITIAL or not any(edit.values[4] for edit in trajectory):
        raise ValueError("missing 88RS switch or preset restore")
    for width, bank in zip(table._widths(key), banks):
        if any(cell is None or len(cell) != width for cell in bank):
            raise ValueError("incomplete 88RS sweep")
        raw += b"".join(struct.pack(f"<{width}I", *cell) for cell in bank)
    replay = table.load_table(raw, v.digest(raw), key=key, startup=startup)
    for n, expected in enumerate(trajectory, 1):
        edit = replay.plan(expected.values)
        if edit != expected:
            raise ValueError(f"{key} transaction differs at step {n}, positions {expected.values}")
        replay.commit(edit, expected.after)
    return raw


def compile_data(key, path, module_store, dsp, startup):
    import neve_table as table

    spec = json.loads((v.ROOT / "vst3/classics.json").read_bytes())[key]
    entry = v.checked_entry(json.loads((module_store / "manifest.json").read_bytes()), key, spec)
    provider = v.check_inputs(path, entry, module_store, dsp)
    state, driver, tx, confirm = v.offline_session(provider, spec["id"], v.Rehearsal)
    ids = ORDINALS[key]
    maxima = tuple(provider.maxima[i] for i in ids)
    defaults = tuple(round(state.get_value(f"{provider.slot}/parameters/{i}/NormalizedValue") * top)
                     for i, top in zip(ids, maxima))
    if (v.encoded(driver.calls) != startup or tuple(spec["ordinals"]) != ids
            or maxima != table._MAXIMA or defaults != table._INITIAL
            or tuple(spec["maxima"]) != maxima or tuple(spec["defaults"]) != defaults):
        raise ValueError("unexpected 88RS startup or class")
    raw = compile_records(key, json.loads(startup), capture(key, provider, state, driver, tx, confirm))
    confirm(tx.unload(v.VIRTUAL_SLOT))
    return raw


if __name__ == "__main__":
    build_controls(v.arguments(__doc__, tuple(ORDINALS), "plan"), compile_data)
