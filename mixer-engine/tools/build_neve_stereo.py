# SPDX-License-Identifier: GPL-2.0-only
"""Compile both Virtual pairs from a stereo 88RS Legacy map and verified mono coefficients."""
from functools import partial
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import desktop_classics
import neve_stereo
import neve_table as table
from tools import build_stereo as paired
from tools import build_virtual as v
from tools import compile_neve as mono


class Legacy(paired.Rehearsal):
    effect_id = 2080
    latency = 0
    setting = "Medium"


def learn(stereo, path, store, dsp, pair):
    key = neve_stereo.MONO
    spec = json.loads((v.ROOT / "vst3/classics.json").read_bytes())[key]
    entry = v.checked_entry(json.loads((store / "manifest.json").read_bytes()), key, spec)
    mapper = partial(paired.mapped, latency=Legacy.latency, load=423)
    provider = v.check_inputs(path, entry, store, dsp, mapper=mapper, index=(14, 16)[pair])
    state, driver, tx, confirm = v.offline_session(provider, Legacy.effect_id, Legacy)
    ids = mono.ORDINALS[key]
    if (tuple(spec["ordinals"]) != ids or tuple(provider.maxima[i] for i in ids) != table.maxima(key)
            or tuple(spec["maxima"]) != table.maxima(key) or tuple(spec["defaults"]) != table.defaults(key)
            or tuple(spec["strides"]) != table.strides(key)):
        raise ValueError("unexpected 88RS Legacy grid")
    startup = v.encoded(driver.calls)
    recipe = stereo.startup(pair, startup)[0][1]
    files = v.module_files(recipe, provider, store)
    files["startup.json"] = startup
    records = list(mono.capture(key, provider, state, driver, tx, confirm))
    confirm(tx.unload(provider.slot))
    if driver.instance is not None:
        raise ValueError("offline release failed")
    return files, records


def compile_plans(stereo, source, first, second):
    left, records = first
    right, check = second
    if not records or records != check:
        raise ValueError("88RS Legacy paired setter responses differ")
    variant = neve_stereo.MONO
    startup = desktop_classics.startup(variant, (source / "startup.json").read_bytes())
    raw = (source / "controls.bin").read_bytes()
    desktop_classics.load_table(variant, startup, raw)

    def compile_records(calls, edits, *, key):
        header = table._HEADER.pack(table._MAGIC, key.encode(), table._startup_hash(calls))
        bank = header + raw[table._HEADER.size:]
        replay = table._Table(variant, calls, bank)
        mono.verify_records(variant, replay, calls, edits)
        return bank

    return paired.replay(stereo, compile_records, left, right, records)


if __name__ == "__main__":
    args = v.arguments(__doc__, (neve_stereo.KEY,), "out", extra_paths=("mono",))
    stereo = neve_stereo.for_key(args.key)
    paired.publish(args, stereo, partial(learn, stereo), partial(compile_plans, stereo, args.mono))
