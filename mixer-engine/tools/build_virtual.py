# SPDX-License-Identifier: GPL-2.0-only
"""Compile a private mono Virtual 1 rehearsal. No device I/O or authorization.

Use as a normal user with --key, --bundle, --module-store (oa-assets dsp
directory including registry metadata), --sdk, --dsp (strip Bills), --out.
Desktop staging requires a separately pinned startup and control bank.
Every actual CREATE needs fresh authorization for the selected title on the device.
"""
import argparse
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "mixer-engine"))
from tools.build_1176 import Transcript, offline_session
from plugin_twin_mkii import TwinMonoInsert, VIRTUAL_SLOT, VIRTUAL_INDEX, _mapped_mono
from plugin_license import MANIFEST_FORMAT
import native_carrier as carrier


# Original Windows inputs for UAD 12.0.0.602. Family IDs do not identify
# individual variants. The class contract supplies title, ID and controls.
DLLS = {
    "ampeg": "76266b793d9d6892bd256ce22aed6ea05ea388e9f4eee630b98f42c19147ad1d",
    "moog": "45111b1215db7e36d2f60991a20580e5aaea77ebb866fb499b0e23d67c31bb40",
    "moogse": "04fa41a6c79650557a0f836987fa4afe0476b0215006f26cc6b756a685b4c298",
    "moogxl": "8d0cc4bef63c9dae16b9802f935447dbb97a71e8c4cd316dc70840207bfab6c5",
    "cs1": "d1321b09228fc8ebcd0b2bf988dadce808ea975be5be0a1e2bd920b0a5c1740c",
    "realverb": "b9c21491fb778282ce9193bbcab092be5fc5460d200d9ced882c3c1fc83e2723",
    "maag": "8719608652aa82f971c49bc59ae7d5f2f860809273a94668177855557041f61a",
    "helios": "f59f059081167c60fcac42d7077333eef0e65cfddd37548928297b701dc48ece",
    "pultecpro": "25f70a28888c1a6ba8a30d311e1bcfcf9dace27fc05f510d1a7eb0c4a05b4eb0",
    "ua610b": "a44944c6bdedf2cf7bb8f9ea52db66f5ab080bf368bcb7109cd3021f934eedf2",
    "inflator": "057f210b445db767f099aab737d9d97c331a96aa1e37bbb9d4a7d08d0f4ebdcd",
    "envolution": "8c3373eec3704c56cd05a141b9d7f73e41af3f0929d4f303893cf380e8510095",
    "raw": "ff12f57b8d2a9d195a1dfb2f63377264ad7b81775207db944ba605ac0bf29b47",
    "subsynth": "1baf60ed91b741f0c4e446864797dbaf2b3620419e5524cd787b93d0c27b46d1",
    "neve88legacy": "9c5a906846b0e41bf8e28ad300d9672ff39cdd479b7a6a084fb919bb9f90f224",
    "neve88": "bfb4373da20b3cb4aa34338c504088c9728ad3d9fafcf39cdbe0c50db0221db9",
    "eqp": "66f80bb7a4bbd6a5e0aab3b746b68db69c69503f96b4dbeebaf8af3f973d2cb9",
    "la2a": "7de7eceb327910d303a7e96ae5516a6f711a307c92334d8efc8980524a5b5418",
    "gray": "c9882026773cce3fe7955024cf09a8120430ba5cd277919f9b6ef5bffa6809a3",
    "silver": "7ced89e5821d35c86d8e75e5b5ca7f18e702f5708920ab077efa3b1f98cd5157",
    "la2": "3fd76516bc4e4312a70156f0a61a82d3b3c74f55a478b6d54817b7acc49abda5",
    "1176se": "347492af439ddfc3a6fa0f8083f05f4f72b640b9e668b4fabd98d98a95272536",
    "reva": "90f4544a5076f79fe6d1fc0a18d628d0946c033520bf872ade2c9f13499a41d5",
    "ae": "8f5e53eecc051bb515337650086924e675957d45bf5307b4abeccd521a195abc",
    "reve": "50135cf5973e9e41b83b12186d73b39ce8866b993971afedfeb5be0a2d0de9b0",
    "bx20": "d9850c7bec727a1e56d939fdedae6da1029e438772de3b53b93f8f8860303a9b",
}
SDK = "6ce5e63fc5153f215d4329c6b611ddabe148a28fe8d7989035e06c6c23c15cac"


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


