# SPDX-License-Identifier: GPL-2.0-only
"""Paired optical admission, controls and optional offline private replay."""
import json
import os
from pathlib import Path

import pytest

import classic_table as table
from gray_stereo import for_key
from desktop_classics import PROFILES
from legacy_1176 import VirtualControls
from tools import build_gray_stereo as build
from tools.build_1176 import Transcript


SPECS = json.loads((build.v.ROOT / "vst3/classics.json").read_bytes())
CODES = {"grayst": 42, "silverst": 43, "la2st": 44, "la2ast": 45}
SHAPES = {"grayst": (43, 12, 13, 18), "silverst": (43, 12, 13, 18),
          "la2st": (43, 12, 18), "la2ast": (24, 24, 24)}
EDITS = {"grayst": 1867, "silverst": 1867, "la2st": 1901, "la2ast": 1854}


@pytest.fixture(params=SHAPES)
def stereo(request):
    return for_key(request.param)


def sample(pair, rid):
    recipe = dict(render_id=rid, input_pair=list(pair), chain=True, stage=True, dsp=1)
    route = [["read", 0, 1, [2, 2]], ["read", 6, 1, [2, 2]], ["read", 1, 4, [0]],
             ["read", 6, 4, [4]], ["read", 0, 7, [2110]], ["read", 0, 9, [rid]]]
    return [["create", recipe], ["read", 1, 1, [2, 2]], *route, ["start"], *route]


@pytest.mark.parametrize("index", (0, 1))
def test_requires_both_widths_taps_and_title(stereo, index):
    spec = SPECS[table.STEREO[stereo.KEY]]
    rid, pair = spec["id"], stereo.PAIRS[index]
    calls = sample(pair, rid)
    assert stereo.KEY not in PROFILES and stereo.CODE == CODES[stereo.KEY]
    assert (stereo.PROFILES[index].code, stereo.PROFILES[index].render_id) == (stereo.CODE, rid)
    assert table.stereo_pair(calls, rid) == pair
    for i in range(1, len(calls)):
        with pytest.raises(ValueError):
            table.stereo_pair(calls[:i] + calls[i+1:], rid)
    for other in ((24, 32), (25, 26), (24, 27), (0, 1)):
        with pytest.raises(ValueError):
            table.stereo_pair(sample(other, rid), rid)
    with pytest.raises(ValueError):
        table.stereo_pair(calls, 2067)
    with pytest.raises(ValueError, match="setter"):
        build.compile_plans(stereo, ({}, [1], spec), ({}, [2], spec))


def test_banks_are_bound_to_stereo_title_and_one_pair(stereo):
    spec = SPECS[table.STEREO[stereo.KEY]]
    calls = sample(stereo.PAIRS[0], spec["id"])
    calls[1:1] = [["read", 6, 14, [1] * 6], ["read", 6, 65, [1]], ["read", 7, 141, [1]],
                  ["read", 9, 7, [1] * 39]]
    data = build.v.encoded(calls)
    raw = table._HEADER.pack(table._MAGIC, stereo.KEY.encode(), table._startup_hash(calls),
                             *spec["defaults"], *([0] * (5-len(spec["defaults"]))))
    raw += bytes(4 * sum(n * width for n, width in table._layout(stereo.KEY)))
    profile = stereo.PROFILES[0]._replace(startup=build.v.digest(data), controls=build.v.digest(raw))
    stereo = stereo._replace(PROFILES=(profile, stereo.PROFILES[1]))
    t = stereo.load_table(0, stereo.startup(0, data), raw)
    first = 8 if spec["id"] == 2075 else 1
    for i, size in enumerate(SHAPES[stereo.KEY]):
        target = list(t.values)
        target[i] = 0 if target[i] else 1
        edit = t.plan(tuple(target))
        assert len(edit.words) == size and edit.words[3] == edit.words[-1] == first + 3*i
        t.commit(edit, edit.after)
    for pair in (-1, True, 1, 2):
        with pytest.raises(ValueError):
            stereo.startup(pair, data)
    with pytest.raises(ValueError):
        stereo.load_table(0, calls, raw[:-1] + b"1")
    for key in (set(table.STEREO) | set(table.STEREO.values())) - {stereo.KEY}:
        with pytest.raises(ValueError):
            table.load_table(raw, profile.controls, key=key, startup=calls)
    calls[0][1]["input_pair"] = list(stereo.PAIRS[1])
    with pytest.raises(ValueError):
        stereo.load_table(0, calls, raw)


@pytest.mark.parametrize("pair", (0, 1))
def test_private_rehearsal(stereo, pair):
    variable = "OA_TEST_" + stereo.KEY.upper()
    if variable not in os.environ:
        pytest.skip(f"optional local {variable} profiles")
    spec = SPECS[table.STEREO[stereo.KEY]]
    path = Path(os.environ[variable]) / build.paired.PAIRS[pair]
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
    for key in set(table.STEREO) - {stereo.KEY}:
        with pytest.raises(ValueError):
            for_key(key).startup(pair, data)
        with pytest.raises(ValueError):
            for_key(key).load_table(pair, calls, bank)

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
    initial = t.values
    controls = VirtualControls(driver.service, instance, t)
    controls.verify()
    records = []
    for ordinal, position in build.classic.sweep(stereo.KEY, spec):
        target = list(t.values)
        target[ordinal] = position
        driver.calls.clear()
        changed, reached = controls.service(tuple(target))
        assert reached
        if changed is not None:
            assert changed == ordinal
            records.append((ordinal, t.values, driver.calls.copy()))
    assert len(records) == EDITS[stereo.KEY]
    assert build.classic.compile_records(stereo.KEY, spec, calls, records) == bank
    driver.memory[t.observations[0][:2]] ^= 1
    with pytest.raises(RuntimeError, match="prior coefficients"):
        controls.service(initial)
    with pytest.raises(RuntimeError, match="retired"):
        controls.verify()
    driver.destroy(instance)
