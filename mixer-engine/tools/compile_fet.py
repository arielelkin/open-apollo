# SPDX-License-Identifier: GPL-2.0-only
"""Capture FET control data offline and replay complete ordered transactions."""
import hashlib
import json
from pathlib import Path
import random
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.compile_classic import v, build_controls, _readback
import fet_table as table


def sweep(key, spec):
    initial = spec["defaults"]
    ratios = range(spec["maxima"][4] + 1)
    if key == "1176se":
        for ratio in ratios:
            yield 4, ratio
            for i in range(0 if ratio == 0 else 2, 4):
                for cell in range(513):
                    yield i, cell * 64
                yield i, initial[i]
    # Exercise mixed edits plus the 16 corners at every ratio. For Rev A
    # and AE this entire owner history is independent of the bank capture.
    rng = random.Random(2070)
    for _ in range(350):
        i = rng.randrange(5)
        step = table._STEPS[key][i]
        yield i, rng.choice(ratios) if i == 4 else rng.randrange(32768 // step + 1) * step
    for ratio in ratios:
        yield 4, ratio
        for n in range(16):
            for i in range(4):
                yield i, 32768 if (n ^ (n >> 1)) & (1 << i) else 0


def learn(key, path, module_store, dsp, startup):
    spec = json.loads((v.ROOT / "vst3/classics.json").read_bytes())[key]
    entry = v.checked_entry(json.loads((module_store / "manifest.json").read_bytes()), key, spec)
    provider = v.check_inputs(path, entry, module_store, dsp)
    state, driver, tx, confirm = v.offline_session(provider, spec["id"], v.Rehearsal)
    if v.encoded(driver.calls) != startup:
        raise ValueError("cold startup differs from approved transcript")

    def positions():
        return [round(state.get_value(f"{v.VIRTUAL_SLOT}/parameters/{i}/NormalizedValue") * top)
                for i, top in enumerate(provider.maxima)]

    before = positions()
    if (spec["ordinals"] != list(range(5)) or before[:5] != spec["defaults"]
            or list(provider.maxima[:5]) != spec["maxima"]):
        raise ValueError("unexpected FET default positions")
    for i, raw in sweep(key, spec):
        raw = table._position(raw, spec["defaults"][i], table._STEPS[key][i])
        if before[i] == raw:
            continue
        driver.calls.clear()
        confirm(tx.control(v.VIRTUAL_SLOT, f"parameters/{i}/NormalizedValue", raw / provider.maxima[i]))
        after = positions()
        v.check_change(key, before, after, i, raw)
        yield i, tuple(after[:5]), driver.calls.copy()
        before = after
    confirm(tx.unload(v.VIRTUAL_SLOT))


def _word_digest(words):
    return hashlib.sha256(struct.pack(f"<{len(words)}I", *words)).digest()


def compile_records(key, spec, startup, records, samples=()):
    layout = table._layout(key)
    banks = [[None] * n for n, _ in layout]
    raw = table._HEADER.pack(table._MAGIC, key.encode(), table._startup_hash(startup), *spec["defaults"])
    checks = []
    for i, values, words in samples:
        checks.append((i, tuple(values), _word_digest(words)))
        # Repeated frame data must match. Replay below checks the entire
        # ordered batch, including both counters and every duplicate write.
        data = {(b[1] >> 24, (b[1] & 0xffffff) + j): w
                for b in v.carrier.blocks(words) for j, w in enumerate(b[3:])}
        for bank, (cell, offsets) in zip(banks, table._modern_cells(values)):
            payload = tuple(data[o] for o in offsets)
            if bank[cell] not in (None, payload):
                raise ValueError(f"{key} inconsistent coefficients at {values}")
            bank[cell] = payload

    trajectory = []
    for i, values, calls in records:
        split, = (p for p, call in enumerate(calls) if call[0] == "write")
        words = tuple(calls[split][1])
        trajectory.append(table.Edit(tuple(values), words, _readback(calls[:split]), _readback(calls[split+1:])))
        if key != "1176se":
            continue
        data = {(b[1] & 0xffffff) + j: w for b in v.carrier.blocks(words) for j, w in enumerate(b[3:])}
        ratio = values[4]
        if i < 2:
            banks[i][table._cell(values[i])] = (data[13+i],)
        elif i < 4:
            banks[i][ratio * 513 + table._cell(values[i])] = (data[53-i],)
        else:
            banks[4][ratio] = tuple(data[o] for o in range(21, 46))

    for (_, width), bank in zip(layout, banks):
        if any(cell is None or len(cell) != width for cell in bank):
            raise ValueError(f"{key} incomplete control sweep")
        raw += b"".join(struct.pack(f"<{width}I", *cell) for cell in bank)
    # Direct emulator setters consume one sequence per frame. Full owner
    # transactions also prepare a restore and reapply, advancing three times.
    sequence = 12
    for n, (index, values, digest) in enumerate(checks, 1):
        words, frames = table._modern_words(banks, index, values, {}, sequence)
        if _word_digest(words) != digest:
            raise ValueError(f"{key} grid differs at step {n}, positions {values}")
        sequence += frames
    if not trajectory:
        raise ValueError("missing independent FET transactions")
    replay = table.load_table(raw, v.digest(raw), key=key, startup=startup)
    for n, expected in enumerate(trajectory, 1):
        edit = replay.plan(expected.values)
        if edit != expected:
            raise ValueError(f"{key} transaction differs at step {n}, positions {expected.values}")
        replay.commit(edit, expected.after)
    return raw


def grid():
    # Input and Output share a separate pairwise coefficient.
    for x in range(33):
        yield 0, x * 1024
        for y in range(33):
            yield 1, y * 1024
    for ratio in range(11):
        yield 4, ratio
        for a in range(5):
            yield 2, a * 8192
            for r in range(5):
                yield 3, r * 8192
                for i in (0, 1):
                    for cell in range(33):
                        yield i, cell * 1024


def grid_records(provider, spec, key):
    """Use a separate mapper to capture every grid command without UI publication."""
    from native_chain_composer import ComposedEffect

    view = ComposedEffect(provider, base_row=6, channels=(v.VIRTUAL_INDEX,), slot=0,
                          row_count=len(provider.recipe.composition_arguments()["private_rows"]),
                          record_delay_samples=0)
    provider._ensure()
    cap = provider.cap
    before = list(cap.read_values())
    if before[:5] != spec["defaults"]:
        raise ValueError("unexpected grid defaults")
    for i, raw in grid():
        raw = table._position(raw, spec["defaults"][i], table._STEPS[key][i])
        if before[i] == raw:
            continue
        first = len(cap.events)
        cap.set_control(i, raw)
        after = list(cap.read_values())
        v.check_change(key, before, after, i, raw)
        plan = provider.recipe.event_plan(cap.events[first:], phase="control", allowed_pairs=provider.atomic_pairs)
        yield i, tuple(after[:5]), view._commands(plan["writes"])
        before = after


def compile_data(key, path, module_store, dsp, startup):
    spec = json.loads((v.ROOT / "vst3/classics.json").read_bytes())[key]
    records = list(learn(key, path, module_store, dsp, startup))
    samples = ()
    if key != "1176se":
        entry = v.checked_entry(json.loads((module_store / "manifest.json").read_bytes()), key, spec)
        samples = grid_records(v.check_inputs(path, entry, module_store, dsp), spec, key)
    return compile_records(key, spec, json.loads(startup), records, samples)


if __name__ == "__main__":
    build_controls(v.arguments(__doc__, ("1176se", "reva", "ae"), "plan"), compile_data)
