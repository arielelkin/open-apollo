"""Use the captured mixer maps with a synthetic driver and carrier recipes."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from hardware import HardwareRouter
from helper_tree import HelperTree
from plugin_native_chain import NativeChainBackend
from plugin_publication import Publisher
from plugin_transactions import Outcome, PluginTransactions
from state_tree import StateTree
from synthetic_native_chain import Driver, Source, compose, slot


def rig(model, *, stereo=False, overrides=None, rename=None, path=None):
    tree = StateTree()
    tree.load_device_map(path or Path(__file__).parents[1] / "device_maps" / f"device_map_apollo_{model}.json")
    for i in range(14, 18):
        tree.set_value(f"/devices/0/inputs/{i}/Stereo", stereo)
    if rename:
        for i, name in rename.items():
            tree.set_value(f"/devices/0/inputs/{i}/Name", name)
    router = HardwareRouter(SimpleNamespace(connected=False), tree, input_buses=overrides)
    sources = [Source("demo", i) for i in (0, 14, 15, 16, 17)]
    sources.extend(Source("demo", i, (i, i + 1)) for i in (14, 16))
    backend = NativeChainBackend(
        Publisher(tree, HelperTree(), owner="test"), Driver(), sources, composer=compose,
        virtual_inputs=True, stereo=True, mapped_virtual_buses=router.mapped_virtual_buses)
    return tree, backend


def offered(backend):
    return {tuple(cap["channels"]) for cap in backend.capabilities()}


@pytest.mark.parametrize("stereo", [False, True])
def test_x4_existing_virtual_routes(stereo):
    _, backend = rig("x4", stereo=stereo)
    assert offered(backend) == {(0,), (14,), (15,), (16,), (17,), (14, 15), (16, 17)}
    assert backend.prepare(slot(0, 14), "demo").status is Outcome.CONFIRMED
    assert backend.driver.pairs == [(0x18, 0x19 if stereo else 32)]


@pytest.mark.parametrize("stereo", [False, True])
def test_x8p_does_not_offer_virtual_effects_on_adat_or_spdif(stereo):
    _, backend = rig("x8p", stereo=stereo)
    backend.add_providers([Source("arrived later", 14), Source("arrived later", 16, (16, 17))])
    assert offered(backend) == {(0,)}
    for i in range(14, 18):
        for name in ("demo", "arrived later"):
            assert backend.prepare(slot(0, i), name).status is Outcome.FAILED
    assert not backend.driver.calls


@pytest.mark.parametrize("changes", [
    {"rename": {14: "VIRTUAL 3", 15: "VIRTUAL 4"}},  # first pair at 12 on another layout
    {"rename": {15: ""}},
    {"rename": {17: "VIRTUAL 2"}},
    {"overrides": {"VIRTUAL 2": 0x1f}},
])
def test_each_virtual_leg_requires_one_matching_input_bus(changes):
    _, backend = rig("x4", stereo=True, **changes)
    assert (14, 15) not in offered(backend)
    assert backend.prepare(slot(0, 14), "demo").status is Outcome.FAILED
    assert not backend.driver.calls


@pytest.mark.parametrize("field,value", [("Name", "VIRTUAL 4"), ("IOType", "ADAT")])
def test_queued_load_rechecks_the_partner(field, value):
    tree, backend = rig("x4", stereo=True)
    assert (14, 15) in offered(backend)
    tree.set_value(f"/devices/0/inputs/15/{field}", value)
    assert backend.prepare(slot(0, 14), "demo").status is Outcome.FAILED
    assert not backend.driver.calls
    assert (14, 15) not in offered(backend)
    assert (14,) in offered(backend)


def test_unloading_uses_the_owned_route_after_a_label_change():
    tree, backend = rig("x4")
    tx = PluginTransactions(backend.publisher, backend)
    assert tx.load(slot(0, 14), "demo").committed
    tree.set_value("/devices/0/inputs/14/Name", "VIRTUAL 3")
    assert tx.unload(slot(0, 14)).committed
    assert not backend.driver.active and not tx.quarantined


def test_duplicate_on_another_leg_after_admission():
    tree, backend = rig("x4", stereo=True)
    assert (14, 15) in offered(backend)
    tree.set_value("/devices/0/inputs/17/Name", "VIRTUAL 2")
    assert backend.prepare(slot(0, 14), "demo").status is Outcome.FAILED
    assert (14, 15) not in offered(backend)
    assert not backend.driver.calls


def test_relabeling_an_adat_channel_cannot_authorize_a_late_virtual_recipe():
    tree, backend = rig("x8p")
    tree.set_value("/devices/0/inputs/14/Name", "VIRTUAL 1")
    tree.set_value("/devices/0/inputs/14/IOType", "Virtual")
    tree.set_value("/devices/0/inputs/18/Name", "ADAT 7")
    backend.add_providers([Source("late", 14)])
    assert backend.prepare(slot(0, 14), "late").status is Outcome.FAILED
    assert offered(backend) == {(0,)}
    assert not backend.driver.calls


def test_missing_name_does_not_hide_duplicates_above_the_hole(tmp_path):
    source = Path(__file__).parents[1] / "device_maps" / "device_map_apollo_x4.json"
    data = json.loads(source.read_text())
    data["controls"] = [c for c in data["controls"] if c["path"] != "/devices/0/inputs/16/Name"]
    for c in data["controls"]:
        if c["path"] == "/devices/0/inputs/17/Name":
            c["value"] = "VIRTUAL 2"
    saved = tmp_path / "sparse.json"
    saved.write_text(json.dumps(data))
    _, backend = rig("x4", path=saved, stereo=True)
    assert (14, 15) not in offered(backend)
    assert backend.prepare(slot(0, 14), "demo").status is Outcome.FAILED
    assert not backend.driver.calls


def test_linked_follower_is_not_an_edit_target():
    tree, backend = rig("x4", stereo=True)
    for key, value in (("NativeMaxInserts", backend.max_inserts),
                       ("NativeMaxInstances", backend.max_instances)):
        tree.add_runtime_property("/" + key, {"type": "int", "value": value})
    assert not backend.accepts_chain_edit(slot(0, 15), "demo", "")
    assert not backend.driver.calls


@pytest.mark.parametrize("model,expected", [("x4", True), ("x8p", False)])
def test_registered_host_matches_named_bus(model, expected, monkeypatch):
    import hardware
    from plugin_native import register_native

    tree, _ = rig(model)
    driver = Driver()
    monkeypatch.setattr("plugin_native.PluginDriver", lambda fd: driver)
    features = (hardware.UA_FEAT2_PLUGIN_CHAIN | hardware.UA_FEAT2_PLUGIN_SWAP |
                hardware.UA_FEAT2_PLUGIN_VIRTUAL_INPUTS)
    hw = SimpleNamespace(connected=True, fd=5, features2=lambda: features,
                         get_driver_param=lambda _: 48000)
    router = HardwareRouter(hw, tree)

    class Recipes(list):
        composer = staticmethod(compose)

    recipes = Recipes([Source("first", 14)])
    backend, tx = register_native(tree, HelperTree(), hw, recipes,
                                  mapped_virtual_buses=router.mapped_virtual_buses)
    assert ((14,) in offered(backend)) is expected
    assert tx.load(slot(0, 14), "first").committed is expected
    if expected:
        assert tx.unload(slot(0, 14)).committed
    else:
        assert not driver.calls
