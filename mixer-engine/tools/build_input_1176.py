# SPDX-License-Identifier: GPL-2.0-only
"""Compile one private 48 kHz insert startup shared by Twin MkII DUO inputs 1 and 2.

Run offline with --bundle (mono mapper JSON), --module-store (oa-assets DSP
directory), --dsp (strip Bills), --mode (mon or rec) and --out (new directory).
By default this builds 1176LN Legacy. For an ordinary 88RS insert supply
--key neve88 or neve88legacy and --virtual pointing at the matching pinned
mono profile (startup.json and controls.bin). To verify all physical edits
also supply --sdk and --capture (new private JSONL file). No device access.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import native_carrier
from desktop_1176 import INPUT_STARTUPS, MODULES, checked
from native_profiled_carrier_provider import ProfiledCarrierProvider
from plugin_twin_mkii import LEGACY_1176LN, TwinMonoInsert, _checked_bundle
from tools.build_1176 import legacy_entry, offline_session


MODES = tuple(key.removeprefix("1176-") for key in INPUT_STARTUPS if key.startswith("1176-"))


class StartupOnly(ProfiledCarrierProvider):
    """Only static startup observations. Never learn, publish or warm controls."""

    def reset(self):
        if self.state is not None or self.cap is not None:
            raise ValueError("expected an unused carrier")

    def _parameters(self):
        return ()


def startup(provider, index, mode):
    if mode not in MODES or type(index) is not int or index not in (0, 1):
        raise ValueError("expected mon or rec on input 1 or 2")
    _, driver, tx, confirm = offline_session(provider, LEGACY_1176LN, TwinMonoInsert,
                                            console_input=index, record=mode == "rec")
    calls = driver.calls
    confirm(tx.unload(provider.slot))
    if driver.instance is not None or calls[0][1]["input_pair"] != (index, 32):
        raise ValueError("unexpected mono route or release")
    # DESTROY belongs to the lease owner. Export only CREATE through live checks.
    return calls


def compile_data(path, module_store, dsp, mode):
    native_carrier.DSPDIR = str(dsp)
    entry = legacy_entry(module_store)
    data = _checked_bundle(path, hashlib.sha256(path.read_bytes()).hexdigest(), entry, "mono", 1)
    first, second = (startup(StartupOnly(path, index, data=data, module_store=module_store / "modules"),
                             index, mode) for index in (0, 1))
    # SYNCH is the sole per-input field. Require byte-identical startup otherwise.
    second[0][1]["input_pair"] = first[0][1]["input_pair"]
    if second != first:
        raise ValueError("input plans differ beyond SYNCH")
    raw = json.dumps(first, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    if hashlib.sha256(raw).hexdigest() != INPUT_STARTUPS["1176-" + mode]:
        raise ValueError("unsupported input startup")
    files = {"startup.json": raw}
    for digest in MODULES:
        name = digest + ".bill"
        files[name] = checked(name, (module_store / "modules" / name).read_bytes())
    return files


def compile_neve(key, path, module_store, dsp, mode, virtual, *, capture_path=None):
    import desktop_classics
    import neve_table
    from tools import build_virtual as v

    class InputRehearsal(v.Rehearsal):
        console_effects = (2080, 2190)

    def mapper(bundle, digest, entry, modules, index):
        data = _checked_bundle(bundle, digest, entry, "mono", 1)
        return StartupOnly(bundle, index, data=data, module_store=modules)

    if key not in ("neve88legacy", "neve88") or mode not in MODES:
        raise ValueError("expected a mono 88RS and mon or rec")
    calls = desktop_classics.startup(key, (virtual / "startup.json").read_bytes())
    bank = (virtual / "controls.bin").read_bytes()
    spec = json.loads((v.ROOT / "vst3/classics.json").read_bytes())[key]
    entry = v.checked_entry(json.loads((module_store / "manifest.json").read_bytes()), key, spec)
    first = None
    for index in (0, 1):
        provider = v.check_inputs(path, entry, module_store, dsp, mapper=mapper, index=index)
        _, driver, tx, confirm = offline_session(provider, spec["id"], InputRehearsal,
                                                console_input=index, record=mode == "rec")
        confirm(tx.unload(provider.slot))
        recipe = driver.calls[0][1]
        if driver.instance is not None or recipe["input_pair"] != (index, 32):
            raise ValueError("unexpected mono input or release")
        table = neve_table.load_input_table(
            bank, desktop_classics.PROFILES[key].controls, key=key, startup=calls,
            physical=json.loads(v.encoded(driver.calls)))
        if (driver.memory.get((1, 4), 0) != (4 if mode == "mon" else 0)
                or any(driver.memory.get((r, o+i)) != w for r, o, data in table.observations
                       for i, w in enumerate(data))):
            raise ValueError("relocated 88RS observations or tap differ")
        if first is None:
            first = driver.calls
        else:
            recipe["input_pair"] = first[0][1]["input_pair"]
            if driver.calls != first:
                raise ValueError("88RS inputs differ beyond SYNCH")
    files = v.module_files(first[0][1], provider, module_store)
    files["startup.json"] = v.encoded(first)
    if v.digest(files["startup.json"]) != INPUT_STARTUPS[f"{key}-{mode}"]:
        raise ValueError("unsupported physical 88RS startup")
    if capture_path is not None:
        from tools.compile_neve import capture, verify_input_records

        # Use the full provider, including a fresh emulator and the physical
        # channel's real parameter metadata. Keep sidecar caches private.
        index = 0 if mode == "rec" else 1
        with tempfile.TemporaryDirectory() as work:
            copied = Path(work) / path.name
            copied.write_bytes(path.read_bytes())
            provider = v.check_inputs(copied, entry, module_store, dsp, index=index)
            state, driver, tx, confirm = offline_session(provider, spec["id"], InputRehearsal,
                                                        console_input=index, record=mode == "rec")
            physical = json.loads(v.encoded(driver.calls))
            if physical[0][1]["input_pair"] != [index, 32]:
                raise ValueError("unexpected physical sweep lane")
            physical[0][1]["input_pair"][0] = 0
            if v.encoded(physical) != files["startup.json"]:
                raise ValueError("physical mapper startup differs")
            records = list(capture(key, provider, state, driver, tx, confirm, switch_row=26))
            confirm(tx.unload(provider.slot))
            verify_input_records(key, table, physical, records)
        with capture_path.open("xb") as output:
            for record in records:
                output.write(v.encoded(record) + b"\n")
    return files


def main():
    if not os.getuid() or os.getuid() != os.geteuid():
        raise PermissionError("compile as the desktop user")
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("bundle", "module-store", "dsp", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--mode", required=True, choices=MODES)
    parser.add_argument("--key", choices=("1176", "neve88", "neve88legacy"), default="1176")
    parser.add_argument("--virtual", type=Path)
    parser.add_argument("--capture", type=Path)
    parser.add_argument("--sdk", type=Path)
    args = parser.parse_args()
    if args.capture is not None or args.sdk is not None:
        from tools import build_virtual as v

        if args.key == "1176" or args.capture is None or args.sdk is None:
            parser.error("--capture and --sdk together require an 88RS key")
        if v.digest(args.sdk.read_bytes()) != v.SDK or "prove_sdk_constructor" in sys.modules:
            raise ValueError("expected the pinned SDK in a fresh compiler process")
        os.environ["OA_UAD_SDK"] = str(args.sdk.resolve())
        os.environ["OA_MODULE_STORE"] = str(args.module_store.resolve() / "modules")
    if args.key == "1176":
        if args.virtual is not None:
            parser.error("--virtual applies only to the 88RS")
        files = compile_data(args.bundle, args.module_store, args.dsp, args.mode)
    else:
        if args.virtual is None:
            parser.error("--virtual must name the matching 88RS profile")
        files = compile_neve(args.key, args.bundle, args.module_store, args.dsp, args.mode, args.virtual,
                             capture_path=args.capture)
    args.out.mkdir(mode=0o700)
    for name, data in files.items():
        with (args.out / name).open("xb") as target:
            target.write(data)


if __name__ == "__main__":
    main()
