# SPDX-License-Identifier: GPL-2.0-only
"""Compile one private 48 kHz insert startup shared by Twin MkII DUO inputs 1 and 2.

Run offline with --bundle (mono mapper JSON), --module-store (oa-assets DSP
directory), --dsp (strip Bills), --mode (mon or rec) and --out (new directory).
No controls, SDK, board authorization or device access are needed to compose it.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import native_carrier
from desktop_1176 import INPUT_STARTUPS, MODULES, checked
from native_profiled_carrier_provider import ProfiledCarrierProvider
from plugin_twin_mkii import LEGACY_1176LN, TwinMonoInsert, _checked_bundle
from tools.build_1176 import legacy_entry, offline_session


MODES = tuple(key.removeprefix("1176-") for key in INPUT_STARTUPS)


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


def main():
    if not os.getuid() or os.getuid() != os.geteuid():
        raise PermissionError("compile as the desktop user")
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("bundle", "module-store", "dsp", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--mode", required=True, choices=MODES)
    args = parser.parse_args()
    files = compile_data(args.bundle, args.module_store, args.dsp, args.mode)
    args.out.mkdir(mode=0o700)
    for name, data in files.items():
        with (args.out / name).open("xb") as target:
            target.write(data)


if __name__ == "__main__":
    main()
