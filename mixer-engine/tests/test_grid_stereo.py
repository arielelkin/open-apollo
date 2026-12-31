# SPDX-License-Identifier: GPL-2.0-only
"""Stereo route, grid replay and optional private sparse SERVICE checks."""
import os
import struct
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


def ampeg_stereo_fixture(monkeypatch, calls):
    # Synthetic initializer pins. Keep the two exact stereo width writes.
    pages = [[0x140006, 0x06000001, 2, 1, 1, 4], [0x140004, 0x0b000000, 0, 3],
             [0x140005, 0x06000001, 0, 2, 2, 0x140006, 0x06000001, 2, 2, 2, 4]]
    pins = tuple((len(p), digest(struct.pack(f"<{len(p)}I", *p))) for p in pages)
    monkeypatch.setattr(desktop_classics, "_AMPEG_STEREO_PAGES", pins)
    calls[0][1]["commands"] = pages[0]
    calls[1:1] = [["write", pages[1]], ["write", pages[2]], ["read", 1, 16, [200]]]


def test_ampeg_stereo_requires_complete_ordered_pages(monkeypatch):
    from classic_table import stereo_pair

    calls = sample((24, 25), 2248)
    with pytest.raises(ValueError):
        stereo_pair(calls, 2248)
    ampeg_stereo_fixture(monkeypatch, calls)
    assert stereo_pair(calls, 2248) == (24, 25)
    for i in range(1, len(calls)):
        with pytest.raises(ValueError):
            stereo_pair(calls[:i] + calls[i+1:], 2248)
    with pytest.raises(ValueError, match="initializer"):
        stereo_pair(calls[:1] + calls[2:0:-1] + calls[3:], 2248)
    with pytest.raises(ValueError):
        stereo_pair(calls[:2] + [calls[3], calls[2]] + calls[4:], 2248)
    for page in (calls[0][1]["commands"], calls[1][1], calls[2][1]):
        page[-1] ^= 1
        with pytest.raises(ValueError, match="initializer"):
            stereo_pair(calls, 2248)
        page[-1] ^= 1
    calls[3][3][0] -= 1
    with pytest.raises(ValueError, match="delay"):
        stereo_pair(calls, 2248)


