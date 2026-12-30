# SPDX-License-Identifier: GPL-2.0-only
"""Build a private, offline BX 20 stereo Virtual 1/2 and 3/4 rehearsal."""
from functools import partial
from itertools import islice
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bx20_stereo as stereo
from tools import build_virtual as v
from tools import compile_bx20 as bx
from tools import build_stereo as paired

PAIRS = paired.PAIRS
mapped = partial(paired.mapped, latency=974, load=3621)


class Rehearsal(paired.Rehearsal):
    effect_id = 2181
    latency = 974
    setting = "Long"


def learn(path, store, dsp, pair):
    index = (14, 16)[pair]
    spec = json.loads((v.ROOT / "vst3/classics.json").read_bytes())["bx20"]
    spec["code"] = stereo.CODE
    entry = v.checked_entry(json.loads((store / "manifest.json").read_bytes()), "bx20", spec)
    provider = v.check_inputs(path, entry, store, dsp, mapper=mapped, index=index)
    state, driver, tx, confirm = v.offline_session(provider, 2181, Rehearsal)
    slot = provider.slot

    def positions():
        return [round(state.get_value(f"{slot}/parameters/{i}/NormalizedValue") * top)
                for i, top in enumerate(provider.maxima)]

    def change(i, target):
        before = positions()
        confirm(tx.control(slot, f"parameters/{i}/NormalizedValue", target / provider.maxima[i]))
        after = positions()
        v.check_change("bx20", before, after, i, target)
        return tuple(after[j] for j in bx.ORDINALS)

    initial = positions()
    if (initial != [0, 1, 0, 0, 16384, 16384, 16384, 1, 0, 16384, 16384,
                    16384, 16384, 16384, 16384, 1, 1]
            or tuple(spec["ordinals"]) != bx.ORDINALS
            or [provider.maxima[i] for i in bx.ORDINALS] != spec["maxima"]
            or [initial[i] for i in bx.ORDINALS] != spec["defaults"]):
        raise ValueError("unexpected BX 20 stereo preset or control grid")
    # The 2-in/2-out constructor defaults to summed input. Confirm the
    # original Input Sel setter before taking the dry calibration reference.
    change(0, 1)
    startup = json.loads(v.encoded(driver.calls))
    recipe = startup[0][1]
    files = v.module_files(recipe, provider, store)
    files["startup.json"] = v.encoded(startup)
    stereo.startup(pair, files["startup.json"])
    records = []
    # Both chains run identical code and edits. Repeat calibration and the
    # first edits independently on 3/4, then verify every transaction against
    # both confirmed startup states before emitting either bank.
    moves = bx.sweep() if pair == 0 else islice(bx.sweep(), 7)
    for i, raw in moves:
        if positions()[i] == raw:
            continue
        driver.calls.clear()
        values = change(i, raw)
        records.append((i, values, driver.calls.copy()))
    confirm(tx.unload(slot))
    if driver.instance is not None:
        raise ValueError("offline release failed")
    return files, records


def compile_plans(first, second):
    left, records = first
    right, check = second
    if len(check) != 7 or records[:7] != check:
        raise ValueError("BX 20 paired calibration or first edits differ")
    return paired.replay(stereo, bx.compile_records, left, right, records)


def main():
    paired.build(stereo, __doc__, learn, compile_plans)


if __name__ == "__main__":
    main()
