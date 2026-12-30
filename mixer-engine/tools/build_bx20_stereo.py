# SPDX-License-Identifier: GPL-2.0-only
"""Build a private, offline BX 20 stereo Virtual 1/2 and 3/4 rehearsal."""
from dataclasses import replace
from itertools import islice
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bx20_stereo as stereo
from tools import build_virtual as v
from tools import compile_bx20 as bx
from native_profiled_carrier_provider import StereoProfiledCarrierProvider
from native_chain_composer import compose, MON_TAP, RECORD_TAP
from plugin_delay import InputLatency, plan_compensation
from plugin_twin_mkii import _checked_bundle, _VerifiedInsert

PAIRS = ("12", "34")


def mapped(path, digest, entry, modules, index):
    data = _checked_bundle(path, digest, entry, "stereo", 2)
    desc = data["descriptor"]
    if (any(desc[k] != [2, 2] for k in ("normalized_io", "host_requested_io", "io"))
            or desc["configured_input_channels"] != 2 or desc["block_size"] != 32
            or desc["latency_samples"] != 974 or desc["load_units"] != 3621
            or not data["profile"]["stereo_channel_request"]):
        raise ValueError("unexpected BX 20 stereo descriptor")
    return StereoProfiledCarrierProvider(path, index, data=data, module_store=modules)


class Rehearsal(_VerifiedInsert):
    def __init__(self, publisher, driver, provider, *, render_id, session_valid, record, virtual):
        if (type(driver) is not v.Transcript or render_id != 2181 or not record or not virtual
                or provider.channels not in ((14, 15), (16, 17))):
            raise ValueError("expected an offline BX 20 stereo pair")
        super().__init__(publisher, driver, provider, composer=compose, max_inserts=1,
                         start_staged=True, session_valid=session_valid, virtual_inputs=True,
                         stereo=True, compensation_setting="Long")

    def _compose(self, sources, channels, compensation=None, record_pre=None):
        latency = self._latency(sources)
        delay, = plan_compensation("Long", (InputLatency(channels, latency, latency, group=-1),))
        if delay.overloaded or self._record_pre(channels) or latency != 974:
            raise ValueError("unexpected BX 20 delay or tap")
        chain, args, order = super()._compose(sources, channels, delay, False)
        taps = chain.record_tap_plan(False).observations
        if (chain.render_ids != (2181,) or args["dsp"] != 1 or chain.needs_staging
                or taps[0] != (*MON_TAP, (0,)) or taps[1][:2] != (6, 4)
                or not taps[1][2][0] & RECORD_TAP):
            raise ValueError("expected one wet BX 20 on DSP 1")
        strip = (0, 7, (v.carrier.INPUT_CARRIER,))
        observations = tuple(dict.fromkeys((*chain.observations, *taps, strip)))
        args["stage"] = True
        return replace(chain, observations=observations), args, order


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
    starts = [stereo.startup(i, plan["startup.json"]) for i, plan in enumerate((left, right))]
    # Pair selection is the only permitted difference between cold recipes.
    if (starts[0][1:] != starts[1][1:] or
            dict(starts[0][0][1], input_pair=list(stereo.PAIRS[1])) != starts[1][0][1]):
        raise ValueError("BX 20 startup differs outside pair selection")
    for pair, files in enumerate((left, right)):
        calls = starts[pair]
        bank = bx.compile_records(calls, records, key=stereo.KEY)
        stereo.load_table(pair, calls, bank)
        files["controls.bin"] = bank
        if {name: v.digest(raw) for name, raw in files.items()} != stereo.files(pair, files["startup.json"]):
            raise ValueError("unexpected BX 20 stereo files")
    return left, right


def main():
    args = v.arguments(__doc__, (stereo.KEY,), "out")
    store, dsp = args.module_store.resolve(), args.dsp.resolve()
    with tempfile.TemporaryDirectory() as work:
        path = Path(work) / args.bundle.name
        path.write_bytes(args.bundle.read_bytes())
        plans = compile_plans(learn(path, store, dsp, 0), learn(path, store, dsp, 1))
    args.out.mkdir(mode=0o700)
    for name, files in zip(PAIRS, plans):
        target = args.out / name
        target.mkdir(mode=0o700)
        for file, data in files.items():
            with (target / file).open("xb") as handle:
                handle.write(data)
        print(stereo.KEY, name, v.digest(files["startup.json"]), v.digest(files["controls.bin"]))


if __name__ == "__main__":
    main()