@pytest.mark.parametrize("key,code", (
    ("ampegst", 128),
    ("inflatorst", 50), ("envolutionst", 51), ("maagst", 54), ("pultecprost", 55), ("heliosst", 56),
    ("rawst", 59), ("subsynthst", 60), ("ua610bst", 61),
    ("realverbst", 57), ("cs1st", 58),
    ("moogst", 62), ("moogsest", 63), ("moogxlst", 64),
))
def test_native_grid_requires_stereo_route_and_matching_title_and_pair(key, code, monkeypatch):
    variant = grid.STEREO[key]
    spec = CATALOG[variant]
    stereo = grid_stereo.for_key(key)
    assert stereo.CODE == code and key not in desktop_classics.PROFILES
    with pytest.raises(KeyError):
        grid_stereo.for_key(variant)
    source, template = fixture(variant if key == "ampegst" else key)
    _, mono = fixture(variant)
    body = template[grid._HEADER.size:]
    profiles, plans = [], []
    for pair, inputs in enumerate(stereo.PAIRS):
        calls = sample(inputs, spec["id"])
        calls[0][1]["resources"] = []
        calls[1:1] = source[1:-1]
        if key == "ampegst":
            ampeg_stereo_fixture(monkeypatch, calls)
        data = encoded(calls)
        raw = grid.header(key, calls) + body
        if key == "pultecprost":
            with pytest.raises(ValueError):
                load(key, calls, grid.header(key, calls) + mono[grid._HEADER.size:])
        profiles.append(stereo.PROFILES[pair]._replace(startup=digest(data), controls=digest(raw)))
        table = load(key, calls, raw)
        records = []
        sequence = table.layout.first
        raw_gain = 14
        for index, value in build.grid.sweep(spec, [g.indices for g in table.layout.groups]):
            target = list(table.values)
            target[index] = value
            edit = table.plan(tuple(target))
            if edit is None:
                continue
            if key == "ampegst":
                assert len(edit.words) == (4, 4, 220, 8, 20, 20, 20, 28, 28, 4)[index]
                if index == 2:
                    assert edit.words.count(0xffffffff) == 1
            elif key == "maagst":
                assert len(edit.words) == (12 if index in (5, 6) else 4)
                offsets = [25, 35] if index in (5, 6) else [36 if index == 7 else 30 + index]
                assert [o for _, o, _ in edit.after] == offsets
            elif key == "realverbst":
                assert len(edit.words) == (45 if index < 2 else 62 if index == 2 else 41)
                assert edit.words[3] == sequence
                if index < 2:
                    assert [edit.words[i] for i in (14, 18, 29, 33, 44)] == [
                        sequence, sequence + 1, sequence + 1, sequence + 2, sequence + 2]
                    sequence += 9
                elif index == 2:
                    assert edit.words[18] == sequence
                    assert edit.words[22] == edit.words[-1] == sequence + 1
                    sequence += 6
                else:
                    assert edit.words[-1] == sequence
                    sequence += 3
            elif key == "cs1st":
                if index < 2:
                    assert len(edit.words) == 23 and edit.words[3] == edit.words[-1] == sequence
                    sequence += 3
                else:
                    assert len(edit.words) == 16
                    assert [address & 0xffffff for address in edit.words[1::4]] == [128, 129, 127, 125]
            elif key in ("moogst", "moogsest"):
                bank = index in (2, 3, 4, 5, 6, 15) or (index == 1 and key == "moogsest")
                if bank:
                    assert len(edit.words) == (68 if index == 1 else 64)
                    assert edit.words[3] == edit.words[15] == sequence
                    assert edit.words[19] == edit.words[63] == sequence + 1
                    sequence += 6
                else:
                    assert len(edit.words) == (8 if index in (11, 13, 14) else 4)
            elif key == "moogxlst":
                assert 0x06000053 not in edit.words[1::4]  # Output Sum is fixed at Stereo.
                if index in (15, 17):
                    assert len(edit.words) == 16 and edit.words[:8] == edit.words[8:]
            elif key == "pultecprost":
                assert len(edit.words) == (28 if index < 4 else 31)
                assert edit.words[3] == edit.words[-1] == 42 + 3 * len(records)
                assert edit.words[5] == (0x0d00001f if index < 4 else 0x0d000008)
            elif key == "rawst":
                if index == 0:
                    assert len(edit.words) == 95 and edit.words[39] == edit.words[-1] == sequence
                    sequence += 6
                elif index in (2, 3):
                    assert len(edit.words) == 24 and edit.words[7] == edit.words[19]
                    assert (edit.words[3], edit.words[15]) == (raw_gain, raw_gain + 1)
                    raw_gain += 9
                else:
                    assert len(edit.words) == 4
            elif key == "subsynthst":
                assert len(edit.words) == (4, 8, 12, 4, 12, 4, 12, 4, 7, 4, 4, 4, 13, 13, 22, 12)[index]
                assert all(row == 13 for row, _, _ in edit.after)
            elif key == "ua610bst":
                assert len(edit.words) == (453, 128, 128, 20, 20)[index]
                assert edit.words[3] == sequence
                sequence += (9, 6, 6, 3, 3)[index]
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
    ("ampeg", build.Ampeg),
    ("inflator", build.Inflator), ("envolution", build.Envolution), ("maag", build.Maag),
    ("pultecpro", build.PultecPro), ("helios", build.Helios),
    ("subsynth", build.Subsynth), ("ua610b", build.UA610B), ("realverb", build.RealVerb), ("cs1", build.CS1),
    ("moog", build.Moog), ("moogse", build.MoogSE), ("moogxl", build.MoogXL),
))
def test_unexposed_controls_must_match_the_startup_preset(key, session):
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
    ("ampegst", 355, 200),
    ("inflatorst", 1114, 200), ("envolutionst", 1159, 178), ("maagst", 353, 200),
    ("pultecprost", 3729, 169), ("heliosst", 1949, 169),
    ("rawst", 1467, 156), ("subsynthst", 1533, 200), ("ua610bst", 292, 145), ("realverbst", 305, 200), ("cs1st", 229, 200),
    ("moogst", 1151, 145), ("moogsest", 1092, 200), ("moogxlst", 554, 145),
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
    assert all(driver.memory[r, w] == 2 for r in (0, 1) for w in (1, 2))
    def effect_width():
        return driver.memory[6, 1], driver.memory[6, 2]
    assert effect_width() == ((1, 1) if key == "ampegst" else (2, 2))
    mode = {"moogst": (7, 10), "moogsest": (7, 10), "moogxlst": (6, 83)}.get(key)
    if mode:
        assert driver.memory[mode] == 0
    for step, (action, *args) in enumerate(calls[1:], 1):
        if action == "start":
            assert effect_width() == (2, 2)
            driver.start(instance)
        elif action == "write":
            assert key == "ampegst" and not driver.live and step in (1, 2)
            driver.service(instance, writes=args[0])
            assert effect_width() == (step, step)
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
        if mode:
            assert driver.memory[mode] == 0
        if changed is not None:
            assert changed == index
            records.append((index, table.values, driver.calls.copy()))
        else:
            assert not driver.calls
    assert len(records) == count and table.values == table.initial
    assert build.grid.compile_records(key, spec, calls, records) == raw
    if key == "ua610bst":
        for index, _, ops in records:
            if index < 3:
                words, = (op[1] for op in ops if op[0] == "write")
                assert words[-4] == words[-3] != 0 and words[-2] == words[-1] != 0
    driver.memory[table.observations[0][:2]] ^= 1
    with pytest.raises(RuntimeError, match="prior coefficients"):
        controls.service((0 if table.values[0] else spec["maxima"][0], *table.values[1:]))
    with pytest.raises(RuntimeError, match="retired"):
        controls.verify()
    driver.destroy(instance)