class Rehearsal(TwinMonoInsert):
    """Reuse the full transaction path, restricted to disposable sparse memory."""

    def __init__(self, publisher, driver, provider, *, render_id, **kwargs):
        if type(driver) is not Transcript:
            raise ValueError("offline transcript required")
        self.virtual_effects = (render_id,)
        super().__init__(publisher, driver, provider, render_id=render_id, **kwargs)
        if render_id == 2181:
            self.compensation_setting = "Long"
        elif render_id in (2190, 2122, 2226, 2066, 2248):
            # Preserve initializers, taps and active geometry. Omit only
            # redundant restores. The Ampeg still needs two more pages.
            self.composer = partial(self.composer, compact_startup=True)

    def _staged_observations(self, chain):
        if self.render_id != 2248 or not self.virtual_inputs or not self.record:
            raise ValueError("unexpected staged rehearsal")
        return ampeg_observations(chain)


def ampeg_observations(chain):
    from native_chain_composer import _shadow

    if chain.record_tap_plan(False).observations != ((1, 4, (0,)), (6, 4, (4,))):
        raise ValueError("unexpected Ampeg taps")
    # Mapper observations skip these three scalar setter destinations.
    # Verify their initial values from the complete composed startup.
    shadow = _shadow(chain.arguments["commands"])
    return ((13, 0, tuple(shadow[13, i] for i in range(3))),)


def checked_entry(manifest, key, spec):
    if manifest.get("format") != MANIFEST_FORMAT:
        raise ValueError("expected oa-assets DSP manifest")
    entry, = (e for e in manifest["plugins"] if e["name"] == spec["title"])
    rid = spec["id"]
    if (entry["sha256"] != DLLS[key] or entry["render_id"] != rid
            or {u["renderid"] for u in entry["ua_xml"]} != {rid}):
        raise ValueError("title, DLL or board family differs from class")
    return entry


def check_inputs(path, entry, module_store, dsp, *, mapper=_mapped_mono, index=VIRTUAL_INDEX):
    raw = path.read_bytes()
    data = json.loads(raw)
    if data["dll"] != data["profile"]["dll"] or data["profile"]["name"] != entry["name"]:
        raise ValueError("control emulator DLL differs from runtime bundle")
    carrier.DSPDIR = str(dsp)
    provider = mapper(path, digest(raw), entry, module_store / "modules", index)
    # Verify resources against both the pinned DLL and the extracted Bill store.
    # Only the modules actually selected by the composer are exported.
    dll = Path(data["dll"]["path"]).read_bytes()
    for module in entry["modules"]:
        start, size = module["offset"], module["length"]
        if start < 0 or size <= 0 or start + size > len(dll) or digest(dll[start:start+size]) != module["sha256"]:
            raise ValueError("manifest module differs from pinned DLL")
    return provider


def module_files(recipe, provider, module_store):
    pins = json.loads((ROOT / "console-rs/crates/oa-assets/data/firmware-pins.json").read_bytes())
    known = {m["id"]: pin["sha256"] for m in pins["dsp_modules"] for pin in m["known"]
             if pin["uad"] == "12.0.0.602"}
    strip = [known[name] for name in carrier.STRIP_MODULES]
    required = list(dict.fromkeys(strip + [m["sha256"] for m in provider.recipe.resources]))
    if required != recipe["resources"]:
        raise ValueError("unexpected module set or order")
    files = {}
    for sha in required[len(strip):]:
        name = sha + ".bill"
        data = (module_store / "modules" / name).read_bytes()
        if digest(data) != sha:
            raise ValueError("module changed")
        files[name] = data
    return files


def batch_shape(calls, rows):
    """One complete change with pre-check and readback. Preserve repeated addresses."""
    write, = (i for i, call in enumerate(calls) if call[0] == "write")
    if not 0 < write < len(calls) - 1:
        raise ValueError("unconfirmed parameter change")
    words = calls[write][1]
    if len(words) > carrier.MAX_COMMAND_WORDS:
        raise ValueError("oversized parameter batch")
    carrier.check(rows, words)
    shape = []
    for block in carrier.blocks(words):
        row, start = block[1] >> 24, block[1] & 0xffffff
        if block[2] or (row, start) < (6, 5):
            raise ValueError("masked write or immutable route")
        shape.append((row, start, len(block) - 3))
    return shape


def check_change(key, before, after, ordinal, target):
    expected = list(before)
    expected[ordinal] = target
    # The BX 20 starts linked. Channel 1 Decay moves Channel 2 Decay
    # to the same position while Link is on. No other movement is expected.
    if key == "bx20" and ordinal == 9 and before[15] == 1:
        expected[10] = target
    # CS-1 rate/depth setters also round both hidden delay readouts.
    # Limit the movement to the captured range. The full preset,
    # including both readouts, must be restored by each sweep.
    if (key == "cs1" and ordinal in (32, 33)
            and 11528 <= after[30] <= 11533 and 11774 <= after[31] <= 11779):
        expected[30:32] = after[30:32]
    if list(after) != expected:
        raise ValueError("unexpected control position or coupling")


