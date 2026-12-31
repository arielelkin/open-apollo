# SPDX-License-Identifier: GPL-2.0-only
"""Precision identity checks. Optional owner data runs only on sparse memory."""
from copy import deepcopy
from dataclasses import replace
import json
import os
from pathlib import Path

import pytest

import desktop_1176 as d
import desktop_classics
import grid_table
from test_desktop_1176 import rig  # noqa: F401
from test_desktop_input_1176 import editable_lease
from tools import build_precision as build

CATALOG = json.loads((build.v.ROOT / "vst3/classics.json").read_bytes())
LOCAL = pytest.mark.skipif("OA_TEST_PRECISION" not in os.environ, reason="optional local Precision plans")


def entry(key):
    title = build.TITLES[key]
    return dict(name=title.name, plugin_id=title.plugin_id, sha256=title.dll, render_id=title.catalog,
                vst_ids=[title.vst], ua_xml=[deepcopy(build._REGISTRY)])


@pytest.mark.parametrize("key", build.TITLES)
def test_registry_catalog_and_directory_ids_are_distinct(key):
    title = build.TITLES[key]
    entries = [entry(name) for name in build.TITLES]
    manifest = dict(format=build.MANIFEST_FORMAT, plugins=entries)
    for variant in (key, key + "st"):
        spec = CATALOG[variant]
        selected = build.checked_entry(manifest, variant, spec)
        assert selected == entry(key)
        assert len({build._licence_id(selected), selected["render_id"], spec["id"]}) == 3
        assert spec["id"] == title.descriptor == grid_table.layout_for(variant).render_id
        assert [title.defaults[i] for i in spec["ordinals"]] == spec["defaults"]
        profiles = ((desktop_classics.PROFILES[key],) if variant == key
                    else d.paired_profile(variant).PROFILES)
        for profile in profiles:
            assert profile.board_id == 2064 and profile.render_id == title.descriptor
            assert profile.code == spec["code"]
    # A family answer alone cannot identify any title or DLL.
    for changes in (dict(ua_xml=[]), dict(ua_xml=selected["ua_xml"] * 2),
                    dict(ua_xml=[dict(build._REGISTRY, renderid=title.catalog)]),
                    dict(ua_xml=[dict(build._REGISTRY, vstids=["70AU"])]),
                    dict(vst_ids=["70AU"]), dict(render_id=2064), dict(plugin_id="other"),
                    dict(sha256="0" * 64), dict(name="other")):
        bad = dict(manifest, plugins=[dict(selected, **changes)])
        with pytest.raises(ValueError):
            build.checked_entry(bad, key, CATALOG[key])
    with pytest.raises(ValueError):
        build.checked_entry(dict(manifest, plugins=[*entries, selected]), key, CATALOG[key])


def test_delay_editions_are_not_interchangeable():
    short, long = build.TITLES["pdelay"], build.TITLES["pdelayl"]
    assert short.catalog == long.catalog and short.descriptor == long.descriptor
    assert short.dll != long.dll and short.vst != long.vst
    assert short.defaults[3:5] == (4096, 6553) and long.defaults[3:5] == (10922, 16384)
    assert grid_table.PRECISION["pdelay"].first != grid_table.PRECISION["pdelayl"].first
    with pytest.raises(ValueError):
        build.checked_entry(dict(format=build.MANIFEST_FORMAT, plugins=[entry("pdelayl")]),
                            "pdelay", CATALOG["pdelay"])


@LOCAL
@pytest.mark.parametrize("key", build.TITLES)
@pytest.mark.parametrize("mode", ("rec", "mon"))
def test_local_input_family_query_and_full_restore(rig, key, mode):
    root = Path(os.environ["OA_TEST_PRECISION"])
    physical = key + "-" + mode
    bundle = d.load_bundle(root / physical, key=physical)
    bank = d.load_bundle(root / key, key=key)
    host, _ = editable_lease(rig, bundle, bank, int(mode == "mon"))
    title = build.TITLES[key]
    assert host.render_ids == (title.descriptor,) and host.board_ids == (2064,)
    for ident in (title.descriptor, title.catalog):
        rig.words[ident - d.plugin_license.BOARD_BASE] = 0x81000000
    rig.words[2064 - d.plugin_license.BOARD_BASE] = 0
    assert not host.start()
    rig.driver.create.assert_not_called()
    host, memory = editable_lease(rig, bundle, bank, int(mode == "mon"))
    assert host.start()
    assert memory.calls[0][1]["render_id"] == title.descriptor
    initial = host._controls.values
    for i, top in enumerate(CATALOG[key]["maxima"]):
        value = 0 if initial[i] else top
        assert host.input_set(i, value) == value
    for i in reversed(range(len(CATALOG[key]["ordinals"]))):
        assert host.input_set(i, initial[i]) == initial[i]
    assert host._controls.values == initial
    host.destroy(running=True)
    assert memory.instance is None


