# SPDX-License-Identifier: GPL-2.0-only
"""Paired Legacy factory controls and optional private sparse replay."""
import os
from pathlib import Path

import pytest

import desktop_classics
import legacy_1176_table as legacy
import ln_stereo
from legacy_1176 import VirtualControls
from test_legacy_1176_table import records
from tools import build_ln_stereo as build
from tools.build_virtual import digest, encoded, Transcript


def test_separate_factory_pair():
    stereo = ln_stereo.for_key("lnst")
    assert stereo.CODE == 49 and stereo.KEY not in desktop_classics.PROFILES
    first, second = stereo.PROFILES
    assert first.render_id == second.render_id == 2054
    assert first.startup != second.startup and first.controls == second.controls
    for other in ("1176", "ln", "1176sest"):
        with pytest.raises(KeyError):
            ln_stereo.for_key(other)


def test_compile_requires_both_routes_factory_and_native_edits(tmp_path):
    stereo = ln_stereo.for_key("lnst")
    bank = legacy._compile(records())
    (tmp_path / "legacy1176.bin").write_bytes(bank)
    profiles, plans = [], []
    for pair, inputs in enumerate(stereo.PAIRS):
        table = ln_stereo._FactoryPair(bank, 16)
        recipe = dict(render_id=2054, dsp=1, input_pair=list(inputs), chain=True, stage=True, resources=[])
        route = [["read", 0, 1, [2, 2]], ["read", 6, 1, [2, 2]], ["read", 1, 4, [0]],
                 ["read", 6, 4, [4]], ["read", 0, 7, [2110]], ["read", 0, 9, [2054]]]
        calls = [["create", recipe], ["read", 1, 1, [2, 2]], ["read", 1, 16, [200]],
                 *[["read", r, o, list(words)] for r, o, words in table.observations],
                 *route, ["start"], *route]
        raw = encoded(calls)
        profiles.append(stereo.PROFILES[pair]._replace(startup=digest(raw), controls=digest(bank)))
        edits = []
        for ratio in (4, 0):
            edit = table.plan((*table.values[:4], ratio))
            edits.append(edit)
            table.commit(edit, edit.after)
        plans.append(({"startup.json": raw}, edits))

    stereo = stereo._replace(PROFILES=tuple(profiles))
    left, right = build.compile_plans(stereo, tmp_path, *plans)
    assert left["controls.bin"] == right["controls.bin"] == bank
    for wrong_pair in (0, True, 2, -1):
        with pytest.raises(ValueError):
            stereo.load_table(wrong_pair, calls, bank)
    with pytest.raises(ValueError, match="Legacy table"):
        stereo.load_table(1, calls, bank[:-1])
    table = stereo.load_table(1, calls, bank)
    assert table.values == (16384, 20480, 16384, 21823, 0)
    assert table.quantize((*table.values[:3], 21824, 0)) == table.values
    assert not legacy.is_factory_input(table)
    for frame, seq in zip([table.words, *(edit.words for edit in edits)], (16, 17, 20)):
        assert frame[161] == frame[177] == seq and frame[1] >> 24 == 6
    calls[3][3][0] ^= 1
    with pytest.raises(ValueError, match="digest"):
        stereo.load_table(1, calls, bank)
    changed = stereo._replace(PROFILES=(profiles[0], profiles[1]._replace(startup=digest(encoded(calls)))))
    with pytest.raises(ValueError, match="factory observations"):
        changed.load_table(1, calls, bank)
    with pytest.raises(ValueError, match="setter"):
        build.compile_plans(stereo, tmp_path, plans[0], (right, edits[:-1]))
    for _, changes in plans:
        words = list(changes[0].words)
        words[99] ^= 1  # Row 9 word 0 has no live readback. Still compare it offline.
        changes[0] = changes[0]._replace(words=tuple(words))
    with pytest.raises(ValueError, match="edit differs"):
        build.compile_plans(stereo, tmp_path, *plans)


@pytest.mark.skipif("OA_TEST_LNST" not in os.environ, reason="optional local stereo data")
@pytest.mark.parametrize("pair", (0, 1))
def test_private_rehearsal(pair):
    stereo = ln_stereo.for_key("lnst")
    path = Path(os.environ["OA_TEST_LNST"]) / build.paired.PAIRS[pair]
    data = (path / "startup.json").read_bytes()
    assert {p.name: digest(p.read_bytes()) for p in path.iterdir()} == stereo.files(pair, data)
    calls = stereo.startup(pair, data)
    table = stereo.load_table(pair, calls, (path / "controls.bin").read_bytes())
    recipe = calls[0][1]
    driver = Transcript()
    instance = driver.create(**dict(recipe, resources=[bytes.fromhex(s) for s in recipe["resources"]]))
    assert driver.memory[1, 16] == 200 and len(recipe["commands"]) == 251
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
    for ordinal, position in legacy._sweep():
        target = list(table.values)
        target[ordinal] = position
        driver.calls.clear()
        changed, reached = controls.service(tuple(target))
        assert reached
        if changed is None:
            assert not driver.calls
            continue
        assert changed == ordinal and len(driver.calls) == 27
        assert table.words[161] == table.words[177] == 17 + 3 * count
        count += 1
    assert count == 4540
    driver.memory[6, 14] ^= 1
    with pytest.raises(RuntimeError, match="prior coefficients"):
        controls.service(legacy.INPUT_INITIAL)
    with pytest.raises(RuntimeError, match="retired"):
        controls.verify()
    driver.destroy(instance)