@pytest.mark.parametrize("session,ordinal,row,word", (
    (build.Moog, 16, 7, 10), (build.MoogSE, 16, 7, 10), (build.MoogXL, 29, 6, 83),
))
def test_moog_stereo_mode_setter_is_in_create_and_read_back(monkeypatch, session, ordinal, row, word):
    from native_chain_composer import ComposedChain

    field = f"parameters/{ordinal}/StepValue"
    before = SimpleNamespace(values={"StringValue": "Mono"})
    change = SimpleNamespace(values={"StringValue": "Stereo", "StepValue": "Stereo"},
                             observations=((row, word, (0,)),), writes=grid._encode(row, word, (0,)))
    accepted = []
    effect = SimpleNamespace(snapshot={field: before}.__getitem__, accept=accepted.append,
                             plan_control=lambda f, value: {(field, "Stereo"): change}[f, value])
    initial = (row, word-1, (9, 0x3f800000, 11))
    args = {"commands": grid._encode(*initial), "private_rows": [(1, 128, 0, 0)] * 8}
    chain = ComposedChain(args, (effect,), (session.effect_id,), (initial,))
    monkeypatch.setattr(build.paired.Rehearsal, "_compose", lambda *_: (chain, dict(args), [0]))
    backend = object.__new__(session)
    updated, create, _ = backend._compose({}, ())
    assert accepted == [change]
    assert updated.arguments["commands"] == create["commands"] == args["commands"] + change.writes
    assert updated.observations == ((row, word-1, (9, 0, 11)),)
    change.observations = ()
    with pytest.raises(ValueError, match="unobserved"):
        backend._compose({}, ())
    change.observations = ((row, word, (0x3f800000,)),)
    change.writes = grid._encode(row, word, (0x3f800000,))
    with pytest.raises(ValueError, match="switch to Stereo"):
        backend._compose({}, ())
    change.values["StringValue"] = "Mono"
    with pytest.raises(ValueError, match="output mode"):
        backend._compose({}, ())
    assert accepted == [change]
