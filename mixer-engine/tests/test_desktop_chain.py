# SPDX-License-Identifier: GPL-2.0-only
from itertools import product
import json
import os
from pathlib import Path

import pytest

import desktop_1176 as d
import desktop_chain as chain
import desktop_classics
from native_carrier import write
from native_chain_composer import _shadow
from test_desktop_1176 import rig  # noqa: F401
from test_desktop_input_1176 import _PINNED_FILES, editable_lease


def synthetic(ident, record):
    rows = [[1, 10, 0xffffffff, 0], [1, 30, 6, 0],
            *[[1, 4, 0x01000000 + k, 0] for k in range(20, 28)],
            [1, 18, 8, 0], [1, 12, 0x0a000010, 0]]
    delay = 145 if record and ident == 2190 else 200
    commands = write(1, {4: 0 if record else 4, 16: delay}) + write(11, {7: 42})
    commands += write(10, {1: 1, 2: 1, 4: 4 if record else 0})
    recipe = dict(private_rows=rows, commands=commands, render_id=ident, scratch=[ident, 1, 0],
                  resources=[*range(5), ident])
    return [["create", recipe], ["read", 0, 0, [0x40000000, 1, 1]], ["read", 0, 4, [0x22, 2]],
            ["read", 1, 16, [delay]], ["read", 11, 7, [42]], ["start"], ["read", 10, 1, [1, 1]]]


@pytest.mark.parametrize("record", [False, True])
def test_one_carrier_ordered_directory_and_rebased_controls(record):
    ids = (2054, 2190)
    steps, positions, route = chain.compose([synthetic(i, record) for i in ids], record=record)
    recipe = steps[0][1]
    memory = _shadow(recipe["commands"])
    assert positions == [(10, 2), (12, 2)]
    assert recipe["private_rows"][13][2] == 0x0c000010
    assert [memory[0, i] for i in (5, 7, 9, 11)] == [3, 2118, *ids]
    assert [memory[i, 4] for i in (1, 10, 12)] == ([0, 0, 4] if record else [4, 0, 0])
    assert memory[1, 16] == (145 if record else 200)
    assert all(memory[r, w] == value for r, w, value in route)
    for step in steps[1:]:
        if step[0] == "read":
            _, r, w, words = step
            assert all(memory[r, w + i] == v for i, v in enumerate(words))
    service = chain.service_at(lambda _, **io: io, *positions[1])
    assert service(None, read=(11, 7, 1)) == {"read": (13, 7, 1)}
    assert service(None, writes=write(11, {7: 43})) == {"writes": write(13, {7: 43})}
    with pytest.raises(ValueError):
        service(None, writes=write(11, {7: 43}) + write(12, {7: 44}))
    with pytest.raises(ValueError):
        service(None, read=(1, 4, 1))


def local_inputs():
    root = os.environ.get("OA_TEST_INPUT_1176")
    if not root or not (Path(root) / "neve88-rec").exists():
        pytest.skip("optional combined input transcripts")
    return {code: d.load_bundle(Path(root) / key.removeprefix("1176-"), key=key)
            for key, code in d.INPUT_CODES.items()}


def test_local_pins_and_costs(monkeypatch):
    inputs = local_inputs()
    driver = Path(__file__).resolve().parents[2] / "driver"
    monkeypatch.syspath_prepend(str(driver / "tests"))
    monkeypatch.syspath_prepend(str(driver / "twin-service"))
    from test_mkii_classic import recipe_pin
    from twin_service import profile, validation

    kernel = (driver / "ua_mkii_classic.h").read_text()
    seen = set()
    for length in range(2, 5):
        for codes in product(inputs, repeat=length):
            if not profile.valid_chain(codes):
                continue
            calls = [json.loads(inputs[code].startup) for code in codes]
            steps, _, _ = chain.compose(calls, record=inputs[codes[0]].key.endswith("-rec"))
            recipe = steps[0][1]
            pin = recipe_pin(recipe)
            assert pin in kernel and pin not in seen
            seen.add(pin)
            for canceled in (False, True):
                modules = len(recipe["resources"]) - 5
                tx = modules + (steps.index(["start"]) + 2 if canceled else len(steps) + 2)
                if not canceled:
                    tx += sum(validation.INPUT_COST[inputs[code].key.split("-")[0]].before_write for code in codes)
                edits = tuple(0 for code in codes for _ in validation.INPUT_COST[inputs[code].key.split("-")[0]].edits)
                item = validation.Insert(key=inputs[codes[0]].key, additional=codes[1:], canceled=canceled,
                                         input_edits=edits, other_refusals=(0,) * (length - 1))
                assert item.chain_usage() == validation.Charge(
                    recipe["render_id"], modules, len(recipe["private_rows"]), tx,
                    desktop_classics.write_count(recipe["commands"]))
    assert len(seen) == 42


