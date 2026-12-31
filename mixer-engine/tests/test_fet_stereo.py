# SPDX-License-Identifier: GPL-2.0-only
"""Separate stereo 1176 pins, compiler checks and optional sparse SERVICE replay."""
import os
from pathlib import Path

import pytest

import desktop_classics
import fet_stereo
import fet_table
from legacy_1176 import VirtualControls
from test_fet_table import fixture, SPECS, sweep
from tools import build_fet_stereo as build
from tools.build_virtual import digest, encoded, Transcript


def test_only_verified_stereo_variants():
    pins = set()
    for key, code in (("1176sest", 46), ("revast", 47), ("aest", 48)):
        stereo = fet_stereo.for_key(key)
        assert stereo.CODE == code and key not in desktop_classics.PROFILES
        for profile in stereo.PROFILES:
            assert profile.code == code and profile.render_id == SPECS[fet_table.STEREO[key]]["id"]
            pins.update((profile.startup, profile.controls))
    assert len(pins) == 12
    for key in ("revest", "1176st", "reva", "ae", "1176se"):
        with pytest.raises(KeyError):
            fet_stereo.for_key(key)


@pytest.mark.parametrize("key,variant", fet_table.STEREO.items())
def test_compiler_requires_verified_source_and_stereo_edits(key, variant, monkeypatch, tmp_path):
    mono, source = fixture(variant)
    for name, raw in (("controls.bin", mono), ("startup.json", encoded(source))):
        (tmp_path / name).write_bytes(raw)
    profile = desktop_classics.PROFILES[variant]
    monkeypatch.setitem(desktop_classics.PROFILES, variant, profile._replace(
        controls=digest(mono), startup=digest(encoded(source))))
    stereo = fet_stereo.for_key(key)
    profiles, plans = [], []
    for pair, inputs in enumerate(stereo.PAIRS):
        rid = profile.render_id
        recipe = dict(render_id=rid, dsp=1, input_pair=list(inputs), chain=True, stage=True, resources=[])
        route = [["read", 0, 1, [2, 2]], ["read", 6, 1, [2, 2]], ["read", 1, 4, [0]],
                 ["read", 6, 4, [4]], ["read", 0, 7, [2110]], ["read", 0, 9, [rid]]]
        calls = [["create", recipe], ["read", 1, 1, [2, 2]], *source[2:], *route, ["start"], *route]
        raw = fet_table._HEADER.pack(fet_table._MAGIC, key.encode(), fet_table._startup_hash(calls),
                                     *SPECS[variant]["defaults"]) + mono[fet_table._HEADER.size:]
        profiles.append(stereo.PROFILES[pair]._replace(startup=digest(encoded(calls)), controls=digest(raw)))
        table = fet_table.load_table(raw, digest(raw), key=key, startup=calls)
        if variant != "1176se":
            assert table.plan((*table.values[:3], 24576, table.values[4])) is None
            assert table.values[3] == 21822
        edits = []
        for index, value in build.probes(SPECS[variant]):
            values = list(table.values)
            values[index] = value
            edit = table.plan(tuple(values))
            if edit:
                edits.append(edit)
                table.commit(edit, edit.after)
        plans.append(({"startup.json": encoded(calls)}, edits))
    stereo = stereo._replace(PROFILES=tuple(profiles))
    left, right = build.compile_plans(stereo, tmp_path, *plans)
    assert left["controls.bin"] != right["controls.bin"] != mono
    for pair in (-1, 0, True, 2):
        with pytest.raises(ValueError):
            stereo.startup(pair, right["startup.json"])
    for bank in (left["controls.bin"], mono, raw[:-1]):
        with pytest.raises(ValueError):
            stereo.load_table(1, calls, bank)
    with pytest.raises(ValueError, match="class or startup"):
        fet_table.load_table(raw, digest(raw), key=variant, startup=calls)
    with pytest.raises(ValueError, match="setter"):
        build.compile_plans(stereo, tmp_path, plans[0], (right, edits[:-1]))
    for _, changes in plans:
        changes[0] = changes[0]._replace(after=())
    with pytest.raises(ValueError, match="edit differs"):
        build.compile_plans(stereo, tmp_path, *plans)
    (tmp_path / "controls.bin").write_bytes(raw)
    with pytest.raises(ValueError, match="unexpected FET table"):
        build.compile_plans(stereo, tmp_path, *plans)


@pytest.mark.skipif("OA_TEST_FETST" not in os.environ, reason="optional local stereo data")
@pytest.mark.parametrize("key,variant", fet_table.STEREO.items())
@pytest.mark.parametrize("pair", (0, 1))
def test_private_rehearsal(key, variant, pair):
    stereo = fet_stereo.for_key(key)
    path = Path(os.environ["OA_TEST_FETST"]) / key / build.paired.PAIRS[pair]
    data = (path / "startup.json").read_bytes()
    assert {p.name: digest(p.read_bytes()) for p in path.iterdir()} == stereo.files(pair, data)
    calls = stereo.startup(pair, data)
    bank = (path / "controls.bin").read_bytes()
    table = stereo.load_table(pair, calls, bank)
    for other in fet_table.STEREO:
        if other != key:
            with pytest.raises(ValueError):
                fet_stereo.for_key(other).startup(pair, data)
            with pytest.raises(ValueError):
                fet_stereo.for_key(other).load_table(pair, calls, bank)

    recipe = calls[0][1]
    driver = Transcript()
    instance = driver.create(**dict(recipe, resources=[bytes.fromhex(s) for s in recipe["resources"]]))
    assert driver.memory[1, 16] == (200 if variant == "1176se" else 145)
    for action, *args in calls[1:]:
        if action == "start":
            driver.start(instance)
        else:
            assert action == "read"
            row, word, expected = args
            assert driver.service(instance, read=(row, word, len(expected))) == tuple(expected)
    controls = VirtualControls(driver.service, instance, table)
    controls.verify()
    count = 0
    for ordinal, position in sweep(variant, SPECS[variant]):
        target = list(table.values)
        target[ordinal] = position
        driver.calls.clear()
        changed, reached = controls.service(tuple(target))
        assert reached
        if changed is not None:
            assert changed == ordinal
            count += 1
        else:
            assert not driver.calls
    assert count == (6599 if variant == "1176se" else 485)
    driver.memory[6, 12 if variant == "1176se" else 59] ^= 1
    with pytest.raises(RuntimeError, match="prior coefficients"):
        controls.service(tuple(SPECS[variant]["defaults"]))
    with pytest.raises(RuntimeError, match="retired"):
        controls.verify()
    driver.destroy(instance)
