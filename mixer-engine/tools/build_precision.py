# SPDX-License-Identifier: GPL-2.0-only
"""Build a private Precision Mix Rack Virtual rehearsal from local UAD 12.0.0.602.

Run with --key, --bundle, --module-store, --sdk, --dsp and --out as for
build_virtual. A stereo key produces both aligned pairs. No device I/O.
The board checks the registry family afresh at CREATE. Neither the catalog
ID nor that family replaces the immutable runtime directory member.
"""
from functools import partial
import json
from pathlib import Path
import sys
import tempfile
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import desktop_classics
import grid_stereo
import grid_table
from native_profiled_carrier_provider import ProfiledCarrierProvider, StereoProfiledCarrierProvider
from plugin_license import MANIFEST_FORMAT, _licence_id
from tools import build_stereo as paired, build_virtual as v, compile_grid as grid


class Title(NamedTuple):
    name: str
    plugin_id: str
    vst: str
    catalog: int
    descriptor: int
    dll: str
    load: tuple
    defaults: tuple


_REGISTRY = {"id": 185, "renderid": 2064, "title": "UAD Precision Mix Rack Collection",
             "vstids": ["20AU", "51AU", "80AU", "30AU", "70AU"]}
TITLES = {
    "pchannel": Title(
        "UAD Precision Channel Strip", "uaudio_precision_channel_strip", "80AU", 2187, 2062,
        "f916777e674fb7aa390d7806af1c9275f9ffb298b85d061573b1493b277e49d0", (224, 218),
        (16384, 3286, 0, 1, 16384, 9558, 3274, 1, 16384, 16513, 10365, 1, 16384, 22899, 3545, 1,
         16384, 29479, 0, 1, 1, 16384, 0, 1, 16384, 0, 9863, 0, 1, 1, 16384, 1)),
    "pdelay": Title(
        "UAD Precision Delay Mod", "uaudio_precision_delay_mod", "20AU", 2188, 2063,
        "ef28c80fc641692524a77cc558d904525ed5c910cf59ae9e224074b83c2fd045", (366, 359),
        (0, 0, 0, 4096, 6553, 0, 17929, 1638, 1, 22560, 6704, 26465, 22713, 0, 0, 0, 0, 16384, 1, 0)),
    "pdelayl": Title(
        "UAD Precision Delay Mod L", "uaudio_precision_delay_mod_l", "51AU", 2188, 2063,
        "43ce7342b43057decc0d42dda0d1f21323ee948975cb55dfec7905e139a781d7", (366, 359),
        (0, 0, 0, 10922, 16384, 0, 0, 0, 1, 26050, 6704, 26465, 26461, 0, 0, 0, 0, 16384, 1, 0)),
    "preflect": Title(
        "UAD Precision Reflection Engine", "uaudio_precision_reflection_eng", "30AU", 2189, 2061,
        "6ac7401b03df2cc3dd4608c0b47f42bbfa4c13e588da8277f44aaae9215a691e", (355, 359),
        (6, 6553, 26007, 17858, 26465, 30310, 0, 0, 0, 0, 16384, 1, 0)),
}


def checked_entry(manifest, key, spec):
    title = TITLES[grid_table.PRECISION_STEREO.get(key, key)]
    if manifest.get("format") != MANIFEST_FORMAT:
        raise ValueError("expected oa-assets DSP manifest")
    entry, = (item for item in manifest["plugins"] if item["name"] == title.name
              or item["plugin_id"] == title.plugin_id or title.vst in item["vst_ids"])
    if (entry["name"] != title.name or entry["plugin_id"] != title.plugin_id
            or entry["vst_ids"] != [title.vst] or entry["ua_xml"] != [_REGISTRY]
            or entry["render_id"] != title.catalog or entry["sha256"] != title.dll
            or _licence_id(entry) != 2064 or spec["title"] != title.name
            or spec["id"] != title.descriptor):
        raise ValueError("wrong Precision catalog entry, title, DLL or board family")
    return entry