@LOCAL
@pytest.mark.parametrize("suffix,pair", [("", None), ("st", 0), ("st", 1)])
def test_wrong_delay_startup_or_control_bank_fails_before_board_query(rig, monkeypatch, suffix, pair):
    root = Path(os.environ["OA_TEST_PRECISION"])

    def load(key):
        folder = root / (key + suffix)
        if pair is not None:
            folder /= ("12", "34")[pair]
        return d.load_bundle(folder, key=key + suffix, pair=pair)

    def unexpected(fd):
        pytest.fail("queried board for mismatched title")

    monkeypatch.setattr(d.hardware, "board_query", unexpected)
    short, long = load("pdelay"), load("pdelayl")
    for bad in (replace(short, startup=long.startup), replace(short, table=long.table)):
        with pytest.raises(ValueError):
            d.Host(42, bad, streaming=True, capacity=4, lane=2 * (pair or 0), peers=lambda: (0, 0))
    rig.driver.create.assert_not_called()


def test_channel_equivalent_factory_state_requires_all_five_eq_resumes():
    class Capture:
        parent = 0x10000
        this = parent + 0xcc8
        defaults_values = build.TITLES["pchannel"].defaults

        def __init__(self):
            self.shadow = {12: 101, 115: 101}
            self.bands = [self.parent + 0x550 + 0x148*i for i in range(5)]
            self.routes = {4*i+j: (band, j) for i, band in enumerate(self.bands)
                           for j in range(6 if i == 4 else 4)}
            self.routes.update({22+i: (self.this, i) for i in range(10)})
            self.resumed = []

        def rq(self, addr):
            if addr in self.bands:
                return 0x1802d4bf8
            assert addr == 0x1802d4bf8 + 0x38
            return 0x1800d98e0

        def call(self, fn, receiver):
            assert fn == 0x1800d98e0 and self.phase == "original_resume"
            self.resumed.append(receiver)

        def set_control(self, index, value):
            assert (index, value) == (20, 1)
            assert self.resumed == self.bands
            result = {12: 111, 115: 111, 13: 0x3f800000, 14: 0, **dict.fromkeys(range(75, 115, 8), 0)}
            return value, result | getattr(self, "bad", {})

        def read_values(self):
            return self.defaults_values

    build.resume_eq(Capture())
    bad = Capture()
    bad.routes[20] = bad.routes[21]
    with pytest.raises(ValueError, match="routing"):
        build.resume_eq(bad)
    assert not bad.resumed
    for changes in ({13: 0, 14: 0x3f800000}, {75: 0x3f800000}, {115: 110}):
        bad = Capture()
        bad.bad = changes
        with pytest.raises(ValueError, match="did not resume"):
            build.resume_eq(bad)


@LOCAL
@pytest.mark.parametrize("key,pair", [("pchannel", None), ("pchannelst", 0), ("pchannelst", 1)])
def test_channel_strip_wet_eq_from_first_lf1_to_hf2_and_restore(key, pair):
    folder = Path(os.environ["OA_TEST_PRECISION"]) / key
    catalog, index = desktop_classics, key
    if pair is not None:
        folder /= ("12", "34")[pair]
        catalog, index = d.paired_profile(key), pair
    calls = catalog.startup(index, (folder / "startup.json").read_bytes())
    table = catalog.load_table(index, calls, (folder / "controls.bin").read_bytes())

    def state():
        return {offset+i: word for row, offset, data in table.observations if row == 6
                for i, word in enumerate(data)}

    initial = state()
    assert initial[12] == initial[115] == 111
    assert (initial[13], initial[14]) == (0x3f800000, 0)
    assert all(initial[base] == 0 for base in range(75, 115, 8))
    seq = 112
    for i in range(5):
        for value in (8192, 24576, 16384):
            target = list(table.values)
            target[i] = value
            before = state()
            edit = table.plan(tuple(target))
            assert edit.words[3] == edit.words[-1] == seq
            assert edit.words[5] == (6 << 24) + 75 + 8*i
            table.commit(edit, edit.after)
            after = state()
            assert (after[13], after[14]) == (0x3f800000, 0)
            changes = {a for a in after if after[a] != before[a]} - {12, 115}
            assert changes and changes <= set(range(75 + 8*i, 83 + 8*i))
            seq += 3
        assert state() == initial | {12: seq - 3, 115: seq - 3}


def test_channel_mapper_requires_verified_sdk_before_startup(monkeypatch, tmp_path):
    import sys
    from types import SimpleNamespace

    monkeypatch.setitem(sys.modules, "generic_capture", SimpleNamespace(
        GenericCapture=lambda *args, **kwargs: pytest.fail("unverified SDK passed to emulator")))
    sdk = tmp_path / "UAD2SDK.dll"
    monkeypatch.setitem(sys.modules, "prove_sdk_constructor", SimpleNamespace(SDK=sdk))
    for present in (False, True):
        if present:
            sdk.write_bytes(b"wrong SDK")
        with pytest.raises(ValueError, match="pinned Channel Strip SDK"):
            build.channel_capture({})
