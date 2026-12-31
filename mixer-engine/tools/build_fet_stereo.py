# SPDX-License-Identifier: GPL-2.0-only
"""Compile one 1176 stereo map on both pairs using its verified mono coefficient bank."""
from functools import partial
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import desktop_classics
import fet_stereo
import fet_table
from tools import build_stereo as paired
from tools import build_virtual as v
from tools.compile_classic import _readback


class Collection(paired.Rehearsal):
    effect_id = 2120
    latency = 55
    setting = "Medium"
    hidden = ((3, 3), (1, 0), (32768, 32768), (6, 3), (1, 1))


class LegacySE(paired.Rehearsal):
    effect_id = 2070
    latency = 0
    setting = "Medium"
    hidden = ((3, 3), (1, 1))


LOAD = {"1176se": 139, "reva": 1751, "ae": 1794}


def probes(spec):
    """Both extremes, mixed gain and timing edits, every ratio, then factory recall."""
    for edge in (0, 32768):
        for i in range(4):
            yield i, edge
    for i, raw in enumerate((28672, 8192, 16384, 8192)):
        yield i, raw
    for ratio in reversed(range(spec["maxima"][4] + 1)):
        yield 4, ratio
    yield from enumerate(spec["defaults"])


def learn(stereo, path, store, dsp, pair):
    key = fet_table.STEREO[stereo.KEY]
    session = LegacySE if key == "1176se" else Collection
    spec = json.loads((v.ROOT / "vst3/classics.json").read_bytes())[key]
    entry = v.checked_entry(json.loads((store / "manifest.json").read_bytes()), key, spec)
    if spec["strides"] != list(fet_table._STEPS[key]):
        raise ValueError(f"unexpected {key} stereo control grid")
    return collect(stereo, path, store, dsp, pair, session, entry, LOAD[key], spec)


def collect(stereo, path, store, dsp, pair, session, entry, load, spec):
    """Compare native factory settings and capture complete edits on one pair."""
    key = stereo.KEY
    mapper = partial(paired.mapped, latency=session.latency, load=load)
    provider = v.check_inputs(path, entry, store, dsp, mapper=mapper, index=(14, 16)[pair])
    state, driver, tx, confirm = v.offline_session(provider, session.effect_id, session)
    maxima = tuple(provider.maxima)

    def positions():
        return [round(state.get_value(f"{provider.slot}/parameters/{i}/NormalizedValue") * top)
                for i, top in enumerate(maxima)]

    before = positions()
    if (spec["ordinals"] != list(range(5)) or list(maxima[:5]) != spec["maxima"]
            or before[:5] != spec["defaults"]
            or tuple(zip(maxima[5:], before[5:])) != session.hidden):
        raise ValueError(f"unexpected {key} stereo preset or control grid")
    startup = v.encoded(driver.calls)
    recipe = stereo.startup(pair, startup)[0][1]
    files = v.module_files(recipe, provider, store)
    files["startup.json"] = startup
    records = []
    for i, raw in probes(spec):
        if before[i] == raw:
            continue
        driver.calls.clear()
        confirm(tx.control(provider.slot, f"parameters/{i}/NormalizedValue", raw / maxima[i]))
        after = positions()
        v.check_change(key, before, after, i, raw)
        calls = driver.calls
        write, = (j for j, call in enumerate(calls) if call[0] == "write")
        records.append(fet_table.Edit(tuple(after[:5]), tuple(calls[write][1]),
                                      _readback(calls[:write]), _readback(calls[write+1:])))
        before = after
    confirm(tx.unload(provider.slot))
    if driver.instance is not None:
        raise ValueError("offline release failed")
    return files, records


def compile_plans(stereo, mono, first, second):
    left, records = first
    right, check = second
    if not records or records != check:
        raise ValueError(f"{stereo.KEY} paired setter responses differ")
    variant = fet_table.STEREO[stereo.KEY]
    source = desktop_classics.startup(variant, (mono / "startup.json").read_bytes())
    raw = (mono / "controls.bin").read_bytes()
    table = desktop_classics.load_table(variant, source, raw)

    def compile_records(calls, edits, *, key):
        # Keep only verified coefficient data. Bind it to the native stereo
        # CREATE, then compare complete ordered edits against the stereo mapper.
        header = fet_table._HEADER
        bank = header.pack(fet_table._MAGIC, key.encode(), fet_table._startup_hash(calls),
                           *table.values) + raw[header.size:]
        replay = fet_table.load_table(bank, v.digest(bank), key=key, startup=calls)
        for expected in edits:
            edit = replay.plan(expected.values)
            if edit != expected:
                raise ValueError(f"{key} stereo edit differs at {expected.values}")
            replay.commit(edit, expected.after)
        return bank

    return paired.replay(stereo, compile_records, left, right, records)


if __name__ == "__main__":
    args = v.arguments(__doc__, tuple(fet_table.STEREO), "out", extra_paths=("mono",))
    stereo = fet_stereo.for_key(args.key)
    paired.publish(args, stereo, partial(learn, stereo), partial(compile_plans, stereo, args.mono))
