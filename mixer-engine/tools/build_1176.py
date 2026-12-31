# SPDX-License-Identifier: GPL-2.0-only
"""Build a private Virtual 1 data directory offline from local mapper output."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop_1176 import MODULES, SPEC, checked
from legacy_1176 import Legacy1176
from legacy_1176_table import build_table
from plugin_driver import NativeInstance


class Transcript:
    """Disposable sparse memory for the mapper. No device or license state."""
    virtual = True

    def __init__(self):
        self.calls = []
        self.valid = True
        self.instance = None

    def invalidate(self):
        self.valid = False

    def create(self, **args):
        from native_chain_composer import _shadow

        if self.instance or not self.valid:
            raise ValueError("unexpected offline CREATE")
        self.remaining = 0
        if args.get("render_id") == 2248:
            from desktop_classics import Paired, check_ampeg_page

            route = tuple(args["input_pair"])
            self.ampeg_stereo = route in Paired.PAIRS
            if not self.virtual or not args.get("stage") or (not self.ampeg_stereo and route != (24, 32)):
                raise ValueError("unexpected Ampeg route")
            check_ampeg_page(0, args["commands"], stereo=self.ampeg_stereo)
            self.remaining = 2
            self.rows = args["private_rows"]
        self.instance = NativeInstance(1, 1, 2)
        self.live = False
        self.memory = _shadow(args["commands"])
        self.calls.append(["create", dict(args, resources=[h.hex() for h in args["resources"]])])
        return self.instance

    def service(self, instance, *, writes=(), read=None):
        from native_chain_composer import _shadow

        if not self.valid or instance is not self.instance:
            raise ValueError("unexpected offline SERVICE")
        if writes:
            if read is not None or (not self.live and not self.remaining):
                raise ValueError("unexpected offline edit")
            if self.remaining:
                from desktop_classics import check_ampeg_page
                from native_carrier import check

                check_ampeg_page(3 - self.remaining, writes, stereo=self.ampeg_stereo)
                check(self.rows, writes)
                self.remaining -= 1
            self.memory.update(_shadow(writes))
            self.calls.append(["write", writes])
            return ()
        if self.remaining:
            raise ValueError("incomplete offline initialization")
        row, start, count = read
        words = tuple(self.memory.get((row, i), 0) for i in range(start, start + count))
        self.calls.append(["read", row, start, words])
        return words

    def start(self, instance):
        if instance is not self.instance or self.live or self.remaining:
            raise ValueError("unexpected offline START")
        self.live = True
        self.calls.append(["start"])

    def destroy(self, instance):
        if instance is not self.instance or not self.live:
            raise ValueError("unexpected offline DESTROY")
        self.instance = None


def offline_session(provider, render_id, backend_type, *, console_input=None, record=None):
    """Load the selected slot against a new in-memory transcript."""
    from helper_tree import HelperTree
    from plugin_publication import Publisher
    from plugin_transactions import PluginTransactions
    from state_tree import StateTree

    slot = provider.slot
    stereo = len(getattr(provider, "channels", (0,))) == 2
    state = StateTree()
    virtual = console_input is None
    if virtual:
        record = True
    elif type(record) is not bool:
        raise ValueError("select the physical record tap explicitly")
    for field, value in (("Stereo", stereo), ("RecordPreEffects", not record)):
        state.add_runtime_property(slot.rsplit("/effects/", 1)[0] + "/" + field,
                                   {"type": "bool", "value": value})
    for field, kind, value in (("EffectName", "string", ""), ("EffectInstance", "pointer", 0),
                               ("Power", "bool", False), ("Latency", "int", 0), ("Status", "string", "")):
        state.add_runtime_property(slot + "/" + field, {"type": kind, "value": value})
    pub = Publisher(state, HelperTree(), owner="offline-plan")
    driver = Transcript()
    driver.virtual = virtual
    route = dict(record=True, virtual=True) if virtual else dict(console_input=console_input, record=record)
    backend = backend_type(pub, driver, provider, render_id=render_id,
                           session_valid=lambda: driver.valid, **route)
    tx = PluginTransactions(pub, backend)

    def confirm(result):
        if not result.committed or result.quarantined or not driver.valid:
            raise ValueError(result.detail or "offline transaction failed")

    confirm(tx.load(slot, provider.name))
    return state, driver, tx, confirm


def legacy_entry(module_store):
    entries = json.loads((module_store / "manifest.json").read_bytes())["plugins"]
    entry, = (e for e in entries if e["render_id"] == 2054)
    if entry["sha256"] != "c3bfd937c0224d9c4c4ee04516951d06462c50f0bd47df1afc6bce48e0703001":
        raise ValueError("unsupported Legacy DLL")
    return entry


def compile_data(path, module_store, dsp):
    import native_carrier
    from plugin_twin_mkii import VIRTUAL_SLOT, TwinMonoInsert, mono_provider

    native_carrier.DSPDIR = str(dsp)
    entry = legacy_entry(module_store)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    provider = mono_provider(path, digest, entry, module_store / "modules", virtual=True)
    _, driver, tx, confirm = offline_session(provider, 2054, TwinMonoInsert)
    for index, value in ((1, .25), (0, .875)):
        confirm(tx.control(VIRTUAL_SLOT, f"parameters/{index}/NormalizedValue", value))
    # The sweep consumes the transcript. Save the two-edit startup first.
    startup = json.dumps(driver.calls, sort_keys=True, separators=(",", ":")).encode()
    checked("startup.json", startup)
    table = build_table(Legacy1176(tx, VIRTUAL_SLOT), driver)
    confirm(tx.unload(VIRTUAL_SLOT))
    return {"startup.json": startup, "legacy1176.bin": checked("legacy1176.bin", table)}


def main():
    if not os.getuid() or os.getuid() != os.geteuid():
        raise PermissionError("compile as the desktop user")
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("bundle", "sdk", "spec", "module-store", "dsp", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("choose a new output directory")
    if hashlib.sha256(args.sdk.read_bytes()).hexdigest() != (
            "6ce5e63fc5153f215d4329c6b611ddabe148a28fe8d7989035e06c6c23c15cac"):
        raise ValueError("unsupported UAD2SDK.dll")
    os.environ["OA_UAD_SDK"] = str(args.sdk.resolve())
    os.environ["OA_MODULE_STORE"] = str(args.module_store.resolve() / "modules")
    files = {SPEC: checked(SPEC, args.spec.read_bytes())}
    for digest in MODULES:
        name = digest + ".bill"
        files[name] = checked(name, (args.module_store / "modules" / name).read_bytes())
    # Keep provider caches out of the user's mapper directory.
    with tempfile.TemporaryDirectory() as work:
        path = Path(work) / args.bundle.name
        path.write_bytes(args.bundle.read_bytes())
        files.update(compile_data(path, args.module_store.resolve(), args.dsp.resolve()))
    args.out.mkdir(mode=0o700)
    for name, data in files.items():
        with (args.out / name).open("xb") as target:
            target.write(data)


if __name__ == "__main__":
    main()
