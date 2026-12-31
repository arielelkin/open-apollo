# SPDX-License-Identifier: GPL-2.0-only
"""Paired Gray admission, controls and optional offline private replay."""
import json
import os
from pathlib import Path

import pytest

import classic_table as table
import gray_stereo as stereo
from desktop_classics import PROFILES
from legacy_1176 import VirtualControls
from tools import build_gray_stereo as build
from tools.build_1176 import Transcript


SPEC = json.loads((build.v.ROOT / "vst3/classics.json").read_bytes())["gray"]


def sample(pair):
    recipe = dict(render_id=2130, input_pair=list(pair), chain=True, stage=True, dsp=1)
    route = [["read", 0, 1, [2, 2]], ["read", 6, 1, [2, 2]], ["read", 1, 4, [0]],
             ["read", 6, 4, [4]], ["read", 0, 7, [2110]], ["read", 0, 9, [2130]]]
    return [["create", recipe], ["read", 1, 1, [2, 2]], *route, ["start"], *route]


@pytest.mark.parametrize("pair", stereo.PAIRS)
def test_requires_both_widths_taps_and_title(pair):
    calls = sample(pair)
    assert stereo.KEY not in PROFILES and stereo.CODE == 42
    assert table.stereo_pair(calls, 2130) == pair
    for i in range(1, len(calls)):
        with pytest.raises(ValueError):
            table.stereo_pair(calls[:i] + calls[i+1:], 2130)
    for other in ((24, 32), (25, 26), (24, 27), (0, 1)):
        with pytest.raises(ValueError):
            table.stereo_pair(sample(other), 2130)
    with pytest.raises(ValueError):
        table.stereo_pair(calls, 2067)
    with pytest.raises(ValueError, match="setter"):
        build.compile_plans(({}, [1], SPEC), ({}, [2], SPEC))


def test_banks_are_bound_to_gray_stereo_and_one_pair(monkeypatch):
    calls = sample(stereo.PAIRS[0])
    calls[1:1] = [["read", 6, 65, [1]], ["read", 7, 141, [1]], ["read", 9, 7, [1] * 34]]
    data = build.v.encoded(calls)
    raw = table._HEADER.pack(table._MAGIC, stereo.KEY.encode(), table._startup_hash(calls),
                             *SPEC["defaults"], 0)
    raw += bytes(4 * sum(n * width for n, width in table._layout(stereo.KEY)))
    profile = stereo.PROFILES[0]._replace(startup=build.v.digest(data), controls=build.v.digest(raw))
    monkeypatch.setattr(stereo, "PROFILES", (profile, stereo.PROFILES[1]))
    t = stereo.load_table(0, stereo.startup(0, data), raw)
    for i, size in enumerate((43, 12, 13, 18)):
        target = list(t.values)
        target[i] = 0 if target[i] else 1
        edit = t.plan(tuple(target))
        assert len(edit.words) == size and edit.words[3] == edit.words[-1] == 1 + 3*i
        t.commit(edit, edit.after)
    for pair in (-1, True, 1, 2):
        with pytest.raises(ValueError):
            stereo.startup(pair, data)
    with pytest.raises(ValueError):
        stereo.load_table(0, calls, raw[:-1] + b"1")
    with pytest.raises(ValueError):
        table.load_table(raw, profile.controls, key="gray", startup=calls)
    calls[0][1]["input_pair"] = list(stereo.PAIRS[1])
    with pytest.raises(ValueError):
        stereo.load_table(0, calls, raw)


@pytest.mark.skipif("OA_TEST_GRAYST" not in os.environ, reason="optional local stereo data")
@pytest.mark.parametrize("pair", (0, 1))
def test_private_rehearsal(pair):
    path = Path(os.environ["OA_TEST_GRAYST"]) / build.paired.PAIRS[pair]
    data = (path / "startup.json").read_bytes()
    pins = stereo.files(pair, data)
    assert {p.name: build.v.digest(p.read_bytes()) for p in path.iterdir()} == pins
    calls = stereo.startup(pair, data)
    bank = (path / "controls.bin").read_bytes()
    t = stereo.load_table(pair, calls, bank)
    with pytest.raises(ValueError):
        stereo.startup(1 - pair, data)
    with pytest.raises(ValueError):
        stereo.load_table(1 - pair, calls, bank)
    for key in ("gray", "la2", "silver"):
        with pytest.raises(ValueError):
            table.load_table(bank, pins["controls.bin"], key=key, startup=calls)

    recipe = calls[0][1]
    driver = Transcript()
    instance = driver.create(**dict(recipe, resources=[bytes.fromhex(s) for s in recipe["resources"]]))
    for action, *args in calls[1:]:
        if action == "start":
            driver.start(instance)
        else:
            assert action == "read"
            row, word, expected = args
            assert driver.service(instance, read=(row, word, len(expected))) == tuple(expected)
    controls = VirtualControls(driver.service, instance, t)
    controls.verify()
    records = []
    for ordinal, position in build.classic.sweep(stereo.KEY, SPEC):
        target = list(t.values)
        target[ordinal] = position
        driver.calls.clear()
        changed, reached = controls.service(tuple(target))
        assert reached
        if changed is not None:
            assert changed == ordinal
            records.append((ordinal, t.values, driver.calls.copy()))
    assert len(records) == 1867
    assert build.classic.compile_records(stereo.KEY, SPEC, calls, records) == bank
    driver.memory[9, 7] ^= 1
    with pytest.raises(RuntimeError, match="prior coefficients"):
        controls.service((*SPEC["defaults"], 0))
    with pytest.raises(RuntimeError, match="retired"):
        controls.verify()
    driver.destroy(instance)
