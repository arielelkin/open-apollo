# SPDX-License-Identifier: GPL-2.0-only
"""Build a private, offline BX 20 stereo Virtual 1/2 and 3/4 rehearsal."""
from dataclasses import replace
from itertools import islice
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bx20_stereo as stereo
import bx20_table as table
from native_chain_composer import _shadow
from native_profiled_carrier_provider import Replay, StereoProfiledCarrierProvider
from tools import build_virtual as v
from tools import compile_bx20 as bx
from tools import build_stereo as paired

PAIRS = paired.PAIRS
_PAN = 13
_PAN_POSITIONS = (16384, 0)  # Host Center/Wide selects Ch1 Pan 0/100L with Link on.


def _positions(raw):
    if raw[15] != 1 or raw[14] != 32768 - raw[_PAN]:
        raise ValueError("unexpected BX 20 linked pan")
    return tuple(raw[i] for i in bx.ORDINALS) + (_PAN_POSITIONS.index(raw[_PAN]),)


def _sweep():
    moves = bx.sweep()
    yield from islice(moves, 4)
    yield _PAN, 0
    yield 4, 17408
    yield _PAN, 16384
    yield 4, 16384
    yield from moves


class _ColdProvider(StereoProfiledCarrierProvider):
    """Compose the pre-callback recipe, then control the post-callback image."""

    def _startup_shadow(self):
        return self.data["cold_controls"]

    def _capture(self, values=None):
        cap = super()._capture(values)
        if cap.startup_events != self.data["cold_events"]:
            raise ValueError("BX 20 startup changed during control capture")
        return cap


def mapped(path, digest, entry, modules, index):
    # First validate the entire descriptor, pointer exclusions and final shadow
    # against the original chronological replay, before separating CREATE.
    full = paired.mapped(path, digest, entry, modules, index, latency=974, load=3621)
    events = full.data["startup"]["events"]
    words = full.recipe.words
    if full.profile.get("bx20_startup") is not True:
        raise ValueError("expected cold BX 20 callback")
    import bx20_startup
    bx20_startup.verify(events, words)
    prefix = Replay()
    prefix.apply(events[:168])
    if len(prefix.words) != 47 or set(prefix.words) != full._control_refs():
        raise ValueError("unexpected BX 20 control destinations")
    # Keep the new tank out of both the composer's accepted-state restore
    # and the per-edit control snapshots. Never compact the callback itself.
    data = dict(full.data, startup=dict(events=events[:168], shadow=prefix.words),
                cold_events=events, cold_controls={ref: words[ref] for ref in prefix.words},
                cold_words=words)
    return _ColdProvider(path, index, data=data, module_store=modules)


def _blocks(events):
    for event in events:
        kind, ref, *args = event
        if kind == "timing":
            timing = Replay()
            timing.apply([event])
            for address, value in sorted(timing.words.items()):
                yield address, (value,)
        elif kind == "write":
            yield ref, args[0]
        elif kind in ("begin", "end"):
            yield ref, (args[-1],)
        else:
            raise ValueError("unknown BX 20 startup event")


def _pages(events):
    from bx20_startup import FIRST, LAST

    # The callback explicitly repeats both pre-existing 22s before Begin 23.
    # Require the actual stores here, independently of the final memory image.
    if events[2:5] != [["write", FIRST, [22]], ["write", LAST, [22]],
                       ["begin", FIRST, LAST, 23]]:
        raise ValueError("missing BX 20 marker 22 stores")
    # Greedy packing preserves whole forced arrays, repeated addresses and
    # every marker store, including the lone write of 24 without a closing 24.
    blocks = (table._encode(6 + (ref >> 24), ref & 0xffffff, values)
              for ref, values in _blocks(events))
    return v.carrier.chunks(blocks)


def stage(driver, instance, page):
    """Apply one inactive page to disposable memory only."""
    if (type(driver) is not v.Transcript or instance is not driver.instance
            or instance is None or not driver.valid or driver.live or driver.remaining
            or not 0 < len(page) <= v.carrier.MAX_COMMAND_WORDS):
        raise ValueError("unexpected offline BX 20 stage")
    recipe = driver.calls[0][1]
    if (recipe["render_id"] != 2181 or recipe.get("stage") is not True
            or recipe.get("chain") is not True or tuple(recipe["input_pair"]) not in stereo.PAIRS
            or driver.calls[-1][0] not in ("create", "write")):
        raise ValueError("unexpected offline BX 20 recipe or phase")
    rows = recipe["private_rows"]
    v.carrier.check(rows, page)
    for block in v.carrier.blocks(page):
        row = block[1] >> 24
        if block[2] or block[1] < (6 << 24) + 5 or row > 33 or rows[row][3] & 2:
            raise ValueError("masked or immutable BX 20 destination")
    driver.memory.update(_shadow(page))
    driver.calls.append(["write", page])


class Rehearsal(paired.Rehearsal):
    effect_id = 2181
    latency = 974
    setting = "Long"

    def _compose(self, sources, channels, compensation=None, record_pre=None):
        chain, args, order = super()._compose(sources, channels, compensation, record_pre)
        source, = sources.values()
        words = source.data["cold_words"]
        observations = []
        for row, offset, expected in chain.observations:
            if row == 0 and offset == 7:
                observations.extend((33, i, (words[(27 << 24) + i],)) for i in table.SENTINELS)
            if row >= 6 and (row, offset) not in ((6, 1), (6, 4)):
                ref = ((row - 6) << 24) + offset
                expected = tuple(words[ref + i] for i in range(len(expected)))
            observations.append((row, offset, expected))
        return replace(chain, observations=tuple(observations)), args, order

    def _candidate(self, native, composed, sources, *args):
        source, = sources.values()
        data = source.data
        for page in _pages(data["cold_events"][168:]):
            stage(self.driver, native, page)
        memory = self.driver.memory
        if any(memory[6 + (ref >> 24), ref & 0xffffff] != word
               for ref, word in data["cold_words"].items()):
            raise ValueError("staged BX 20 image differs from mapper")
        return super()._candidate(native, composed, sources, *args)


def learn(path, store, dsp, pair):
    index = (14, 16)[pair]
    spec = json.loads((v.ROOT / "vst3/classics.json").read_bytes())[stereo.KEY]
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
        if i == _PAN:
            if target not in _PAN_POSITIONS or after != before[:13] + [target, 32768 - target] + before[15:]:
                raise ValueError("unexpected BX 20 linked pan movement")
        else:
            v.check_change("bx20", before, after, i, target)
        return _positions(after)

    initial = positions()
    if (initial != [0, 1, 0, 0, 16384, 16384, 16384, 1, 0, 16384, 16384,
                    16384, 16384, 16384, 16384, 1, 1]
            or spec["code"] != stereo.CODE or spec["channels"] != 2
            or tuple(spec["ordinals"]) != (*bx.ORDINALS, _PAN)
            or provider.maxima[13:15] != (32768, 32768)
            or [provider.maxima[i] for i in bx.ORDINALS] + [1] != spec["maxima"]
            or list(_positions(initial)) != spec["defaults"]):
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
    moves = _sweep() if pair == 0 else islice(_sweep(), 11)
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
    if len(check) != 11 or records[:11] != check:
        raise ValueError("BX 20 paired calibration or first edits differ")
    return paired.replay(stereo, bx.compile_records, left, right, records)


def main():
    paired.build(stereo, __doc__, learn, compile_plans)


if __name__ == "__main__":
    main()
