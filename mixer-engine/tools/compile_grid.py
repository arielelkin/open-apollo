# SPDX-License-Identifier: GPL-2.0-only
"""Capture interacting control grids with the original mapper, entirely offline."""
import itertools
import json
from pathlib import Path
import random
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.compile_classic import _readback, build_controls, v
from grid_table import LAYOUTS


def sweep(spec, groups):
    """Cover every joint position, then verify unrelated banks in mixed order."""
    initial = spec["defaults"]
    axes = []
    for value, maximum, stride in zip(initial, spec["maxima"], spec["strides"], strict=True):
        cells = list(range(0, maximum + 1, stride))
        cells[(value + stride // 2) // stride] = value
        axes.append(cells)
    for indices in groups:
        for point in itertools.product(*(axes[i] for i in indices)):
            yield from zip(indices, point)
        for i in indices:
            yield i, initial[i]
    rng = random.Random(spec["id"])
    for _ in range(96):
        i = rng.randrange(len(initial))
        yield i, rng.choice(axes[i])
    yield from enumerate(initial)


def capture(key, spec, groups, path, module_store, dsp, startup):
    entry = v.checked_entry(json.loads((module_store / "manifest.json").read_bytes()), key, spec)
    provider = v.check_inputs(path, entry, module_store, dsp)
    state, driver, tx, confirm = v.offline_session(provider, spec["id"], v.Rehearsal)

    yield from capture_session(key, spec, groups, startup, provider, state, driver, tx, confirm)


def capture_session(key, spec, groups, startup, provider, state, driver, tx, confirm, *, hidden=None):
    def positions():
        return [round(state.get_value(f"{provider.slot}/parameters/{i}/NormalizedValue") * top)
                for i, top in enumerate(provider.maxima)]

    ids = spec["ordinals"]
    initial = before = positions()
    if (v.encoded(driver.calls) != startup or [initial[j] for j in ids] != spec["defaults"]
            or [provider.maxima[j] for j in ids] != spec["maxima"]):
        raise ValueError("unexpected startup or class positions")
    if hidden is not None:
        omitted = {i: (top, initial[i]) for i, top in enumerate(provider.maxima) if i not in ids}
        if omitted != hidden:
            raise ValueError("unexpected hidden grid controls")
    for index, value in sweep(spec, groups):
        ordinal = ids[index]
        if before[ordinal] == value:
            continue
        driver.calls.clear()
        field = f"parameters/{ordinal}/NormalizedValue"
        confirm(tx.control(provider.slot, field, value / provider.maxima[ordinal]))
        after = positions()
        v.check_change(key, before, after, ordinal, value)
        yield index, tuple(after[j] for j in ids), driver.calls.copy()
        before = after
    if initial != before:
        raise ValueError("incomplete factory restore")
    confirm(tx.unload(provider.slot))
    if driver.instance is not None:
        raise ValueError("offline release failed")


def compile_records(key, spec, startup, records):
    import grid_table as table

    layout = table.LAYOUTS[table.STEREO.get(key, key)]
    axes = tuple(zip(spec["maxima"], spec["strides"], spec["defaults"], strict=True))
    grid = table.Grid(layout, axes)
    banks = {g: [None] * grid.size(g) for g in layout.groups}
    trajectory = []
    previous = grid.initial
    for index, values, calls in records:
        values = grid.padded(tuple(values))
        if (grid.quantize(values) != values
                or [i for i, x in enumerate(values) if previous[i] != x] != [index]):
            raise ValueError("unexpected grid position or coupling")
        previous = values
        split, = (i for i, call in enumerate(calls) if call[0] == "write")
        words = tuple(calls[split][1])
        trajectory.append(table.Edit(values, words, _readback(calls[:split]), _readback(calls[split+1:])))
        memory = {(b[1] >> 24, (b[1] & 0xffffff) + i): w
                  for b in v.carrier.blocks(words) for i, w in enumerate(b[3:])}
        group = grid.group(index)
        cell = tuple(memory[a] for a in group.addresses())
        pos = grid.index(group, values)
        if banks[group][pos] not in (None, cell):
            raise ValueError(f"{key} history-dependent response at {values}")
        banks[group][pos] = cell
    if previous != grid.initial or any(None in bank for bank in banks.values()):
        raise ValueError("incomplete grid or missing factory restore")
    raw = table.header(key, startup) + b"".join(table._AXIS.pack(*axis) for axis in axes)
    for group, bank in banks.items():
        cell = group.cell()
        raw += b"".join(cell.pack(*entry) for entry in bank)
    replay = table.load_table(raw, v.digest(raw), key=key, startup=startup)
    for n, expected in enumerate(trajectory, 1):
        edit = replay.plan(expected.values)
        if edit != expected:
            raise ValueError(f"{key} transaction differs at step {n}, positions {expected.values}")
        replay.commit(edit, expected.after)
    return raw


def compile_data(key, path, module_store, dsp, startup):
    spec = json.loads((v.ROOT / "vst3/classics.json").read_bytes())[key]
    groups = tuple(g.indices for g in LAYOUTS[key].groups)
    records = capture(key, spec, groups, path, module_store, dsp, startup)
    return compile_records(key, spec, json.loads(startup), records)


if __name__ == "__main__":
    build_controls(v.arguments(__doc__, tuple(LAYOUTS), "plan"), compile_data)
