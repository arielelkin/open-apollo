# SPDX-License-Identifier: GPL-2.0-only
"""Compile paired Teletronix optical plans offline from a title's stereo map."""
from functools import partial
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import classic_table
import gray_stereo
from tools import build_stereo as paired
from tools import build_virtual as v
from tools import compile_classic as classic


class Rehearsal(paired.Rehearsal):
    effect_id = 2130
    latency = 56
    load = 2172
    setting = "Medium"
    hidden = ((2, 1), (32768, 32768), (1, 1))


class Legacy(Rehearsal):
    effect_id = 2075
    latency = 0
    load = 323
    hidden = ((2, 1), (1, 1))


def learn(stereo, path, store, dsp, pair):
    key = classic_table.STEREO[stereo.KEY]
    session = Legacy if key == "la2a" else Rehearsal
    spec = json.loads((v.ROOT / "vst3/classics.json").read_bytes())[key]
    entry = v.checked_entry(json.loads((store / "manifest.json").read_bytes()), key, spec)
    mapper = partial(paired.mapped, latency=session.latency, load=session.load)
    provider = v.check_inputs(path, entry, store, dsp, mapper=mapper, index=(14, 16)[pair])
    state, driver, tx, confirm = v.offline_session(provider, session.effect_id, session)
    # Verify the full factory preset, including every unexposed control.
    maxima = tuple(provider.maxima)
    defaults = [round(state.get_value(f"{provider.slot}/parameters/{i}/NormalizedValue") * top)
                for i, top in enumerate(maxima)]
    n = len(spec["maxima"])
    if (spec["ordinals"] != list(range(n)) or list(maxima[:n]) != spec["maxima"]
            or defaults[:n] != spec["defaults"] or tuple(zip(maxima[n:], defaults[n:])) != session.hidden):
        raise ValueError(f"unexpected {key} stereo preset or control grid")
    startup = v.encoded(driver.calls)
    recipe = stereo.startup(pair, startup)[0][1]
    files = v.module_files(recipe, provider, store)
    files["startup.json"] = startup
    records = list(classic.capture(stereo.KEY, spec, state, driver, tx, confirm,
                                   slot=provider.slot, hidden=session.hidden))
    confirm(tx.unload(provider.slot))
    if driver.instance is not None:
        raise ValueError("offline release failed")
    return files, records, spec


def compile_plans(stereo, first, second):
    left, records, spec = first
    right, check, other = second
    if spec != other or not records or records != check:
        raise ValueError(f"{stereo.KEY} paired setter responses differ")

    def compile_records(calls, edits, *, key):
        return classic.compile_records(key, spec, calls, edits)

    return paired.replay(stereo, compile_records, left, right, records)


if __name__ == "__main__":
    args = v.arguments(__doc__, tuple(classic_table.STEREO), "out")
    stereo = gray_stereo.for_key(args.key)
    paired.publish(args, stereo, partial(learn, stereo), partial(compile_plans, stereo))
