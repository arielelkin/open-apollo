"""Private-data-free Teletronix runtime, mapper and admission checks."""
import copy
import hashlib
import json
import struct
from pathlib import Path

import pytest

import classic_table as table
from tools import build_virtual
from tools.compile_classic import compile_records, sweep


SPECS = json.loads((Path(__file__).parents[2] / "vst3/classics.json").read_bytes())


def fixture(key):
    spec = SPECS[key]
    startup = [["create", {"render_id": spec["id"]}], ["read", 6, 14, [1] * 6],
               ["read", 6, 65, [1]], ["read", 7, 141, [1]], ["read", 9, 7, [1] * 39], ["start"]]
    initial = (*spec["defaults"], *([0] * (5-len(spec["defaults"]))))
    raw = table._HEADER.pack(table._MAGIC, key.encode(), table._startup_hash(startup), *initial)
    for n, width in table._layout(key):
        raw += b"".join(struct.pack("<I", i+2) * width for i in range(n))
    return raw, startup


def load(raw, startup, key):
    return table.load_table(raw, hashlib.sha256(raw).hexdigest(), key=key, startup=startup)


@pytest.mark.parametrize("key", table._MAXIMA)
def test_complete_synthetic_sweep_and_strict_replay(key):
    raw, startup = fixture(key)
    t = load(raw, startup, key)
    spec = SPECS[key]
    records = []
    for i, value in sweep(key, spec):
        target = list(t.values)
        target[i] = value
        edit = t.plan(tuple(target))
        if edit is None:
            continue
        assert edit.words[3] == edit.words[-1] == (8 if key == "la2a" else 1) + 3 * len(records)
        assert edit.before == t.observations
        calls = [["read", *span] for span in edit.before] + [["write", edit.words]]
        calls.extend(["read", *span] for span in edit.after)
        records.append((i, edit.values, calls))
        t.commit(edit, edit.after)
        assert t.values == edit.values
    assert compile_records(key, spec, startup, records) == raw
    records[-1][2][-1][2] += 1
    with pytest.raises(ValueError, match="transaction differs"):
        compile_records(key, spec, startup, records)


@pytest.mark.parametrize("key", table._MAXIMA)
def test_digest_startup_bounds_and_commit(key):
    raw, startup = fixture(key)
    with pytest.raises(ValueError):
        table.load_table(raw, "0"*64, key=key, startup=startup)
    with pytest.raises(ValueError):
        load(raw[:-4], startup, key)
    with pytest.raises(ValueError):
        load(raw[:-4] + struct.pack("<I", 0x7f800000), startup, key)
    with pytest.raises(ValueError):
        load(raw, startup[:-1], key)
    t = load(raw, startup, key)
    before = t.values
    nearest = (before[0]+32) // 64 * 64
    assert t.plan((nearest, *before[1:])) is None
    for target in [(1,), (0, 0, 0, 0, 1), (False, 1, 0, 0, 0), (32769, 1, 0, 0, 0)]:
        with pytest.raises(ValueError):
            t.quantize(target)
    with pytest.raises(ValueError):
        t.plan((0, 0, *before[2:]))
    edit = t.plan((32, *before[1:]))
    assert edit.values[0] == 64
    with pytest.raises(RuntimeError):
        t.plan(before)
    with pytest.raises(ValueError):
        t.commit(edit, edit.after[:-1])
    assert t.values == before
    with pytest.raises(RuntimeError):
        t.plan(before)


def test_same_family_variants_and_manifest_mismatch():
    key = "gray"
    spec = SPECS[key]
    raw, startup = fixture(key)
    with pytest.raises(ValueError):
        load(raw, startup, "silver")
    entry = dict(name=spec["title"], sha256=build_virtual.DLLS[key], render_id=spec["id"],
                 ua_xml=[dict(renderid=spec["id"])])
    manifest = dict(format=build_virtual.MANIFEST_FORMAT, plugins=[entry])
    assert build_virtual.checked_entry(manifest, key, spec) == entry
    for overrides in (dict(sha256=build_virtual.DLLS["silver"]), dict(ua_xml=[]),
                      dict(render_id=2075), dict(ua_xml=[dict(renderid=2075)])):
        changed = copy.deepcopy(manifest)
        changed["plugins"][0].update(overrides)
        with pytest.raises(ValueError):
            build_virtual.checked_entry(changed, key, spec)


def test_control_inputs_bound_to_one_profile(tmp_path):
    from tools.compile_classic import check_plan

    h = build_virtual.digest
    bundle, startup = b"map", b"cold"
    cls = json.dumps(SPECS["gray"]).encode()
    (tmp_path / "class.json").write_bytes(cls)
    profile = dict(schema="open-apollo-virtual-rehearsal/1", key="gray", layout="mono",
                   sample_rate=48000, dll_sha256=build_virtual.DLLS["gray"], sdk_sha256=build_virtual.SDK,
                   bundle_sha256=h(bundle), files={"startup.json": h(startup), "class.json": h(cls)})
    (tmp_path / "profile.json").write_text(json.dumps(profile))
    (tmp_path / "startup.json").write_bytes(startup)
    assert check_plan("gray", tmp_path, bundle) == startup
    with pytest.raises(ValueError):
        check_plan("silver", tmp_path, bundle)
    with pytest.raises(ValueError):
        check_plan("gray", tmp_path, b"other")
    wrong = json.dumps(dict(SPECS["gray"], defaults=[0, 0, 0, 0])).encode()
    (tmp_path / "class.json").write_bytes(wrong)
    with pytest.raises(ValueError):
        check_plan("gray", tmp_path, bundle)
    (tmp_path / "class.json").write_bytes(cls)
    (tmp_path / "startup.json").write_bytes(b"other")
    with pytest.raises(ValueError):
        check_plan("gray", tmp_path, bundle)


def test_control_coupling_requires_the_linked_bx20_pair():
    before, after = [0] * 17, [0] * 17
    after[9] = after[10] = 4
    with pytest.raises(ValueError):
        build_virtual.check_change("bx20", before, after, 9, 4)
    before[15] = after[15] = 1
    build_virtual.check_change("bx20", before, after, 9, 4)
    with pytest.raises(ValueError):
        build_virtual.check_change("gray", before, after, 9, 4)
    after[10] = 5
    with pytest.raises(ValueError):
        build_virtual.check_change("bx20", before, after, 9, 4)
