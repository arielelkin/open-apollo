# SPDX-License-Identifier: GPL-2.0-only
"""Check both native stereo 1176LN Legacy plans against the pinned Legacy bank."""
from functools import partial
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import legacy_1176_table as legacy
import ln_stereo
from tools import build_fet_stereo as fet
from tools import build_stereo as paired
from tools import build_virtual as v
from tools.build_1176 import legacy_entry


class LegacyLN(paired.Rehearsal):
    effect_id = 2054
    latency = 0
    setting = "Medium"
    hidden = ((3, 3), (1, 1))


def learn(stereo, path, store, dsp, pair):
    spec = dict(ordinals=list(range(5)), defaults=list(legacy.INPUT_INITIAL), maxima=list(legacy._MAX))
    return fet.collect(stereo, path, store, dsp, pair, LegacyLN, legacy_entry(store), 404, spec)


def compile_plans(stereo, mono, first, second):
    left, records = first
    right, check = second
    if not records or records != check:
        raise ValueError("stereo LN paired setter responses differ")
    bank = (mono / "legacy1176.bin").read_bytes()

    def compile_records(calls, edits, *, key):
        pair = stereo.PAIRS.index(tuple(calls[0][1]["input_pair"]))
        replay = stereo.load_table(pair, calls, bank)
        for expected in edits:
            edit = replay.plan(expected.values)
            if edit != expected:
                raise ValueError(f"{key} stereo edit differs at {expected.values}")
            replay.commit(edit, expected.after)
        if replay.values != legacy.INPUT_INITIAL:
            raise ValueError("incomplete stereo LN factory recall")
        return bank

    return paired.replay(stereo, compile_records, left, right, records)


if __name__ == "__main__":
    args = v.arguments(__doc__, ("lnst",), "out", extra_paths=("mono",))
    stereo = ln_stereo.for_key(args.key)
    paired.publish(args, stereo, partial(learn, stereo), partial(compile_plans, stereo, args.mono))
