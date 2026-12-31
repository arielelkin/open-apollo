# SPDX-License-Identifier: GPL-2.0-only
"""Compile and replay both Virtual pairs from one native stereo grid map."""
from functools import partial
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import grid_stereo
import grid_table
from tools import build_stereo as paired
from tools import build_virtual as v
from tools import compile_grid as grid


class Inflator(paired.Rehearsal):
    effect_id = 2121
    latency = 0
    load = 270
    setting = "Medium"
    hidden = {7: (1, 0)}


class Envolution(paired.Rehearsal):
    effect_id = 2204
    latency = 22
    load = 1680
    setting = "Medium"
    # Ordinal -> (maximum, factory value) for every omitted control.
    hidden = {
        5: (1, 1), 6: (32768, 19364), 9: (32768, 18557), 10: (32768, 26148), 11: (32768, 16384),
        17: (1, 1), 18: (32768, 19364), 21: (32768, 18557), 22: (32768, 26148), 23: (32768, 16384),
        29: (1, 0), 30: (1, 0), 31: (2, 1), 32: (4, 3),
    }


class Maag(paired.Rehearsal):
    effect_id = 2153
    latency = 0
    load = 250
    setting = "Medium"
    hidden = {8: (10000, 10000)}


class PultecPro(paired.Rehearsal):
    effect_id = 2076
    latency = 31
    load = 675
    setting = "Medium"
    hidden = {
        1: (32768, 0), 3: (32768, 0), 6: (32768, 0), 7: (2, 1), 8: (1, 1),
        9: (1, 1), 10: (4, 0), 11: (32768, 0), 14: (4, 0), 16: (1, 1),
    }


class Helios(paired.Rehearsal):
    effect_id = 2077
    latency = 31
    load = 601
    setting = "Medium"
    hidden = {0: (9, 4), 1: (32768, 0), 6: (1, 1), 9: (1, 1)}


def learn(stereo, path, store, dsp, pair):
    key = grid_table.STEREO[stereo.KEY]
    session = {
        "inflator": Inflator, "envolution": Envolution, "maag": Maag,
        "pultecpro": PultecPro, "helios": Helios,
    }[key]
    spec = json.loads((v.ROOT / "vst3/classics.json").read_bytes())[key]
    entry = v.checked_entry(json.loads((store / "manifest.json").read_bytes()), key, spec)
    mapper = partial(paired.mapped, latency=session.latency, load=session.load)
    provider = v.check_inputs(path, entry, store, dsp, mapper=mapper, index=(14, 16)[pair])
    state, driver, tx, confirm = v.offline_session(provider, session.effect_id, session)
    startup = v.encoded(driver.calls)
    recipe = stereo.startup(pair, startup)[0][1]
    files = v.module_files(recipe, provider, store)
    files["startup.json"] = startup
    groups = tuple(g.indices for g in grid_table.layout_for(stereo.KEY).groups)
    records = list(grid.capture_session(key, spec, groups, startup, provider, state, driver, tx, confirm,
                                        hidden=session.hidden))
    return files, records, spec


def compile_plans(stereo, first, second):
    left, records, spec = first
    right, check, other = second
    if spec != other or not records or records != check:
        raise ValueError(f"{stereo.KEY} paired setter responses differ")

    def compile_records(calls, edits, *, key):
        return grid.compile_records(key, spec, calls, edits)

    return paired.replay(stereo, compile_records, left, right, records)


if __name__ == "__main__":
    args = v.arguments(__doc__, tuple(grid_table.STEREO), "out")
    stereo = grid_stereo.for_key(args.key)
    paired.publish(args, stereo, partial(learn, stereo), partial(compile_plans, stereo))
