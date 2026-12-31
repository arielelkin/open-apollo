# SPDX-License-Identifier: GPL-2.0-only
"""Compile and replay both Virtual pairs from one native stereo grid map."""
from dataclasses import replace
from functools import partial
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import grid_stereo
import grid_table
from native_chain_composer import _shadow
from tools import build_stereo as paired
from tools import build_virtual as v
from tools import compile_grid as grid


class CompactGrid(paired.Rehearsal):
    """Skip a fresh instance's restore only if every observed word already matches."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.composer = partial(self.composer, compact_startup=True)


class Ampeg(CompactGrid):
    effect_id = 2248
    latency = 0
    load = 2940
    setting = "Medium"
    hidden = {1: (3, 0)}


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


class RealVerb(CompactGrid):
    effect_id = 2066
    latency = 0
    load = 1307
    setting = "Medium"
    hidden = {
        0: (30, 0), 1: (14, 11), 2: (14, 0), 3: (32768, 0), 4: (32768, 31657), 5: (32768, 29819),
        6: (35, 28), 7: (35, 25), 8: (32768, 18776), 9: (32768, 24715), 10: (32768, 24159),
        12: (32768, 32768), 14: (32768, 12226), 15: (32768, 27755), 16: (32768, 26810),
        17: (32768, 12840), 18: (32768, 32768), 19: (32768, 12504), 20: (32768, 14442), 22: (1, 0),
        23: (32768, 32768), 24: (32768, 32768), 25: (1, 0), 26: (1, 0), 29: (32768, 0),
        30: (32768, 32768), 31: (32768, 0), 32: (32768, 32768), 33: (32768, 0), 34: (32768, 32768),
        35: (1, 0), 36: (30, 4), 37: (30, 10), 38: (32768, 0),
    }


class CS1(paired.Rehearsal):
    effect_id = 2064
    latency = 0
    load = 748
    setting = "Medium"
    # Native rate/depth setters also round the hidden delay readouts
    # at 30 and 31. check_change bounds that movement during the sweep.
    hidden = {
        0: (32768, 16384), 1: (32768, 9861), 2: (32768, 19660), 3: (32768, 0), 4: (32768, 16384),
        5: (32768, 13151), 6: (32768, 19660), 7: (32768, 0), 8: (32768, 16384), 9: (32768, 16440),
        10: (32768, 19660), 11: (32768, 0), 12: (32768, 16384), 13: (32768, 26191),
        14: (32768, 19660), 15: (32768, 0), 16: (32768, 16384), 17: (32768, 30345),
        18: (32768, 19660), 19: (32768, 0), 20: (32768, 1), 21: (32768, 20480), 22: (32768, 13916),
        23: (32768, 7326), 24: (32768, 0), 25: (32768, 3), 26: (32768, 0), 27: (32768, 0),
        28: (32768, 20480), 29: (32768, 0), 30: (32768, 11531), 31: (32768, 11777), 34: (32768, 3),
        35: (32768, 19660), 36: (32768, 27072), 38: (32768, 0), 39: (32768, 0), 40: (32768, 1),
        42: (32768, 2), 43: (32768, 8192), 44: (32768, 24576), 45: (32768, 21299),
        46: (32768, 27852), 47: (32768, 24576), 48: (32768, 0), 49: (32768, 0), 50: (32768, 1),
        51: (32768, 20480), 52: (32768, 0), 53: (32768, 0),
    }


class Raw(paired.Rehearsal):
    effect_id = 2169
    latency = 44
    load = 1530
    setting = "Medium"
    hidden = {}


class UA610B(CompactGrid):
    effect_id = 2122
    latency = 55
    load = 4189
    setting = "Medium"
    hidden = {0: (2, 0), 1: (1, 0), 4: (2, 2), 6: (2, 1), 8: (32768, 19821), 10: (1, 1)}


class Subsynth(CompactGrid):
    effect_id = 2226
    latency = 0
    load = 1450
    setting = "Medium"
    hidden = {
        0: (1, 0), 1: (3, 0), 2: (1, 0), 3: (10000, 5000),
        4: (10000, 5000), 6: (10000, 0), 7: (10000, 5000),
    }


class Moog(paired.Rehearsal):
    """The native 2/2 map still loads in Mono. Select Stereo before START."""

    effect_id = 2091
    latency = 55
    load = 1542
    mode = 16
    selector = (7, 10)
    hidden = {11: (1, 0), 14: (1, 0), 16: (1, 1), 18: (1, 1), 19: (1, 1)}
    setting = "Medium"

    def _compose(self, *args, **kwargs):
        chain, create, order = super()._compose(*args, **kwargs)
        effect, = chain.effects
        field = f"parameters/{self.mode}/StepValue"
        before = effect.snapshot(field)
        change = effect.plan_control(field, "Stereo")
        if (before.values["StringValue"] != "Mono" or change.values["StringValue"] != "Stereo"
                or change.values["StepValue"] != "Stereo"):
            raise ValueError("unexpected filter output mode")
        # Retain the complete native setter, including both marked banks
        # on 2091. Merge its readback into the original pre-START spans.
        updates = {(r, o+i): word for r, o, data in change.observations for i, word in enumerate(data)}
        watched = {(r, o+i) for r, o, data in chain.observations for i in range(len(data))}
        if updates != _shadow(change.writes) or not updates.keys() <= watched:
            raise ValueError("unobserved filter startup writes")
        if _shadow(create["commands"]).get(self.selector) != 0x3f800000 or updates.get(self.selector) != 0:
            raise ValueError("filter did not switch to Stereo")
        commands = create["commands"] + change.writes
        v.carrier.check(create["private_rows"], commands)
        observations = tuple((r, o, tuple(updates.get((r, o+i), w) for i, w in enumerate(data)))
                             for r, o, data in chain.observations)
        chain = replace(chain, arguments=dict(chain.arguments, commands=commands), observations=observations)
        if chain.needs_staging:
            raise ValueError("filter startup exceeds inline limit")
        effect.accept(change)
        return chain, dict(create, commands=commands), order


class MoogSE(Moog):
    latency = 0
    load = 281


class MoogXL(Moog):
    effect_id = 2222
    latency = 55
    load = 2780
    mode = 29
    selector = (6, 83)
    hidden = {
        2: (1, 0), 8: (32768, 0), 10: (1, 0), 12: (32768, 0), 14: (1, 0),
        19: (1, 0), 20: (1, 0), 29: (1, 0), 30: (32768, 16384), 31: (1, 1),
        32: (1, 0), 33: (1, 0), 34: (32768, 12429), 35: (22, 1), 36: (22, 2),
        37: (22, 0), 38: (22, 19), **dict.fromkeys(range(39, 43), (15, 15)),
        **dict.fromkeys(range(43, 47), (32768, 0)), **dict.fromkeys(range(47, 51), (32768, 16384)),
        **dict.fromkeys(range(51, 55), (1, 0)), **dict.fromkeys(range(55, 59), (15, 0)),
    }


def learn(stereo, path, store, dsp, pair):
    key = grid_table.STEREO[stereo.KEY]
    session = {
        "ampeg": Ampeg,
        "inflator": Inflator, "envolution": Envolution, "maag": Maag,
        "pultecpro": PultecPro, "helios": Helios,
        "realverb": RealVerb, "cs1": CS1,
        "raw": Raw, "subsynth": Subsynth, "ua610b": UA610B,
        "moog": Moog, "moogse": MoogSE, "moogxl": MoogXL,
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
