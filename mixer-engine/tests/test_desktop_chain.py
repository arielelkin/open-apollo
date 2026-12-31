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
    commands = write(1, {4: 0 if record else 4}) + write(1, {16: delay})
    commands += write(1, {1: 1, 2: 1, 5: 256, 8: 0, 16: delay}) + write(11, {7: 42})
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
            for key, code in d.INPUT_CODES.items() if code <= 20}


def test_local_pins_and_costs(monkeypatch):
    inputs = local_inputs()
    driver = Path(__file__).resolve().parents[2] / "driver"
    monkeypatch.syspath_prepend(str(driver / "tests"))
    monkeypatch.syspath_prepend(str(driver / "twin-service"))
    from test_mkii_classic import recipe_pin
    from twin_service import profile, validation

    kernel = (driver / "ua_mkii_classic.h").read_text()
    for bundle in inputs.values():
        assert recipe_pin(json.loads(bundle.startup)[0][1]) in kernel
    seen = set()
    for length in range(2, 5):
        for codes in product(inputs, repeat=length):
            if not profile.valid_chain(codes):
                continue
            calls = [json.loads(inputs[code].startup) for code in codes]
            steps, _, _ = chain.compose(calls, record=inputs[codes[0]].key.endswith("-rec"))
            recipe = steps[0][1]
            pin = recipe_pin(recipe)
            assert pin not in seen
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


def test_local_second_bank_failure_reports_effect_and_local_word(rig, monkeypatch):
    if "OA_TEST_INPUT_BANK" not in os.environ:
        pytest.skip("optional 1176 bank")
    bundle = local_inputs()[14]
    monkeypatch.setattr(d, "FILES", _PINNED_FILES)
    bank = d.load_bundle(os.environ["OA_TEST_INPUT_BANK"])
    host, memory = editable_lease(rig, bundle, bank, additional=[(bundle, bank)])
    service = rig.driver.service.side_effect

    def corrupt_second(instance, **kwargs):
        reply = service(instance, **kwargs)
        if memory.live and kwargs.get("read") == (16, 14, 4):
            return (*reply[:2], reply[2] ^ 1, reply[3])
        return reply

    rig.driver.service.side_effect = corrupt_second
    with pytest.raises(RuntimeError, match="^Input 2 effect 2 render 2054 live preset differs at row 10 offset 16$"):
        host.start()
    assert not host.bound and not any(step[0] == "write" for step in memory.calls)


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


def test_physical_adapter_preserves_sequence_and_isolates_failed_reads():
    from legacy_1176_table import Edit

    class Virtual:
        values = (0,)
        observations = ((7, 11, (0,)),)

        def plan(self, target):
            assert self.values == (0,)
            self.pending = Edit(target, tuple(write(7, {11: 42})), self.observations, ((7, 11, (42,)),))
            return self.pending

        def commit(self, edit, observed):
            assert self.pending is edit and observed == edit.after
            self.values = edit.values

    table = chain._InputTable(Virtual(), 2)
    assert table.observations == ((11, 11, (0,)),)
    first = table.plan((1,))
    assert first.words == tuple(write(11, {11: 42}))
    assert first.before == table.observations and first.after == ((11, 11, (42,)),)
    table.cancel_unpublished(first)
    assert table.values == (0,)
    repeat = table.plan((1,))
    assert repeat == first
    with pytest.raises(ValueError):
        table.commit(repeat, ((7, 11, (42,)),))
    with pytest.raises(RuntimeError):
        table.plan((1,))
    with pytest.raises(ValueError, match="observation"):
        _ = chain._InputTable(Virtual(), 1).observations


@pytest.mark.parametrize("record", [False, True])
def test_summed_print_delay_and_final_tap(record):
    ids = (2130, 2054, 2067)
    steps, positions, route = chain.compose([synthetic(i, record) for i in ids], record=record)
    memory = _shadow(steps[0][1]["commands"])
    assert memory[1, 16] == (113 if record else 200)
    assert ["read", 1, 16, [memory[1, 16]]] in steps
    assert [memory[i, 4] for i, _ in positions] == [0, 0, 4 if record else 0]
    assert all(memory[r, w] == value for r, w, value in route)


def test_moog_latency_requires_the_exact_singleton_row_count():
    def latency(rows):
        return desktop_classics.input_latency({"render_id": 2091, "private_rows": [None] * rows})

    assert latency(17) == 0
    assert latency(21) == 55
    with pytest.raises(ValueError, match="unsupported physical title"):
        latency(18)


