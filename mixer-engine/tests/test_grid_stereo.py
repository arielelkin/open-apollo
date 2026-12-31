# SPDX-License-Identifier: GPL-2.0-only
"""Stereo route, grid replay and optional private sparse SERVICE checks."""
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

import desktop_classics
import grid_stereo
import grid_table as grid
from legacy_1176 import VirtualControls
from test_gray_stereo import sample
from test_grid_table import CATALOG, fixture, load
from tools import build_grid_stereo as build
from tools.build_virtual import Transcript, digest, encoded


@pytest.mark.parametrize("key,code", (
    ("inflatorst", 50), ("envolutionst", 51), ("maagst", 54), ("pultecprost", 55), ("heliosst", 56),
))
def test_native_grid_requires_stereo_route_and_matching_title_and_pair(key, code):
    variant = grid.STEREO[key]
    spec = CATALOG[variant]
    stereo = grid_stereo.for_key(key)
    assert stereo.CODE == code and key not in desktop_classics.PROFILES
    with pytest.raises(KeyError):
        grid_stereo.for_key(variant)
    source, template = fixture(key)
    _, mono = fixture(variant)
    body = template[grid._HEADER.size:]
    profiles, plans = [], []
    for pair, inputs in enumerate(stereo.PAIRS):
        calls = sample(inputs, spec["id"])
        calls[0][1]["resources"] = []
        calls[1:1] = source[1:-1]
        data = encoded(calls)
        raw = grid.header(key, calls) + body
        if key == "pultecprost":
            with pytest.raises(ValueError):
                load(key, calls, grid.header(key, calls) + mono[grid._HEADER.size:])
        profiles.append(stereo.PROFILES[pair]._replace(startup=digest(data), controls=digest(raw)))
        table = load(key, calls, raw)
        records = []
        for index, value in build.grid.sweep(spec, [g.indices for g in table.layout.groups]):
            target = list(table.values)
            target[index] = value
            edit = table.plan(tuple(target))
            if edit is None:
                continue
            if key == "maagst":
                assert len(edit.words) == (12 if index in (5, 6) else 4)
                offsets = [25, 35] if index in (5, 6) else [36 if index == 7 else 30 + index]
                assert [o for _, o, _ in edit.after] == offsets
            elif key == "pultecprost":
                assert len(edit.words) == (28 if index < 4 else 31)
                assert edit.words[3] == edit.words[-1] == 42 + 3 * len(records)
                assert edit.words[5] == (0x0d00001f if index < 4 else 0x0d000008)
            elif key == "heliosst":
                assert len(edit.words) == 50
                assert edit.words[3] == edit.words[33] == 24 + 6 * len(records)
                assert edit.words[37] == edit.words[-1] == edit.words[3] + 1
            else:
                assert len(edit.words) == (40 if key == "inflatorst" else 140)
                assert edit.words[3] == edit.words[-1] == 2 + 3 * len(records)
            ops = [*(["read", *span] for span in edit.before), ["write", list(edit.words)],
                   *(["read", *span] for span in edit.after)]
            records.append((index, edit.values, ops))
            table.commit(edit, edit.after)
        plans.append(({"startup.json": data}, records, spec))
        # Binding a fresh header to the wrong geometry must still fail.
        for wrong in ((24, 32), (25, 26), (0, 1)):
            calls[0][1]["input_pair"] = list(wrong)
            with pytest.raises(ValueError, match="stereo"):
                load(key, calls, grid.header(key, calls) + body)
        calls[0][1]["input_pair"] = list(inputs)
        with pytest.raises(ValueError, match="mono"):
            load(variant, calls, grid.header(variant, calls) + body)

    stereo = stereo._replace(PROFILES=tuple(profiles))
    left, right = build.compile_plans(stereo, *plans)
    assert left["controls.bin"] != right["controls.bin"] != mono
    for other in (0, 2, -1, True):
        with pytest.raises(ValueError):
            stereo.startup(other, right["startup.json"])
    for bank in (left["controls.bin"], mono, raw[:-1]):
        with pytest.raises(ValueError):
            stereo.load_table(1, calls, bank)
    with pytest.raises(ValueError, match="setter"):
        build.compile_plans(stereo, plans[0], (right, records[:-1], spec))
    for _, edits, _ in plans:
        write, = (op for op in edits[0][2] if op[0] == "write")
        write[1][2] = 1
    with pytest.raises(ValueError, match="transaction differs"):
        build.compile_plans(stereo, *plans)


