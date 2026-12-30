# SPDX-License-Identifier: GPL-2.0-only
"""Pair-specific EQP startup, controls, readbacks and optional private replay."""
import hashlib
import os
from pathlib import Path

import pytest

import eqp_stereo as stereo
import eqp_table as table
from desktop_classics import PROFILES
from legacy_1176 import VirtualControls
from tools import build_eqp_stereo as build
from tools.build_1176 import Transcript


def sample(pair):
    recipe = dict(render_id=2067, input_pair=list(pair), chain=True, stage=True, dsp=1)
    route = [["read", 0, 1, [2, 2]], ["read", 6, 1, [2, 2]], ["read", 1, 4, [0]],
             ["read", 6, 4, [4]], ["read", 0, 7, [2110]], ["read", 0, 9, [2067]]]
    return [["create", recipe], ["read", 1, 1, [2, 2]], *route, ["start"], *route]


@pytest.mark.parametrize("pair", stereo.PAIRS)
def test_both_route_confirmations_required(pair):
    calls = sample(pair)
    assert stereo.KEY not in PROFILES and stereo.CODE == 12
    assert table.stereo_pair(calls) == pair
    for i in range(1, len(calls)):
        with pytest.raises(ValueError):
            table.stereo_pair(calls[:i] + calls[i+1:])
    for other in ((24, 32), (25, 26), (24, 27)):
        with pytest.raises(ValueError):
            table.stereo_pair(sample(other))
    with pytest.raises(ValueError, match="setter"):
        build.compile_plans(({}, [1] * 35), ({}, [2] * 35))


@pytest.mark.skipif("OA_TEST_EQPST" not in os.environ, reason="optional local stereo data")
@pytest.mark.parametrize("pair", (0, 1))
def test_private_rehearsal(pair):
    path = Path(os.environ["OA_TEST_EQPST"]) / build.paired.PAIRS[pair]
    data = (path / "startup.json").read_bytes()
    pins = stereo.files(pair, data)
    assert {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in path.iterdir()} == pins
    calls = stereo.startup(pair, data)
    bank = (path / "controls.bin").read_bytes()
    t = stereo.load_table(pair, calls, bank)
    with pytest.raises(ValueError):
        stereo.startup(1 - pair, data)
    with pytest.raises(ValueError):
        stereo.load_table(1 - pair, calls, bank)
    with pytest.raises(ValueError):
        table.load_table(bank, pins["controls.bin"], key="eqp", startup=calls)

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
    seen = set()
    records = []
    for ordinal, position in build.eqp.sweep():
        target = list(t.values)
        target[build.eqp.ORDINALS.index(ordinal)] = position
        if tuple(target) != t.values:
            driver.calls.clear()
            controls.service(tuple(target))
            assert t.values == tuple(target)
            seen.add(t.values)
            records.append((t.values, driver.calls.copy()))
    assert len(seen) == 4356 and t.values == table._INITIAL
    assert len(records) == 4533
    if pair == 0:
        files = [{p.name: p.read_bytes() for p in (path.parent / name).iterdir()}
                 for name in build.paired.PAIRS]
        expected = [f.pop("controls.bin") for f in files]
        result = build.paired.replay(stereo, build.eqp.compile_records, *files, records)
        assert [f["controls.bin"] for f in result] == expected
