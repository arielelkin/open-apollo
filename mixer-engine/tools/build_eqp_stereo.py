# SPDX-License-Identifier: GPL-2.0-only
"""Compile paired Pultec EQP-1A Legacy plans on a private offline transcript."""
from functools import partial
from itertools import islice
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import eqp_stereo as stereo
from tools import build_stereo as paired
from tools import build_virtual as v
from tools import compile_eqp as eqp


class Rehearsal(paired.Rehearsal):
    effect_id = 2067
    latency = 31
    setting = "Medium"


def learn(path, store, dsp, pair):
    spec = json.loads((v.ROOT / "vst3/classics.json").read_bytes())["eqp"]
    entry = v.checked_entry(json.loads((store / "manifest.json").read_bytes()), "eqp", spec)
    mapper = partial(paired.mapped, latency=31, load=529)
    provider = v.check_inputs(path, entry, store, dsp, mapper=mapper, index=(14, 16)[pair])
    state, driver, tx, confirm = v.offline_session(provider, 2067, Rehearsal)
    if (tuple(spec["ordinals"]) != eqp.ORDINALS or spec["maxima"] != [32768, 3, 32768]
            or spec["defaults"] != [0, 3, 0]
            or [provider.maxima[i] for i in eqp.ORDINALS] != spec["maxima"]):
        raise ValueError("unexpected EQP class")
    startup = json.loads(v.encoded(driver.calls))
    files = v.module_files(startup[0][1], provider, store)
    files["startup.json"] = v.encoded(startup)
    capture = eqp.capture(provider, state, driver, tx, confirm)
    records = list(capture if pair == 0 else islice(capture, 35))
    confirm(tx.unload(provider.slot))
    if driver.instance is not None:
        raise ValueError("offline release failed")
    return files, records


def compile_plans(first, second):
    left, records = first
    right, check = second
    # The first 35 nontrivial edits include frequency, HF and LF setters.
    if len(check) != 35 or records[:35] != check:
        raise ValueError("EQP paired setter responses differ")
    return paired.replay(stereo, eqp.compile_records, left, right, records)


if __name__ == "__main__":
    paired.build(stereo, __doc__, learn, compile_plans)
