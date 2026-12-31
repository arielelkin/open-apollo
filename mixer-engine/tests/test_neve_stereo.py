# SPDX-License-Identifier: GPL-2.0-only
"""Pair identity, native observation replay and optional private Neve checks."""
import os
from pathlib import Path

import pytest

import desktop_classics
from classic_table import _encode
from legacy_1176 import VirtualControls
import neve_stereo as stereo
import neve_table as table
from test_neve_table import load, synthetic, transactions
from tools import build_neve_stereo as build
from tools.build_virtual import digest, encoded, Transcript


def test_paired_pins():
    pins = set()
    for key, code, render_id in (("neve88legst", 52, 2080), ("neve88st", 53, 2190)):
        profile = stereo.for_key(key)
        assert profile.CODE == code and key not in desktop_classics.PROFILES
        assert {p.render_id for p in profile.PROFILES} == {render_id}
        pins.update(sha for p in profile.PROFILES for sha in (p.startup, p.controls))
    assert len(pins) == 8
    for key in ("neve88", "neve88legacy", "unknown"):
        with pytest.raises(KeyError):
            stereo.for_key(key)


@pytest.mark.parametrize("paired,key", stereo.STEREO.items())
def test_paired_compiler(paired, key, monkeypatch, tmp_path):
    raw, source = synthetic(key)
    (tmp_path / "controls.bin").write_bytes(raw)
    (tmp_path / "startup.json").write_bytes(encoded(source))
    mono = desktop_classics.PROFILES[key]
    monkeypatch.setitem(desktop_classics.PROFILES, key, mono._replace(
        controls=digest(raw), startup=digest(encoded(source))))
    profile = stereo.for_key(paired)
    records = list(transactions(load(key, raw, source)))
    plans, pins = [], []
    for pair, inputs in enumerate(profile.PAIRS):
        commands = [w for _, r, o, data in source[1:-1] for w in _encode(r, o, data)]
        if key == "neve88":
            commands.extend(_encode(22, 0, (32,)))
        recipe = dict(render_id=mono.render_id, dsp=1, input_pair=list(inputs), chain=True, stage=True,
                      resources=[], commands=commands)
        route = [["read", 0, 1, [2, 2]], ["read", 6, 1, [2, 2]], ["read", 1, 4, [0]],
                 ["read", 6, 4, [4]], ["read", 0, 7, [2110]], ["read", 0, 9, [mono.render_id]]]
        calls = [["create", recipe], ["read", 1, 1, [2, 2]], *source[1:-1], *route, ["start"], *route]
        bank = table._HEADER.pack(table._MAGIC, paired.encode(), table._startup_hash(calls))
        bank += raw[table._HEADER.size:]
        pins.append(profile.PROFILES[pair]._replace(startup=digest(encoded(calls)), controls=digest(bank)))
        plans.append(({"startup.json": encoded(calls)}, records))
    profile = profile._replace(PROFILES=tuple(pins))
    left, right = build.compile_plans(profile, tmp_path, *plans)
    assert left["controls.bin"] != right["controls.bin"] != raw
    for bad in (left["controls.bin"], raw, bank[:-1]):
        with pytest.raises(ValueError):
            profile.load_table(1, calls, bad)
    with pytest.raises(ValueError):
        profile.load_table(0, calls, left["controls.bin"])
    with pytest.raises(ValueError):
        load(key, bank, calls)
    with pytest.raises(ValueError, match="responses differ"):
        build.compile_plans(profile, tmp_path, plans[0], (right, records[:-1]))
    (tmp_path / "controls.bin").write_bytes(raw[:-1])
    with pytest.raises(ValueError):
        build.compile_plans(profile, tmp_path, *plans)


@pytest.mark.skipif("OA_TEST_NEVEST" not in os.environ, reason="private paired Neve plans")
@pytest.mark.parametrize("pair", (0, 1))
@pytest.mark.parametrize("paired,key", stereo.STEREO.items())
def test_private_rehearsal(pair, paired, key):
    profile = stereo.for_key(paired)
    path = Path(os.environ["OA_TEST_NEVEST"]) / paired / build.paired.PAIRS[pair]
    data = (path / "startup.json").read_bytes()
    assert {p.name: digest(p.read_bytes()) for p in path.iterdir()} == profile.files(pair, data)
    calls = profile.startup(pair, data)
    bank = profile.load_table(pair, calls, (path / "controls.bin").read_bytes())
    recipe = calls[0][1]
    driver = Transcript()
    instance = driver.create(**dict(recipe, resources=[bytes.fromhex(s) for s in recipe["resources"]]))
    assert driver.memory[1, 16] == (145 if key == "neve88" else 200)
    if key == "neve88":
        assert driver.memory[17, 7] == driver.memory[17, 18] == 63
        assert 0 < driver.memory[17, 8] < 0x7f800000 and driver.memory[17, 9] == 0
        assert driver.memory[22, 0] == 32
    for action, *args in calls[1:]:
        if action == "start":
            driver.start(instance)
        else:
            assert action == "read"
            row, word, expected = args
            assert driver.service(instance, read=(row, word, len(expected))) == tuple(expected)
    controls = VirtualControls(driver.service, instance, bank)
    controls.verify()
    count = 0
    for i, value in build.mono.sweep(key):
        if bank.values[i] == value:
            continue
        target = list(bank.values)
        target[i] = value
        assert controls.service(tuple(target)) == (i, True)
        count += 1
    assert count == (234 if key == "neve88" else 230) and bank.values == table.defaults(key)
    driver.destroy(instance)