@pytest.mark.parametrize("key", [key for key, code in d.INPUT_CODES.items() if code >= 65])
def test_local_physical_classic(rig, monkeypatch, key):
    """OA_TEST_INPUT_CLASSICS holds physical startups and banks/<title>."""
    root = os.environ.get("OA_TEST_INPUT_CLASSICS")
    if not root:
        pytest.skip("optional local mono profiles and physical startups")
    driver = Path(__file__).resolve().parents[2] / "driver"
    monkeypatch.syspath_prepend(str(driver / "twin-service"))
    monkeypatch.syspath_prepend(str(driver / "tests"))
    from test_mkii_classic import recipe_pin
    from twin_service import profile, validation

    base, mode = key.split("-")
    cost = validation.INPUT_COST[base]
    bundle = d.load_bundle(Path(root) / key, key=key)
    bank = d.load_bundle(Path(root) / "banks" / base, key=base)
    recipe = json.loads(bundle.startup)[0][1]
    assert recipe_pin(recipe) in (driver / "ua_mkii_classic.h").read_text()
    assert profile.INPUT_FX[key] == d.INPUT_CODES[key]
    assert profile._INPUT_LIMITS[base] == (len(recipe["commands"]) - (83 if mode == "mon" else 79),
                                           desktop_classics.input_latency(recipe))
    host, memory = editable_lease(rig, bundle, bank, int(mode == "mon"))
    assert host.start()
    assert (host.render_id, host.uploads, host.fills, host.tx, host.writes) == (
        *cost.startup[:-1], cost.startup.writes + (mode == "mon"))
    initial = host._controls.values
    for i, top in enumerate(validation.INPUT_MAXIMA[base]):
        tx, writes = host.tx, host.writes
        target = 0 if initial[i] else top
        assert host.input_set(i, target) == target
        assert (host.tx - tx, host.writes - writes) == cost.edits[i]
        assert memory.calls[-4:] == [["read", r, w, (v,)] for r, w, v in host._route]
    for i in reversed(range(len(cost.edits))):
        assert host.input_set(i, initial[i]) == initial[i]
    assert host._controls.values == initial
    host.destroy(running=True)
    capture = Path(root) / (key + ".jsonl")
    if capture.is_file():
        from tools.build_input_1176 import verify_classic
        table = chain.input_table(base, json.loads(bank.startup), json.loads(bundle.startup), bank.table)
        verify_classic(table, map(json.loads, capture.read_bytes().splitlines()))
        assert table.values == initial


@pytest.mark.parametrize("names", [
    ("gray", "1176", "eqp"), ("maag", "1176se", "helios"), ("ae", "la2"),
    ("moog", "moogse", "raw", "raw"), ("moogse", "moog", "moogxl"),
    ("inflator", "envolution", "raw", "eqp"), ("raw", "raw", "raw", "raw"),
    ("eqp", "ua610b", "pultecpro"), ("silver", "gray"), ("la2a", "1176se", "eqp", "helios")])
@pytest.mark.parametrize("mode", ["rec", "mon"])
def test_local_mixed_chain_accounting(rig, monkeypatch, names, mode):
    if not {"OA_TEST_INPUT_CLASSICS", "OA_TEST_INPUT_BANK", "OA_TEST_INPUT_1176"} <= os.environ.keys():
        pytest.skip("optional mixed physical profiles")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "driver/twin-service"))
    from twin_service import validation

    monkeypatch.setattr(d, "FILES", _PINNED_FILES)
    root = Path(os.environ["OA_TEST_INPUT_CLASSICS"])
    members = []
    for name in names:
        key = name + "-" + mode
        if name == "1176":
            bundle = d.load_bundle(Path(os.environ["OA_TEST_INPUT_1176"]) / mode, key=key)
            bank = d.load_bundle(os.environ["OA_TEST_INPUT_BANK"])
        else:
            bundle = d.load_bundle(root / key, key=key)
            bank = d.load_bundle(root / "banks" / name, key=name)
        members.append((bundle, bank))
    host, memory = editable_lease(rig, *members[0], additional=members[1:])
    for ident in host.render_ids:
        rig.words[ident - d.plugin_license.BOARD_BASE] = 0x81000000
    assert host.start()
    if "moog" in names:
        delay = 200 - (sum({"moog": 55, "moogse": 0, "moogxl": 55, "raw": 44}[n] for n in names)
                       if mode == "rec" else 0)
        assert memory.memory[1, 16] == delay
    edits = []
    for index, name in enumerate(names):
        for knob, top in enumerate(validation.INPUT_MAXIMA[name]):
            target = 0 if host._input_controls[index].values[knob] else top
            assert host.input_set(knob, target, effect=index) == target
            edits.append(1)
    item = validation.Insert(key=host.key, additional=tuple(d.INPUT_CODES[b.key] for b, _ in members[1:]),
                             input_edits=tuple(edits), edits=len(edits), other_refusals=(0,) * (len(names) - 1))
    assert item.chain_usage() == (host.render_id, host.uploads, host.fills, host.tx, host.writes)
    assert memory.calls[-len(host._route):] == [["read", r, w, (v,)] for r, w, v in host._route]
    host.destroy(running=True)