def resume_eq(cap):
    """Resume the five EQ blocks omitted by the generic DynamicsParamBlock startup."""
    defaults = TITLES["pchannel"].defaults
    # The original public getter routes the four controls per band to
    # distinct embedded blocks. The last one also owns EQ Ena and EQ Lvl.
    bands = tuple(cap.parent + offset for offset in (0x550, 0x698, 0x7e0, 0x928, 0xa70))
    routes = {i: (bands[min(i // 4, 4)], i - min(i // 4, 4) * 4) for i in range(22)}
    routes.update({i: (cap.this, i - 22) for i in range(22, 32)})
    if (cap.routes != routes or cap.this != cap.parent + 0xcc8
            or cap.defaults_values != defaults or cap.shadow[12] != 101 or cap.shadow[115] != 101
            or any(cap.rq(band) != 0x1802d4bf8 for band in bands)
            or cap.rq(cap.rq(bands[0]) + 0x38) != 0x1800d98e0):
        raise ValueError("unexpected Precision Channel Strip EQ routing or startup")
    cap.phase = "original_resume"
    for band in bands:
        cap.call(cap.rq(cap.rq(band) + 0x38), band)
    # Resume leaves the section dry until the original setter republishes
    # the loaded EQ Ena value. Never supply coefficients or change a preset.
    actual, shadow = cap.set_control(20, defaults[20])
    if (actual != defaults[20] or tuple(cap.read_values()) != defaults
            or (shadow[12], shadow[115]) != (111, 111)
            or (shadow[13], shadow[14]) != (0x3f800000, 0)
            or any(shadow[i] != 0 for i in range(75, 115, 8))):
        raise ValueError("Precision Channel Strip EQ did not resume at the factory setting")


def channel_capture(profile):
    from generic_capture import GenericCapture
    from prove_sdk_constructor import SDK

    # Physical startup also executes original code, even without an edit sweep.
    if not SDK.is_file() or v.digest(SDK.read_bytes()) != v.SDK:
        raise ValueError("use the pinned Channel Strip SDK (--sdk and --capture on physical inputs)")
    cap = GenericCapture(profile, auto_start=False)
    cap.start()
    resume_eq(cap)
    return cap


class ChannelControls:
    """Keep live mapper rehearsals and any rebuilt emulator on the same EQ startup."""

    def _capture(self, values=None):
        cap = self.__dict__.pop("_initial_capture", None) or channel_capture(self.profile)
        if values is not None:
            for index, (default, value) in enumerate(zip(cap.defaults_values, values, strict=True)):
                if value != default:
                    cap.set_control(index, value)
        return cap


class MonoChannel(ChannelControls, ProfiledCarrierProvider):
    pass


class StereoChannel(ChannelControls, StereoProfiledCarrierProvider):
    pass


def mapped(path, digest, entry, modules, index, *, key, startup_only=False):
    """Use only the original runtime descriptor, including the 2/2 DSP on mono."""
    stereo = key in grid_table.PRECISION_STEREO
    base = grid_table.PRECISION_STEREO.get(key, key)
    title = TITLES[base]
    raw = path.read_bytes()
    data = json.loads(raw)
    desc, dll, profile = data["descriptor"], data["dll"], data["profile"]
    channels = 2 if stereo else 1
    hashes = {m["sha256"] for m in entry["modules"]}
    if (v.digest(raw) != digest or data["schema"] != "openapollo-profiled-runtime-bundle/1"
            or data["status"] != "pass" or data["layout"] != ("stereo" if stereo else "mono")
            or data["carrier_channels"] != channels or desc["hardware_executed"] is not False
            or desc["configured_input_channels"] != channels or desc["sample_rate"] != 48000
            or desc["block_size"] != 32 or desc["io"] != [2, 2]
            or any(desc[k] != [channels, channels] for k in ("normalized_io", "host_requested_io"))
            or profile["stereo_channel_request"] is not stereo or desc["load_units"] != title.load[stereo]
            or desc["latency_samples"] != 0 or data["latency_source"] != "plugin"
            or data["name"] != title.name or desc["plugin"] != title.name or entry["name"] != title.name
            or profile["name"] != title.name or desc["render_id"] != title.descriptor
            or dll["sha256"] != title.dll or dll != profile["dll"] or desc["plugin_sha256"] != title.dll
            or not desc["resources"] or any(m["sha256"] not in hashes for m in desc["resources"])
            or data["parameter_maxima"] != [32768] * len(title.defaults)
            or tuple(data["startup"]["integer_values"]) != title.defaults
            or v.digest(Path(dll["path"]).read_bytes()) != title.dll):
        raise ValueError("unexpected Precision runtime or defaults")
    if title.descriptor == 2063:
        times = tuple(t["console_trimmed"] for t in data["startup"]["formatted"][3:5])
        if times != (("125 ms", "200 ms") if base == "pdelay" else ("1.00 s", "1.50 s")):
            raise ValueError("wrong Delay Mod edition")
    data["_sha256"] = digest
    provider = StereoProfiledCarrierProvider if stereo else ProfiledCarrierProvider
    if base == "pchannel":
        # Derive the new carrier from the verified original event stream.
        cap = channel_capture(profile)
        source = data["startup"]
        if (cap.defaults != {int(k, 0): w for k, w in source["shadow"].items()}
                or v.encoded(cap.startup_events) != v.encoded(source["events"])):
            raise ValueError("Precision Channel Strip source startup differs")
        data["startup"] = dict(source, events=cap.events.copy(),
                               shadow={hex(k): w for k, w in cap.shadow.items()})
        provider = StereoChannel if stereo else MonoChannel
    if startup_only:
        from tools.build_input_1176 import StartupOnly
        if stereo:
            raise ValueError("physical rehearsal requires mono")
        provider = StartupOnly
    result = provider(path, index, data=data, module_store=modules)
    if base == "pchannel" and not startup_only:
        result._initial_capture = cap
    return result


def learn(key, path, store, dsp, pair=None):
    base = grid_table.PRECISION_STEREO.get(key, key)
    title = TITLES[base]
    spec = json.loads((v.ROOT / "vst3/classics.json").read_bytes())[key]
    entry = checked_entry(json.loads((store / "manifest.json").read_bytes()), key, spec)

    class Stereo(paired.Rehearsal):
        effect_id = title.descriptor
        latency = 0
        setting = "Medium"

    if pair is None:
        catalog, index, session = desktop_classics, key, v.Rehearsal
    else:
        catalog, index, session = grid_stereo.for_key(key), pair, Stereo
    profile = catalog.PROFILES[index]
    if (profile.board_id != _licence_id(entry) or profile.render_id != title.descriptor
            or profile.code != spec["code"] or spec.get("channels", 1) != (1 if pair is None else 2)):
        raise ValueError("unmatched Precision profile")
    provider = v.check_inputs(path, entry, store, dsp, mapper=partial(mapped, key=key),
                              index=16 if pair == 1 else 14)
    state, driver, tx, confirm = v.offline_session(provider, title.descriptor, session)
    startup = v.encoded(driver.calls)
    calls = catalog.startup(index, startup)
    files = v.module_files(calls[0][1], provider, store)
    groups = tuple(g.indices for g in grid_table.layout_for(key).groups)
    hidden = {i: (32768, value) for i, value in enumerate(title.defaults) if i not in spec["ordinals"]}
    records = list(grid.capture_session(key, spec, groups, startup, provider, state, driver, tx, confirm,
                                        hidden=hidden))
    bank = grid.compile_records(key, spec, calls, records)
    catalog.load_table(index, calls, bank)
    files.update({"startup.json": startup, "controls.bin": bank})
    return files, records


def main():
    args = v.arguments(__doc__, (*TITLES, *grid_table.PRECISION_STEREO), "out")
    store, dsp = args.module_store.resolve(), args.dsp.resolve()
    with tempfile.TemporaryDirectory() as work:
        path = Path(work) / args.bundle.name
        path.write_bytes(args.bundle.read_bytes())
        if args.key in TITLES:
            plans = [(args.out, learn(args.key, path, store, dsp)[0])]
        else:
            left, records = learn(args.key, path, store, dsp, 0)
            right, check = learn(args.key, path, store, dsp, 1)
            if not records or records != check:
                raise ValueError("Precision paired responses differ")
            plans = [(args.out / "12", left), (args.out / "34", right)]
    args.out.mkdir(mode=0o700)
    for target, files in plans:
        if target != args.out:
            target.mkdir(mode=0o700)
        for name, data in files.items():
            with (target / name).open("xb") as handle:
                handle.write(data)


if __name__ == "__main__":
    main()