@pytest.mark.parametrize("codes", [(13, 19), (20, 18), (18, 14, 18), (13, 13, 17, 13)])
def test_local_staged_chain_and_independent_controls(rig, monkeypatch, tmp_path, codes):
    inputs = local_inputs()
    if not {"OA_TEST_NEVE", "OA_TEST_INPUT_BANK"} <= os.environ.keys():
        pytest.skip("optional matching physical banks")
    monkeypatch.setattr(d, "FILES", _PINNED_FILES)
    banks = {"1176": d.load_bundle(os.environ["OA_TEST_INPUT_BANK"])}
    for base in ("neve88", "neve88legacy"):
        folder = Path(os.environ["OA_TEST_NEVE"]) / base
        stage = tmp_path / base
        stage.mkdir()
        for name in desktop_classics.files(base, (folder / "startup.json").read_bytes()):
            (stage / name).write_bytes((folder / name).read_bytes())
        banks[base] = d.load_bundle(stage, key=base)
    first, *extra = [(inputs[code], banks[inputs[code].key.split("-")[0]]) for code in codes]
    host, memory = editable_lease(rig, *first, additional=extra)
    missing = host.render_ids[-1] - d.plugin_license.BOARD_BASE
    rig.words[missing] = 0
    assert not host.start() and not rig.driver.create.called
    host, memory = editable_lease(rig, *first, additional=extra)
    for ident in host.render_ids:
        rig.words[ident - d.plugin_license.BOARD_BASE] = 0x81000000
    assert host.start()
    original = [c.values for c in host._input_controls]
    for i, ident in enumerate(host.render_ids):
        value = 8192 + 256 * i
        assert host.input_set(0, value, effect=i) == value
        assert host._input_controls[i].values[0] == value
        assert [c.values for c in host._input_controls[i+1:]] == original[i+1:]
        assert memory.calls[-len(host._route):] == [["read", r, w, (v,)] for r, w, v in host._route]
        if ident == 2054:
            assert 0 <= host.input_meter(effect=i) <= 65536
    host.destroy(running=True)
    assert host.inserts == 1 and host.edits == len(codes)


def test_local_conflict_keeps_both_banks_and_lost_route_stops_chain(rig, monkeypatch):
    import errno

    if "OA_TEST_INPUT_BANK" not in os.environ:
        pytest.skip("optional 1176 bank")
    bundle = local_inputs()[14]
    monkeypatch.setattr(d, "FILES", _PINNED_FILES)
    bank = d.load_bundle(os.environ["OA_TEST_INPUT_BANK"])
    host, memory = editable_lease(rig, bundle, bank, additional=[(bundle, bank)])
    assert host.start()
    original = [c.values for c in host._input_controls]
    service = rig.driver.service.side_effect

    def conflict(instance, **kwargs):
        if "writes" in kwargs:
            raise OSError(errno.EADDRINUSE, "Direct enabled")
        return service(instance, **kwargs)

    rig.driver.service.side_effect = conflict
    assert host.input_set(1, 8192, effect=1) is None
    assert host.bound and [c.values for c in host._input_controls] == original
    assert not any(step[0] == "write" for step in memory.calls)
    rig.driver.service.side_effect = service
    assert host.input_set(1, 8192, effect=1) == 8192
    assert host._input_controls[0].values == original[0]
    # The second title's tap must still match after a first-title edit.
    memory.memory[16, 4] = 4
    with pytest.raises(RuntimeError, match="route changed"):
        host.input_set(0, 8192)
    assert not host.bound and host.edits == 1
    with pytest.raises(RuntimeError):
        host.input_set(1, 8192, effect=1)
    assert sum(step[0] == "write" for step in memory.calls) == 2
