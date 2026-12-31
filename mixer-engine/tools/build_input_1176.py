# SPDX-License-Identifier: GPL-2.0-only
"""Compile one private 48 kHz insert startup shared by Twin MkII DUO inputs 1 and 2.

Run offline with --bundle (mono mapper JSON), --module-store (oa-assets DSP
directory), --dsp (strip Bills), --mode (mon or rec) and --out (new directory).
By default this builds 1176LN Legacy. For another pinned mono title supply
--key and --virtual pointing at the matching pinned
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


KEYS = tuple(k.removesuffix("-rec") for k in INPUT_STARTUPS if k.endswith("-rec"))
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


def capture_classic(key, spec, provider, state, driver, tx, confirm):
    """Exercise all native setters alone, then against other edited values."""
    from tools import build_virtual as v

    def positions():
        return [round(state.get_value(f"{provider.slot}/parameters/{i}/NormalizedValue") * top)
                for i, top in enumerate(provider.maxima)]

    ids = spec["ordinals"]
    initial = before = positions()
    if ([initial[i] for i in ids] != spec["defaults"]
            or [provider.maxima[i] for i in ids] != spec["maxima"]):
        raise ValueError("unexpected physical class positions")
    changes = [(i, 0 if default else top) for i, (default, top)
               in enumerate(zip(spec["defaults"], spec["maxima"]))]
    restore = list(enumerate(spec["defaults"]))
    isolated = [step for pair in zip(changes, restore) for step in pair]
    for index, value in (*isolated, *changes, *reversed(restore)):
        ordinal = ids[index]
        driver.calls.clear()
        field = f"parameters/{ordinal}/NormalizedValue"
        confirm(tx.control(provider.slot, field, value / provider.maxima[ordinal]))
        after = positions()
        v.check_change(key, before, after, ordinal, value)
        yield index, tuple(after[j] for j in ids), driver.calls.copy()
        before = after
    if initial != before:
        raise ValueError("incomplete physical factory restore")


def verify_classic(table, records):
    from tools.compile_classic import _readback

    for index, values, calls in records:
        target = (*values, *([0] * (len(table.values) - len(values))))
        if [i for i, x in enumerate(target) if x != table.values[i]] != [index]:
            raise ValueError("unexpected physical knob")
        split, = (i for i, call in enumerate(calls) if call[0] == "write")
        edit = table.plan(target)
        if (edit is None or edit.words != tuple(calls[split][1])
                or edit.before != _readback(calls[:split])):
            raise ValueError(f"physical mapper transaction differs at {index}")
        table.commit(edit, _readback(calls[split+1:]))


def compile_mono(key, path, module_store, dsp, mode, virtual, *, capture_path=None):
    from functools import partial
    import desktop_classics
    from tools import build_precision, build_virtual as v

    def mapper(bundle, digest, entry, modules, index):
        data = _checked_bundle(bundle, digest, entry, "mono", 1)
        return StartupOnly(bundle, index, data=data, module_store=modules)

    if key not in KEYS or key == "1176" or mode not in MODES:
        raise ValueError("expected a mono title and mon or rec")
    calls = desktop_classics.startup(key, (virtual / "startup.json").read_bytes())
    bank = (virtual / "controls.bin").read_bytes()
    spec = json.loads((v.ROOT / "vst3/classics.json").read_bytes())[key]
    manifest = json.loads((module_store / "manifest.json").read_bytes())
    capture_mapper = {}
    if key in build_precision.TITLES:
        entry = build_precision.checked_entry(manifest, key, spec)
        mapper = partial(build_precision.mapped, key=key, startup_only=True)
        capture_mapper = {"mapper": partial(build_precision.mapped, key=key)}
    else:
        entry = v.checked_entry(manifest, key, spec)

    class InputRehearsal(v.Rehearsal):
        console_effects = (spec["id"],)

    first = None
    for index in (0, 1):
        provider = v.check_inputs(path, entry, module_store, dsp, mapper=mapper, index=index)
        _, driver, tx, confirm = offline_session(provider, spec["id"], InputRehearsal,
                                                console_input=index, record=mode == "rec")
        confirm(tx.unload(provider.slot))
        recipe = driver.calls[0][1]
        if driver.instance is not None or recipe["input_pair"] != (index, 32):
            raise ValueError("unexpected mono input or release")
        physical = json.loads(v.encoded(driver.calls))
        if key in desktop_classics.NEVE88:
            from neve_table import load_input_table
            table = load_input_table(bank, desktop_classics.PROFILES[key].controls,
                                     key=key, startup=calls, physical=physical)
        else:
            from desktop_chain import input_table
            table = input_table(key, calls, physical, bank)
        if (driver.memory.get((1, 4), 0) != (4 if mode == "mon" else 0)
                or any(driver.memory.get((r, o+i)) != w for r, o, data in table.observations
                       for i, w in enumerate(data))):
            raise ValueError("relocated physical observations or tap differ")
        if first is None:
            first = driver.calls
        else:
            recipe["input_pair"] = first[0][1]["input_pair"]
            if driver.calls != first:
                raise ValueError("physical inputs differ beyond SYNCH")
    files = v.module_files(first[0][1], provider, module_store)
    files["startup.json"] = v.encoded(first)
    if v.digest(files["startup.json"]) != INPUT_STARTUPS[f"{key}-{mode}"]:
        raise ValueError("unsupported physical mono startup")
    if capture_path is not None:
        # Use the full provider, including a fresh emulator and the physical
        # channel's real parameter metadata. Keep sidecar caches private.
        index = 0 if mode == "rec" else 1
        with tempfile.TemporaryDirectory() as work:
            copied = Path(work) / path.name
            copied.write_bytes(path.read_bytes())
            provider = v.check_inputs(copied, entry, module_store, dsp, index=index, **capture_mapper)
            state, driver, tx, confirm = offline_session(provider, spec["id"], InputRehearsal,
                                                        console_input=index, record=mode == "rec")
            physical = json.loads(v.encoded(driver.calls))
            if physical[0][1]["input_pair"] != [index, 32]:
                raise ValueError("unexpected physical sweep lane")
            physical[0][1]["input_pair"][0] = 0
            if v.encoded(physical) != files["startup.json"]:
                raise ValueError("physical mapper startup differs")
            if key in desktop_classics.NEVE88:
                from tools.compile_neve import capture, verify_records
                records = list(capture(key, provider, state, driver, tx, confirm, switch_row=26))
                verify_records(key, table, physical, records)
            else:
                records = list(capture_classic(key, spec, provider, state, driver, tx, confirm))
                verify_classic(table, records)
            confirm(tx.unload(provider.slot))
        with capture_path.open("xb") as output:
            for record in records:
                output.write(v.encoded(record) + b"\n")
    return files


# Preserve the original offline entry point.
compile_neve = compile_mono


def main():
    if not os.getuid() or os.getuid() != os.geteuid():
        raise PermissionError("compile as the desktop user")
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("bundle", "module-store", "dsp", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--mode", required=True, choices=MODES)
    parser.add_argument("--key", choices=KEYS, default="1176")
    parser.add_argument("--virtual", type=Path)
    parser.add_argument("--capture", type=Path)
    parser.add_argument("--sdk", type=Path)
    args = parser.parse_args()
    if args.capture is not None or args.sdk is not None:
        from tools import build_virtual as v

        if args.key == "1176" or args.capture is None or args.sdk is None:
            parser.error("supply both --capture and --sdk with a mono key other than 1176")
        if v.digest(args.sdk.read_bytes()) != v.SDK or "prove_sdk_constructor" in sys.modules:
            raise ValueError("expected the pinned SDK in a fresh compiler process")
        os.environ["OA_UAD_SDK"] = str(args.sdk.resolve())
        os.environ["OA_MODULE_STORE"] = str(args.module_store.resolve() / "modules")
    if args.key == "1176":
        if args.virtual is not None:
            parser.error("--virtual applies only to additional mono titles")
        files = compile_data(args.bundle, args.module_store, args.dsp, args.mode)
    else:
        if args.virtual is None:
            parser.error("--virtual must name the matching mono profile")
        files = compile_mono(args.key, args.bundle, args.module_store, args.dsp, args.mode, args.virtual,
                             capture_path=args.capture)
    args.out.mkdir(mode=0o700)
    for name, data in files.items():
        with (args.out / name).open("xb") as target:
            target.write(data)


if __name__ == "__main__":
    main()