def examples(key, spec, provider, state, driver, tx, confirm):
    """Change and restore each control alone, then against other edited values."""
    maxima = provider.maxima
    ordinals = spec["ordinals"]
    rows = driver.calls[0][1]["private_rows"]
    result = []

    def positions():
        return [round(state.get_value(f"{VIRTUAL_SLOT}/parameters/{i}/NormalizedValue") * top)
                for i, top in enumerate(maxima)]

    initial = positions()
    if ([initial[i] for i in ordinals] != spec["defaults"]
            or [maxima[i] for i in ordinals] != spec["maxima"]):
        raise ValueError("class positions differ from mapped controls")

    def change(phase, ordinal, target):
        before = positions()
        first = len(driver.calls)
        confirm(tx.control(VIRTUAL_SLOT, f"parameters/{ordinal}/NormalizedValue", target / maxima[ordinal]))
        calls = driver.calls[first:]
        after = positions()
        check_change(key, before, after, ordinal, target)
        result.append(dict(phase=phase, ordinal=ordinal, position=target, before=before,
                           values=after, calls=calls, shape=batch_shape(calls, rows)))

    if key == "bx20":
        # Probe the latency-preserving dry mix before restoring the original
        # wet-only return. These steps require separate acoustic verification.
        change("calibrate", 7, 0)
        change("calibrate", 6, 0)
        change("wet", 6, initial[6])
        change("wet", 7, initial[7])

    targets = {}
    for i in ordinals:
        top = maxima[i]
        target = (initial[i] + 1) % (top + 1) if top <= 10 else (top // 4 if initial[i] != top // 4 else top // 2)
        targets[i] = target
        change("change", i, target)
        change("restore", i, initial[i])
        if positions() != initial:
            raise ValueError("isolated edit changed a coupled parameter")
    for i in ordinals:
        change("combine", i, targets[i])
    for i in reversed(ordinals):
        change("unwind", i, initial[i])
    if positions() != initial:
        raise ValueError("combined edits did not restore the preset")
    return result


def compile_data(key, path, module_store, dsp):
    spec = json.loads((ROOT / "vst3/classics.json").read_bytes())[key]
    entry = checked_entry(json.loads((module_store / "manifest.json").read_bytes()), key, spec)
    provider = check_inputs(path, entry, module_store, dsp)
    state, driver, tx, confirm = offline_session(provider, spec["id"], Rehearsal)
    recipe = driver.calls[0][1]
    files = module_files(recipe, provider, module_store)
    files["startup.json"] = encoded(driver.calls)
    files["descriptor.json"] = encoded(provider.data["descriptor"])
    files["entry.json"] = encoded(entry)
    files["class.json"] = encoded(spec)
    files["examples.json"] = encoded(examples(key, spec, provider, state, driver, tx, confirm))
    confirm(tx.unload(VIRTUAL_SLOT))
    if driver.instance is not None:
        raise ValueError("offline release failed")
    files["profile.json"] = encoded(dict(
        schema="open-apollo-virtual-rehearsal/1", key=key, layout="mono", sample_rate=48000,
        title=spec["title"], render_id=spec["id"], code=spec["code"],
        dll_sha256=entry["sha256"], sdk_sha256=SDK, bundle_sha256=provider.bundle_sha256,
        latency_samples=provider.descriptor_latency_samples, recipe_sha256=digest(encoded(recipe)),
        files={name: digest(raw) for name, raw in files.items()}))
    return files


def arguments(description, keys, destination, *, extra_paths=()):
    if not os.getuid() or os.getuid() != os.geteuid():
        raise PermissionError("compile as the desktop user")
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--key", required=True, choices=keys)
    for name in ("bundle", "module-store", "sdk", "dsp", destination, *extra_paths):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    if destination == "out" and args.out.exists():
        parser.error("choose a new output directory")
    if digest(args.sdk.read_bytes()) != SDK:
        raise ValueError("unsupported UAD2SDK.dll")
    # GenericCapture imports the SDK lazily. Do not silently use a caller's
    # earlier module-level SDK path if this entry point is reused in process.
    if "prove_sdk_constructor" in sys.modules:
        raise RuntimeError("run in a fresh offline compiler process")
    os.environ["OA_UAD_SDK"] = str(args.sdk.resolve())
    os.environ["OA_MODULE_STORE"] = str(args.module_store.resolve() / "modules")
    return args


def main():
    args = arguments(__doc__, DLLS, "out")
    with tempfile.TemporaryDirectory() as work:
        path = Path(work) / args.bundle.name
        path.write_bytes(args.bundle.read_bytes())
        files = compile_data(args.key, path, args.module_store.resolve(), args.dsp.resolve())
    args.out.mkdir(mode=0o700)
    for name, data in files.items():
        with (args.out / name).open("xb") as target:
            target.write(data)
    print(args.key, digest(files["profile.json"]))


if __name__ == "__main__":
    main()
