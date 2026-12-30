# SPDX-License-Identifier: GPL-2.0-only
"""Capture mono 88RS coefficient banks offline, then replay complete transactions."""
from itertools import product
import json
from math import prod
from pathlib import Path
import random
import struct
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import neve_table as table
from tools.compile_classic import _readback, build_controls, v


ORDINALS = {
    "neve88legacy": (16, 20, 23, 26, 15, *range(15), 30, 31, 32, 33, 34, 35, 36, 37,
                     17, 18, 19, 21, 22, 24, 25, 27, 28, 29),
    "neve88": (37, 34, 31, 27, 26, *range(9, 24), 7, 8, 5, 6, 24, 41, 3, 43,
               38, 39, 40, 35, 36, 32, 33, 28, 29, 30, 42),
}


def sweep(key):
    """Independent full-transaction stress test, shared by Virtual and Mic."""
    initial = table.defaults(key)
    grid = tuple(table.grid(key))
    for i, x in enumerate(initial):
        yield i, 0 if x else grid[i][-1]
    yield from enumerate(initial)
    rng = random.Random(2190)
    for _ in range(160):
        i = rng.randrange(len(initial))
        yield i, rng.choice(grid[i])
    yield from enumerate(initial)


def capture(key, provider, state, driver, tx, confirm, *, switch_row=22):
    def positions():
        return tuple(round(state.get_value(f"{provider.slot}/parameters/{i}/NormalizedValue") * top)
                     for i, top in enumerate(provider.maxima))

    ids = ORDINALS[key]
    before = initial = positions()
    if tuple(initial[i] for i in ids) != table.defaults(key):
        raise ValueError("unexpected cold 88RS preset")
    if key == "neve88" and driver.memory.get((switch_row, 0)) != 32:
        raise ValueError("unexpected cold 88RS switch")
    for index, raw in sweep(key):
        ordinal = ids[index]
        if before[ordinal] == raw:
            continue
        driver.calls.clear()
        field = f"parameters/{ordinal}/NormalizedValue"
        confirm(tx.control(provider.slot, field, raw / provider.maxima[ordinal]))
        after = positions()
        v.check_change(key, before, after, ordinal, raw)
        yield index, tuple(after[j] for j in ids), driver.calls.copy()
        before = after
    if before != initial:
        raise ValueError("88RS preset did not restore")


def _visible(observations, switch):
    # The mapper skips row headers and all-ones sentinels. Check the
    # supplemental words against the actual startup / WRITE batches too.
    refs = {(r, o+j): w for r, o, data in observations for j, w in enumerate(data)
            if (r, o+j) != switch and w != 0xffffffff}
    return table._observe(refs, table._read_spans(refs))


def verify_records(key, replay, startup, records):
    from native_chain_composer import _shadow

    memory = _shadow(startup[0][1]["commands"])
    records = iter(records)
    switch = (22 + replay._delta, 0)
    for index, value in sweep(key):
        if replay.values[index] == value:
            continue
        target = list(replay.values)
        target[index] = value
        record = next(records, None)
        if record is None or record[0] != index or tuple(record[1]) != tuple(target):
            raise ValueError("missing or reordered 88RS edit")
        calls = record[2]
        split, = (i for i, call in enumerate(calls) if call[0] == "write")
        words = tuple(calls[split][1])
        edit = replay.plan(tuple(target))
        if edit.words != words:
            raise ValueError(f"{key} mapper transaction differs at {index}")

        def checked(expected, observed):
            actual = table._observe(memory, ((r, o, len(d)) for r, o, d in expected))
            if actual != expected or _visible(expected, switch) != _readback(observed):
                raise ValueError(f"{key} mapper transaction readback differs at {index}")
            return actual

        checked(edit.before, calls[:split])
        memory.update(_shadow(words))
        replay.commit(edit, checked(edit.after, calls[split+1:]))
    if next(records, None) is not None:
        raise ValueError("extra 88RS edit")


def _combinations(key):
    grid = tuple(table.grid(key))
    initial = table.defaults(key)
    for axes, _ in table._layout(key):
        if axes in [a[:-1] for a in table._BANDS]:
            continue  # Covered by the full band product.
        for cell in product(*(grid[i] for i in axes)):
            yield from zip(axes, cell)
        for i in axes:
            yield i, initial[i]
    rng = random.Random(1376)
    for _ in range(600):
        i = rng.randrange(len(grid))
        yield i, rng.choice(grid[i])
    yield from enumerate(initial)


