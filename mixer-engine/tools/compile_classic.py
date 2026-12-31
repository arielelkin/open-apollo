# SPDX-License-Identifier: GPL-2.0-only
"""Learn the four Teletronix control tables offline and replay every edit."""
import json
from pathlib import Path
import random
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import build_virtual as v

KEYS = ("la2a", "gray", "silver", "la2")


def sweep(key, spec):
    defaults, maxima = spec["defaults"], spec["maxima"]

    def knob(index):
        for cell in range(513):
            default = defaults[index]
            yield index, default if cell == (default + 32) // 64 else cell * 64
        yield index, defaults[index]

    # Legacy needs a complete Peak × Comp/Limit grid. Gray and Silver
    # use separate banks, tested together in the mixed history and corners.
    for i, top in enumerate(maxima):
        if top == 32768:
            yield from knob(i)
        else:
            yield i, 1
            if key in ("la2a", "la2ast"):
                yield from knob(0)
            yield i, 0
    rng = random.Random(2075)
    for _ in range(350):
        i = rng.randrange(len(maxima))
        yield i, rng.randrange(2) if maxima[i] == 1 else rng.randrange(513) * 64
    for n in range(1 << len(maxima)):
        for i, top in enumerate(maxima):
            yield i, top if (n ^ (n >> 1)) & (1 << i) else 0


def capture(key, spec, state, driver, tx, confirm, *, slot=v.VIRTUAL_SLOT, hidden=()):
    maxima = spec["maxima"] + [top for top, _ in hidden]
    unchanged = [value for _, value in hidden]
    values = spec["defaults"].copy()
    for i, raw in sweep(key, spec):
        default = spec["defaults"][i]
        if spec["maxima"][i] == 32768 and (raw + 32) // 64 == (default + 32) // 64:
            raw = default
        if values[i] == raw:
            continue
        values[i] = raw
        driver.calls.clear()
        confirm(tx.control(slot, f"parameters/{i}/NormalizedValue", raw / spec["maxima"][i]))
        actual = [round(state.get_value(f"{slot}/parameters/{j}/NormalizedValue") * top)
                  for j, top in enumerate(maxima)]
        if actual != values + unchanged:
            raise ValueError(f"{key} mapped positions differ at {i}={raw}")
        yield i, tuple(values) + (0,) * (5-len(values)), driver.calls.copy()


def learn(key, path, module_store, dsp, startup):
    spec = json.loads((v.ROOT / "vst3/classics.json").read_bytes())[key]
    entry = v.checked_entry(json.loads((module_store / "manifest.json").read_bytes()), key, spec)
    provider = v.check_inputs(path, entry, module_store, dsp)
    state, driver, tx, confirm = v.offline_session(provider, spec["id"], v.Rehearsal)
    if v.encoded(driver.calls) != startup:
        raise ValueError("cold startup differs from approved transcript")
    ordinals = spec["ordinals"]
    maxima = [provider.maxima[i] for i in ordinals]
    defaults = [round(state.get_value(f"{v.VIRTUAL_SLOT}/parameters/{i}/NormalizedValue") * top)
                for i, top in zip(ordinals, maxima)]
    if maxima != spec["maxima"] or defaults != spec["defaults"]:
        raise ValueError("class positions differ from mapped controls")
    records = list(capture(key, spec, state, driver, tx, confirm))
    confirm(tx.unload(v.VIRTUAL_SLOT))
    return spec, records


def _readback(calls):
    if not calls or any(call[0] != "read" for call in calls):
        raise ValueError("missing or unexpected readback")
    return tuple((r, o, tuple(words)) for _, r, o, words in calls)


def compile_records(key, spec, startup, records):
    import struct
    import classic_table as table

    layout = table._layout(key)
    banks = [[None] * size for size, _ in layout]
    initial = tuple(spec["defaults"]) + (0,) * (5-len(spec["defaults"]))
    raw = table._HEADER.pack(table._MAGIC, key.encode(), table._startup_hash(startup), *initial)
    trajectory = []
    for i, values, calls in records:
        split, = (p for p, call in enumerate(calls) if call[0] == "write")
        words = tuple(calls[split][1])
        trajectory.append(table.Edit(tuple(values), words, _readback(calls[:split]), _readback(calls[split+1:])))
        data = tuple(w for block in v.carrier.blocks(words) for w in block[3:])[1:-1]
        if key in ("la2a", "la2ast"):
            banks[0][values[2] * 513 + (values[0] + 32) // 64] = data[:2]
            banks[1][(values[1] + 32) // 64] = data[2:3]
        elif spec["maxima"][i] == 1:
            banks[3][values[i]] = data
        else:
            banks[min(i, 2)][(values[i] + 32) // 64] = data
    for (_, width), bank in zip(layout, banks):
        if any(cell is None or len(cell) != width for cell in bank):
            raise ValueError(f"{key} incomplete control sweep")
        raw += b"".join(struct.pack(f"<{width}I", *cell) for cell in bank)
    # Compare every original batch, including sequences and ordered readbacks.
    replay = table.load_table(raw, v.digest(raw), key=key, startup=startup)
    for n, expected in enumerate(trajectory, 1):
        edit = replay.plan(expected.values)
        if edit != expected:
            raise ValueError(f"{key} transaction differs at step {n}, positions {expected.values}")
        replay.commit(edit, expected.after)
    return raw


def check_plan(key, plan, bundle):
    profile = json.loads((plan / "profile.json").read_bytes())
    startup = (plan / "startup.json").read_bytes()
    spec = json.loads((v.ROOT / "vst3/classics.json").read_bytes())[key]
    cls = (plan / "class.json").read_bytes()
    if (profile.get("schema") != "open-apollo-virtual-rehearsal/1"
            or profile.get("key") != key or profile.get("layout") != "mono"
            or profile["files"].get("class.json") != v.digest(cls) or json.loads(cls) != spec
            or profile.get("sample_rate") != 48000 or profile.get("dll_sha256") != v.DLLS[key]
            or profile.get("sdk_sha256") != v.SDK or profile.get("bundle_sha256") != v.digest(bundle)
            or profile["files"]["startup.json"] != v.digest(startup)):
        raise ValueError("control inputs differ from the cold profile")
    return startup


def build_controls(args, compiler):
    key, plan = args.key, args.plan
    bundle = args.bundle.read_bytes()
    startup = check_plan(key, plan, bundle)
    with tempfile.TemporaryDirectory() as work:
        path = Path(work) / args.bundle.name
        path.write_bytes(bundle)
        raw = compiler(key, path, args.module_store.resolve(), args.dsp.resolve(), startup)
    with (plan / "controls.bin").open("xb") as target:
        target.write(raw)
    print(key, len(raw), v.digest(raw))


def compile_data(key, path, module_store, dsp, startup):
    spec, records = learn(key, path, module_store, dsp, startup)
    return compile_records(key, spec, json.loads(startup), records)


if __name__ == "__main__":
    build_controls(v.arguments(__doc__, KEYS, "plan"), compile_data)
