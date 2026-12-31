# SPDX-License-Identifier: GPL-2.0-only
"""Shared offline validation and publication of two paired Virtual recipes."""
from dataclasses import replace
from pathlib import Path
import tempfile

from tools import build_virtual as v
from native_profiled_carrier_provider import StereoProfiledCarrierProvider
from native_chain_composer import compose, MON_TAP, RECORD_TAP
from plugin_delay import InputLatency, plan_compensation
from plugin_twin_mkii import _checked_bundle, _VerifiedInsert

PAIRS = ("12", "34")


def mapped(path, digest, entry, modules, index, *, latency, load):
    data = _checked_bundle(path, digest, entry, "stereo", 2)
    desc = data["descriptor"]
    if (any(desc[k] != [2, 2] for k in ("normalized_io", "host_requested_io", "io"))
            or desc["configured_input_channels"] != 2 or desc["block_size"] != 32
            or desc["latency_samples"] != latency or desc["load_units"] != load
            or not data["profile"]["stereo_channel_request"]):
        raise ValueError("unexpected stereo descriptor")
    return StereoProfiledCarrierProvider(path, index, data=data, module_store=modules)


class Rehearsal(_VerifiedInsert):
    effect_id: int
    latency: int
    setting: str

    def __init__(self, publisher, driver, provider, *, render_id, session_valid, record, virtual):
        if (type(driver) is not v.Transcript or render_id != self.effect_id or not record or not virtual
                or provider.channels not in ((14, 15), (16, 17))):
            raise ValueError("expected an offline stereo pair")
        super().__init__(publisher, driver, provider, composer=compose, max_inserts=1,
                         start_staged=True, session_valid=session_valid, virtual_inputs=True,
                         stereo=True, compensation_setting=self.setting)

    def _compose(self, sources, channels, compensation=None, record_pre=None):
        latency = self._latency(sources)
        delay, = plan_compensation(self.setting, (InputLatency(channels, latency, latency, group=-1),))
        if delay.overloaded or self._record_pre(channels) or latency != self.latency:
            raise ValueError("unexpected delay or tap")
        chain, args, order = super()._compose(sources, channels, delay, False)
        taps = chain.record_tap_plan(False).observations
        if (chain.render_ids != (self.effect_id,) or args["dsp"] != 1
                or chain.needs_staging != (self.effect_id == 2248)
                or taps[0] != (*MON_TAP, (0,)) or taps[1][:2] != (6, 4)
                or not taps[1][2][0] & RECORD_TAP):
            raise ValueError("expected one wet effect on DSP 1")
        strip = (0, 7, (v.carrier.INPUT_CARRIER,))
        extra = v.ampeg_observations(chain) if chain.needs_staging else ()
        observations = tuple(dict.fromkeys((*chain.observations, *extra, *taps, strip)))
        args["stage"] = True
        return replace(chain, observations=observations), args, order


def replay(stereo, compile_records, left, right, records):
    """Only pair selection may differ. Replay the full sweep against both startups."""
    starts = [stereo.startup(i, files["startup.json"]) for i, files in enumerate((left, right))]
    if (starts[0][1:] != starts[1][1:] or
            dict(starts[0][0][1], input_pair=list(stereo.PAIRS[1])) != starts[1][0][1]):
        raise ValueError("stereo startup differs outside pair selection")
    for pair, files in enumerate((left, right)):
        calls = starts[pair]
        bank = compile_records(calls, records, key=stereo.KEY)
        stereo.load_table(pair, calls, bank)
        files["controls.bin"] = bank
        if {name: v.digest(raw) for name, raw in files.items()} != stereo.files(pair, files["startup.json"]):
            raise ValueError("unexpected stereo files")
    return left, right


def build(stereo, description, learn, compile_plans):
    args = v.arguments(description, (stereo.KEY,), "out")
    publish(args, stereo, learn, compile_plans)


def publish(args, stereo, learn, compile_plans):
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