def samples(key, provider):
    """Run each native setter once. No undo or commit passes in this sweep."""
    cap = provider.cap
    ids = ORDINALS[key]
    current = list(table.defaults(key))
    initial = tuple(cap.read_values())
    if tuple(initial[i] for i in ids) != tuple(current):
        raise ValueError("unexpected mapper defaults")
    for index, value in _combinations(key):
        if current[index] == value:
            continue
        start = len(cap.events)
        actual, _ = cap.set_control(ids[index], value)
        if actual != value:
            raise ValueError("clamped 88RS setter")
        current[index] = value
        yield index, tuple(current), cap.events[start:]
    if tuple(cap.read_values()) != initial:
        raise ValueError("unrestored 88RS preset")


def compile_records(key, startup, records):
    recipe = startup[0][1]
    codec = v.carrier.CacheWrites(recipe["private_rows"][6:], base_row=6)
    sizes = tuple(map(len, table.grid(key)))
    strides = table.strides(key)
    memory = {(r, o+i): word for call in startup if call[0] == "read"
              for _, r, o, data in (call,) for i, word in enumerate(data)}
    if key == "neve88":
        memory[22, 0] = 32
    layout = [(axes, refs, [None] * prod(sizes[i] for i in axes)) for axes, refs in table._layout(key)]
    # A packed replay file keeps the many original EQ combinations out of RAM.
    with tempfile.TemporaryFile() as trajectory:
        previous = table.defaults(key)
        for index, values, events in records:
            words = codec.encode(events)
            if [i for i, x in enumerate(previous) if x != values[i]] != [index]:
                raise ValueError("unexpected 88RS coupling")
            for block in v.carrier.blocks(words):
                r, o = divmod(block[1], 1 << 24)
                for j, word in enumerate(block[3:]):
                    memory[r, o+j] = word
            positions = [table._position(x, step) for x, step in zip(values, strides)]
            for axes, refs, bank in layout:
                if index not in axes:
                    continue
                cell = table._index(axes, sizes, positions)
                data = tuple(memory[ref] for ref in refs)
                if bank[cell] not in (None, data):
                    raise ValueError(f"history-dependent 88RS coefficients at {index} in {axes}")
                bank[cell] = data
            trajectory.write(struct.pack(f"<3I{len(words)}I", index, values[index], len(words), *words))
            previous = tuple(values)
        raw = bytearray(table._HEADER.pack(table._MAGIC, key.encode(), table._startup_hash(startup)))
        for axes, refs, bank in layout:
            if None in bank:
                raise ValueError(f"incomplete 88RS sweep at {axes}")
            cell = struct.Struct(f"<{len(refs)}I")
            raw.extend(b"".join(cell.pack(*row) for row in bank))
        raw = bytes(raw)
        replay = table.load_table(raw, v.digest(raw), key=key, startup=startup)
        trajectory.seek(0)
        while header := trajectory.read(12):
            index, value, count = struct.unpack("<3I", header)
            words = struct.unpack(f"<{count}I", trajectory.read(count*4))
            target = list(replay.values)
            target[index] = value
            marker = replay._next
            edit = replay.plan(tuple(target))
            if edit is None or edit.words != words:
                raise ValueError(f"unexpected {key} setter at {index}, position {value}")
            replay.commit(edit, edit.after)
            # Direct capture omits the provider's restore and accept passes.
            replay._next = marker + (replay._next-marker)//3
        if replay.values != table.defaults(key):
            raise ValueError("incomplete 88RS preset restore")
        return raw


def compile_data(key, path, module_store, dsp, startup):
    spec = json.loads((v.ROOT / "vst3/classics.json").read_bytes())[key]
    entry = v.checked_entry(json.loads((module_store / "manifest.json").read_bytes()), key, spec)
    provider = v.check_inputs(path, entry, module_store, dsp)
    state, driver, tx, confirm = v.offline_session(provider, spec["id"], v.Rehearsal)
    ids = ORDINALS[key]
    maxima = tuple(provider.maxima[i] for i in ids)
    if (v.encoded(driver.calls) != startup or tuple(spec["ordinals"]) != ids
            or maxima != table.maxima(key) or tuple(spec["maxima"]) != maxima
            or tuple(spec["defaults"]) != table.defaults(key) or tuple(spec["strides"]) != table.strides(key)):
        raise ValueError("unexpected 88RS startup or class")
    calls = json.loads(startup)
    records = list(capture(key, provider, state, driver, tx, confirm))
    # Restart the emulator at the exact powered preset for the direct sweep.
    provider.reset()
    provider._ensure()
    raw = compile_records(key, calls, samples(key, provider))
    replay = table.load_table(raw, v.digest(raw), key=key, startup=calls)
    verify_records(key, replay, calls, records)
    confirm(tx.unload(v.VIRTUAL_SLOT))
    return raw


if __name__ == "__main__":
    build_controls(v.arguments(__doc__, tuple(ORDINALS), "plan"), compile_data)
