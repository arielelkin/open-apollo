# SPDX-License-Identifier: GPL-2.0-only
"""Compile paired Teletronix LA-2A Gray plans offline from the stereo map."""
from functools import partial
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gray_stereo as stereo
from tools import build_stereo as paired
from tools import build_virtual as v
from tools import compile_classic as classic


class Rehearsal(paired.Rehearsal):
    effect_id = 2130
    latency = 56
    setting = "Medium"


def learn(path, store, dsp, pair):
    spec = json.loads((v.ROOT / "vst3/classics.json").read_bytes())["gray"]
    entry = v.checked_entry(json.loads((store / "manifest.json").read_bytes()), "gray", spec)
    mapper = partial(paired.mapped, latency=56, load=2172)
    provider = v.check_inputs(path, entry, store, dsp, mapper=mapper, index=(14, 16)[pair])
    state, driver, tx, confirm = v.offline_session(provider, 2130, Rehearsal)
    # Verify the full factory preset, including the three unexposed controls.
    maxima = tuple(provider.maxima)
    defaults = [round(state.get_value(f"{provider.slot}/parameters/{i}/NormalizedValue") * top)
                for i, top in enumerate(maxima)]
    if (spec["ordinals"] != [0, 1, 2, 3] or list(maxima[:4]) != spec["maxima"]
            or maxima[4:] != (2, 32768, 1) or defaults != spec["defaults"] + [1, 32768, 1]):
        raise ValueError("unexpected Gray stereo preset or control grid")
    startup = v.encoded(driver.calls)
    recipe = stereo.startup(pair, startup)[0][1]
    files = v.module_files(recipe, provider, store)
    files["startup.json"] = startup
    hidden = tuple(zip(maxima[4:], defaults[4:]))
    records = list(classic.capture(stereo.KEY, spec, state, driver, tx, confirm,
                                   slot=provider.slot, hidden=hidden))
    confirm(tx.unload(provider.slot))
    if driver.instance is not None:
        raise ValueError("offline release failed")
    return files, records, spec


def compile_plans(first, second):
    left, records, spec = first
    right, check, other = second
    if spec != other or not records or records != check:
        raise ValueError("Gray paired setter responses differ")

    def compile_records(calls, edits, *, key):
        return classic.compile_records(key, spec, calls, edits)

    return paired.replay(stereo, compile_records, left, right, records)


if __name__ == "__main__":
    paired.build(stereo, __doc__, learn, compile_plans)