@pytest.mark.parametrize("key,session", (
    ("inflator", build.Inflator), ("envolution", build.Envolution), ("maag", build.Maag),
    ("pultecpro", build.PultecPro), ("helios", build.Helios),
))
def test_unexposed_controls_must_match_the_factory_preset(key, session):
    spec = CATALOG[key]
    preset = session.hidden.copy()
    preset.update(zip(spec["ordinals"], zip(spec["maxima"], spec["defaults"], strict=True), strict=True))
    maxima = tuple(preset[i][0] for i in range(len(preset)))
    values = {f"slot/parameters/{i}/NormalizedValue": value / top for i, (top, value) in preset.items()}
    provider = SimpleNamespace(slot="slot", maxima=maxima)
    state = SimpleNamespace(get_value=values.__getitem__)
    driver = SimpleNamespace(calls=[])
    # Even though the visible controls agree, reject a single hidden change before any setter.
    ordinal = next(iter(session.hidden))
    field = f"slot/parameters/{ordinal}/NormalizedValue"
    values[field] = 0 if values[field] else 1
    with pytest.raises(ValueError, match="hidden"):
        list(build.grid.capture_session(key, spec, (), b"[]", provider, state, driver, None, None,
                                        hidden=session.hidden))


@pytest.mark.parametrize("key,count,delay", (
    ("inflatorst", 1114, 200), ("envolutionst", 1159, 178), ("maagst", 353, 200),
    ("pultecprost", 3729, 169), ("heliosst", 1949, 169),
))
@pytest.mark.parametrize("pair", (0, 1))
def test_private_rehearsal(key, count, delay, pair):
    variable = "OA_TEST_" + key.upper()
    if variable not in os.environ:
        pytest.skip(f"optional local {variable} profiles")
    path = Path(os.environ[variable]) / build.paired.PAIRS[pair]
    stereo = grid_stereo.for_key(key)
    data = (path / "startup.json").read_bytes()
    assert {p.name: digest(p.read_bytes()) for p in path.iterdir()} == stereo.files(pair, data)
    calls = stereo.startup(pair, data)
    raw = (path / "controls.bin").read_bytes()
    table = stereo.load_table(pair, calls, raw)
    with pytest.raises(ValueError):
        stereo.load_table(1 - pair, calls, raw)
    with pytest.raises(ValueError):
        stereo.startup(1 - pair, data)
    recipe = calls[0][1]
    driver = Transcript()
    instance = driver.create(**dict(recipe, resources=[bytes.fromhex(s) for s in recipe["resources"]]))
    assert driver.memory[1, 16] == delay
    for action, *args in calls[1:]:
        if action == "start":
            driver.start(instance)
        else:
            assert action == "read"
            row, word, expected = args
            assert driver.service(instance, read=(row, word, len(expected))) == tuple(expected)

    spec = CATALOG[grid.STEREO[key]]
    controls = VirtualControls(driver.service, instance, table)
    controls.verify()
    records = []
    for index, value in build.grid.sweep(spec, [g.indices for g in table.layout.groups]):
        target = list(table.values)
        target[index] = value
        driver.calls.clear()
        changed, reached = controls.service(tuple(target))
        assert reached
        if changed is not None:
            assert changed == index
            records.append((index, table.values, driver.calls.copy()))
        else:
            assert not driver.calls
    assert len(records) == count and table.values == table.initial
    assert build.grid.compile_records(key, spec, calls, records) == raw
    driver.memory[table.observations[0][:2]] ^= 1
    with pytest.raises(RuntimeError, match="prior coefficients"):
        controls.service((0 if table.values[0] else spec["maxima"][0], *table.values[1:]))
    with pytest.raises(RuntimeError, match="retired"):
        controls.verify()
    driver.destroy(instance)
