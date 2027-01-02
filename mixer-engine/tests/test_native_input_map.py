"""Use captured and generated mixer maps with a synthetic driver and carrier recipes."""
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from hardware import HardwareRouter
from helper_tree import HelperTree
from plugin_native_chain import NativeChainBackend
from plugin_publication import Publisher
from plugin_test_support import MemoryWriter
from plugin_transactions import Outcome, PluginTransactions
from state_tree import StateTree
from synthetic_native_chain import Driver, Source, compose, slot
from ua_mixer_daemon import MixerClient, MixerDaemon, descriptor_model, generate_device_map


ANALOG = {(0,), (1,), (2,), (3,), (0, 1), (2, 3)}
VIRTUAL = {(14,), (15,), (16,), (17,), (14, 15), (16, 17)}


def rig(model, *, stereo=False, overrides=None, rename=None, path=None, descriptor=None):
    tree = StateTree()
    tree.load_device_map(path or Path(__file__).parents[1] / "device_maps" / f"device_map_apollo_{model}.json")
    for i in (0, 1, 2, 3, 14, 15, 16, 17):
        tree.set_value(f"/devices/0/inputs/{i}/Stereo", stereo)
    if rename:
        for i, name in rename.items():
            tree.set_value(f"/devices/0/inputs/{i}/Name", name)
    router = HardwareRouter(SimpleNamespace(connected=False), tree, input_buses=overrides, model=descriptor)
    sources = [Source("demo", channels[0], channels) for channels in ANALOG | VIRTUAL]
    backend = NativeChainBackend(
        Publisher(tree, HelperTree(), owner="test"), Driver(), sources, composer=compose,
        virtual_inputs=True, stereo=True, mapped_native_buses=router.mapped_native_buses)
    return tree, backend


def offered(backend):
    return {tuple(cap["channels"]) for cap in backend.capabilities()}


def daemon_for(tree, backend):
    tree.add_runtime_property("/plugins/0/Name", {"type": "string", "value": "demo"})
    tx = PluginTransactions(backend.publisher, backend)
    return MixerDaemon(tree, None, helper_tree=backend.publisher.helper,
                       plugin_transactions=tx, plugin_hosting=True)


def dispatch(daemon, path, value, suffix="/value"):
    client = MixerClient(None, MemoryWriter())
    daemon._dispatch(client, f'set {path}{suffix}?func_id=17 {json.dumps(value)}')
    response = json.loads(client.writer.frames[-1].rstrip(b"\0"))
    assert "error" not in response, response
    assert daemon.state.get_value(path) == value


@pytest.mark.parametrize("stereo", [False, True])
def test_x4_existing_virtual_routes(stereo):
    _, backend = rig("x4", stereo=stereo)
    assert offered(backend) == ANALOG | VIRTUAL
    assert backend.prepare(slot(0, 14), "demo").status is Outcome.CONFIRMED
    assert backend.driver.pairs == [(0x18, 0x19 if stereo else 32)]


@pytest.mark.parametrize("stereo", [False, True])
def test_x8p_does_not_offer_virtual_effects_on_adat_or_spdif(stereo):
    _, backend = rig("x8p", stereo=stereo)
    backend.add_providers([Source("arrived later", 14), Source("arrived later", 16, (16, 17))])
    assert offered(backend) == ANALOG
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
    assert offered(backend) == ANALOG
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
    monkeypatch.setattr("plugin_native.PluginDriver", Mock(return_value=driver))
    features = (hardware.UA_FEAT2_PLUGIN_CHAIN | hardware.UA_FEAT2_PLUGIN_SWAP |
                hardware.UA_FEAT2_PLUGIN_VIRTUAL_INPUTS)
    hw = SimpleNamespace(connected=True, fd=5, features2=lambda *, strict: features,
                         get_driver_param=lambda _: 48000)
    router = HardwareRouter(hw, tree, model=descriptor_model("apollo-" + model))

    class Recipes(list):
        composer = staticmethod(compose)

    recipes = Recipes([Source("first", 14)])
    backend, tx = register_native(tree, HelperTree(), hw, recipes,
                                  mapped_native_buses=router.mapped_native_buses)
    assert ((14,) in offered(backend)) is expected
    assert tx.load(slot(0, 14), "first").committed is expected
    if expected:
        assert tx.unload(slot(0, 14)).committed
    else:
        assert not driver.calls


@pytest.mark.parametrize("slug", ["apollo-twin-x", "apollo-twin-mkii"])
def test_generated_twin_only_offers_first_analog_pair(tmp_path, slug):
    path = generate_device_map(slug, cache_dir=tmp_path)
    assert path is not None
    tree, backend = rig(slug, path=path, stereo=True)
    assert offered(backend) == {(0,), (1,), (0, 1)}
    daemon_for(tree, backend)
    assert tree.get_value("/plugins/0/NativeLoadSupported") is False
    for prop in ("NativeLoadSlots", "NativeMonoSlots", "NativeStereoSlots"):
        assert tree.get_value("/plugins/0/" + prop) == ""
    for i in (2, 3):
        tree.set_value(f"/devices/0/inputs/{i}/Name", f"ANALOG {i + 1}")
        tree.set_value(f"/devices/0/inputs/{i}/IOType", "Mic")
    assert not backend.add_providers([Source("late", 2, (2, 3))])
    assert not backend.driver.calls


@pytest.mark.parametrize("slug,expected", [
    ("apollo-x4", ANALOG | VIRTUAL),
    ("apollo-x8p", ANALOG),
    ("apollo-twin-x", {(0,), (1,), (0, 1)}),
    ("apollo-twin-mkii", {(0,), (1,), (0, 1)}),
    ("apollo-x16d", set()),  # Dante has the same bus numbers as analog.
    ("realtime-rack-madi", set()),
])
def test_known_model_limits_x4_fallback_map(slug, expected):
    model = descriptor_model(slug)
    assert model is not None
    _, backend = rig("x4", descriptor=model)
    assert offered(backend) == expected
    for channels in (ANALOG | VIRTUAL) - expected:
        first = channels[0]
        assert not backend.add_providers([Source("late", first, channels)])
        assert backend.prepare(slot(0, first), "demo").status is Outcome.FAILED
    assert not backend.driver.calls


@pytest.mark.parametrize("model", ["x4", "x8p"])
@pytest.mark.parametrize("stereo", [False, True])
def test_analog_source_switch_preserves_route(model, stereo):
    tree, backend = rig(model, stereo=stereo, descriptor=descriptor_model("apollo-" + model))
    tree.set_value("/devices/0/inputs/0/IOType", "Line")
    tree.set_value("/devices/0/inputs/1/preamps/0/HiZ", True)
    assert ANALOG <= offered(backend)
    tx = PluginTransactions(backend.publisher, backend)
    assert tx.load(slot(0, 0), "demo").committed
    assert backend.driver.pairs == [(0, 1 if stereo else 32)]
    assert tx.unload(slot(0, 0)).committed


@pytest.mark.parametrize("index,field,value", [
    (3, "Name", "DANTE 4"),
    (3, "IOType", "Dante"),
    (17, "Name", "ANALOG 4"),
])
def test_queued_analog_pair_rechecks_each_route(index, field, value):
    tree, backend = rig("x4", stereo=True)
    assert (2, 3) in offered(backend)
    tree.set_value(f"/devices/0/inputs/{index}/{field}", value)
    assert (2, 3) not in offered(backend)
    assert (2,) in offered(backend)
    assert backend.prepare(slot(0, 2), "demo").status is Outcome.FAILED
    assert not backend.driver.calls


def test_invalid_analog_label_does_not_prevent_retirement():
    tree, backend = rig("x4", stereo=True)
    tx = PluginTransactions(backend.publisher, backend)
    for index in (0, 1):
        assert tx.load(slot(index, 2), "demo").committed
    tree.set_value("/devices/0/inputs/3/Name", "ANALOG " + "9" * 5000)
    assert (2, 3) not in offered(backend)
    for index in (0, 1):
        assert tx.unload(slot(index, 2)).committed
    assert not backend.driver.active and not backend.driver.memory and not tx.quarantined


@pytest.mark.parametrize("model,expected", [(None, set()), ("twin-x", set()), ("x4", {(2,)})])
def test_single_insert_registration_and_prepare_enforce_the_map(monkeypatch, model, expected):
    from plugin_native import register_native
    from synthetic_native import Driver as SingleDriver, Provider

    tree, _ = rig("x4")
    hw = SimpleNamespace(connected=True, fd=5, features2=lambda *, strict: 0,
                         get_driver_param=lambda _: 48000)
    driver = SingleDriver()
    monkeypatch.setattr("plugin_native.PluginDriver", Mock(return_value=driver))
    provider = Provider()
    callback = None
    if model:
        router = HardwareRouter(hw, tree, model=descriptor_model("apollo-" + model))
        callback = router.mapped_native_buses
    backend, _ = register_native(tree, HelperTree(), hw, provider, mapped_native_buses=callback)
    assert offered(backend) == expected
    tree.set_value("/devices/0/inputs/2/IOType", "ADAT")
    assert backend.prepare(provider.slot, provider.name).status is Outcome.FAILED
    assert not driver.calls


def test_descriptor_bus_must_match_even_with_router_overrides():
    model = descriptor_model("apollo-x4")
    inputs = list(model.inputs)
    inputs[3] = ("ANALOG 4", 7)
    inputs[18] = ("VIRTUAL 5", 24)  # second descriptor entry for Virtual 1's bus
    model.inputs = tuple(inputs)
    _, backend = rig("x4", descriptor=model, overrides={})
    assert offered(backend) == (ANALOG | VIRTUAL) - {(3,), (2, 3), (14,), (14, 15)}
    assert not backend.driver.calls


@pytest.mark.parametrize("saved", [False, True])
def test_custom_analog_name_keeps_loadable_route(saved):
    tree, backend = rig("x4", descriptor=descriptor_model("apollo-x4"),
                        rename={2: "Voice"} if saved else None)
    daemon = daemon_for(tree, backend)
    if not saved:
        dispatch(daemon, "/devices/0/inputs/2/Name", "Voice")
    for prop in ("NativeMonoSlots", "NativeStereoSlots"):
        assert slot(0, 2) in tree.get_value("/plugins/0/" + prop).split(",")
    dispatch(daemon, slot(0, 2) + "/EffectName", "demo")
    assert backend.driver.pairs == [(2, 32)]
    dispatch(daemon, "/devices/0/inputs/2/Name", "DANTE 3")
    assert slot(0, 2) not in tree.get_value("/plugins/0/NativeLoadSlots").split(",")
    dispatch(daemon, slot(0, 2) + "/EffectName", "")
    assert not backend.driver.active and not backend.driver.memory


def test_catalogue_recovers_from_saved_conflict_and_live_mode_change():
    tree, backend = rig("x4", rename={17: "ANALOG 4"})
    daemon = daemon_for(tree, backend)
    stereo = "/plugins/0/NativeStereoSlots"
    assert slot(0, 2) not in tree.get_value(stereo).split(",")
    assert not backend.add_providers([Source("late", 3)])
    dispatch(daemon, "/devices/0/inputs/17/Name", "VIRTUAL 4")
    assert slot(0, 2) in tree.get_value(stereo).split(",")
    dispatch(daemon, "/devices/0/inputs/3/IOType", "Dante")
    assert slot(0, 2) not in tree.get_value(stereo).split(",")
    dispatch(daemon, "/devices/0/inputs/3/IOType", "Line")
    assert slot(0, 2) in tree.get_value(stereo).split(",")
    assert not backend.driver.calls
    assert backend.prepare(slot(0, 3), "late").status is Outcome.CONFIRMED


@pytest.mark.parametrize("suffix", ["/values", "//value", "/value/"])
def test_aliases_refresh_catalogue_and_chain_id(suffix):
    tree, backend = rig("x4")
    tree.set_value("/devices/0/DeviceOnline", True)
    daemon = daemon_for(tree, backend)
    label = "/devices/0/inputs/2/Name"
    token = "/devices/0/inputs/2/NativeChainId"
    slots = "/plugins/0/NativeLoadSlots"
    prior = tree.get_value(token)
    assert prior and slot(0, 2) in tree.get_value(slots).split(",")
    dispatch(daemon, label, "DANTE 3", suffix)
    assert not tree.get_value(token)
    assert slot(0, 2) not in tree.get_value(slots).split(",")
    dispatch(daemon, label, "Voice", suffix)
    assert tree.get_value(token) and tree.get_value(token) != prior
    assert slot(0, 2) in tree.get_value(slots).split(",")
    assert not backend.driver.calls


def test_unchanged_routes_skip_catalogue_refresh():
    tree, backend = rig("x4")
    daemon = daemon_for(tree, backend)
    daemon._publish_native_capabilities = Mock(wraps=daemon._publish_native_capabilities)
    for label in ("Voice", "Bajo", "ANALOG 3"):
        dispatch(daemon, "/devices/0/inputs/2/Name", label)
    for mode in ("Line", "Mic"):
        dispatch(daemon, "/devices/0/inputs/2/IOType", mode)
    daemon._publish_native_capabilities.assert_not_called()
    dispatch(daemon, "/devices/0/inputs/2/IOType", "Dante", "/values")
    daemon._publish_native_capabilities.assert_called_once()
    assert slot(0, 2) not in tree.get_value("/plugins/0/NativeLoadSlots").split(",")
    assert not backend.driver.calls


@pytest.mark.parametrize("kind,pinned,rate,expected", [
    (None, False, 48000, None),
    (0xdead, False, 48000, None),
    (0xdead, True, 48000, {(2,)}),
    (0x1f, False, 48000, {(2,)}),  # x4
    (0x1f, False, 44100, None),  # delayed registration
    (0x99, True, 48000, set()),  # Twin X, pinned x4 cannot turn ADAT 1 into analog
])
def test_daemon_map_selection(monkeypatch, tmp_path, kind, pinned, rate, expected):
    import ua_mixer_daemon as daemon
    from synthetic_native import Driver as SingleDriver, Provider

    args = ["daemon", "--preserve-hardware", "--no-metering", "--no-ua-catalogue",
            "--native-plugin-provider", "fake.py"]
    if pinned:
        args += ["--device-map", str(daemon.DEFAULT_DEVICE_MAP)]
    info = None if kind is None else dict(device_type=kind, subsystem_id=0, num_dsps=2, serial=0, fw_version=1)
    hw = SimpleNamespace(connected=True, open=lambda: True, fd=5, features2=lambda *, strict: 0,
                         device_path="ua_apollo0", get_device_info=lambda: info,
                         get_driver_param=lambda _: rate)
    driver = SingleDriver()
    saved = tmp_path / "fake.state.json"
    saved.write_text(json.dumps({"/devices/0/inputs/2/Name/value": "Voice"}))
    monkeypatch.setattr("sys.argv", args)
    monkeypatch.setattr(daemon, "make_backend", lambda args: hw)
    monkeypatch.setattr(daemon, "state_file_for", lambda *args: saved)
    monkeypatch.setattr("plugin_native.PluginDriver", Mock(return_value=driver))
    monkeypatch.setattr("plugin_native.load_provider", lambda path: Provider())
    startup = Mock(side_effect=StopIteration)
    monkeypatch.setattr(daemon, "MixerDaemon", startup)
    with pytest.raises(StopIteration):
        daemon.main()
    backend = startup.call_args.kwargs["plugin_remote_backend"]
    assert (offered(backend) if backend else None) == expected
    if kind == 0x1f:
        tree, router = startup.call_args.args[:2]
        assert tree.get_value("/devices/0/inputs/2/Name") == "Voice"
        assert router._input_bus(2) == 2
    assert not driver.calls


def duo_insert(tmp_path, monkeypatch, latency=0):
    """Generated Twin map with one offline slot and synthetic 1176LN Legacy identity."""
    import native_chain_composer as composer
    from test_plugin_native_chain import synthetic_profile

    slug = "apollo-twin-mkii"
    state = StateTree()
    state.load_device_map(generate_device_map(slug, cache_dir=tmp_path))
    router = HardwareRouter(SimpleNamespace(connected=False), state, model=descriptor_model(slug))
    for channel in (0, 1):
        base = f"/devices/0/inputs/{channel}"
        state.set_value(base + "/Stereo", False)
        assert state.get_value(base + "/Stereo") is False
        assert state.get_value(base + "/Active") is True
    state.set_value("/SampleRate", 48000)
    assert state.get_value("/SampleRate") == 48000
    state.add_runtime_property("/devices/0/inputs/0/RecordPreEffects", dict(type="bool", value=True))
    target = slot(0, 0)
    assert not state.path_exists(target)
    state.add_runtime_property(target + "/EffectName", dict(type="string", value=""))
    state.add_runtime_property(target + "/EffectInstance", dict(type="pointer", value=0))

    def staged(*args, **kwargs):
        chain = composer.compose(*args, **kwargs)
        chain.arguments["stage"] = True
        return chain

    publisher = Publisher(state, HelperTree(), owner="test")
    driver = Driver()
    source = synthetic_profile(tmp_path, monkeypatch, driver, 0, render_id=2054, latency_samples=latency)
    backend = NativeChainBackend(publisher, driver, source, composer=staged, max_inserts=1,
                                 start_staged=True, mapped_native_buses=router.mapped_native_buses)
    buses = router.mapped_native_buses()
    assert (buses[0], buses[1]) == (0, 1)
    assert backend.mapped_inputs() == {0, 1}
    return backend, PluginTransactions(publisher, backend), source.name


def test_duo_staged_mono_monitor_and_release(tmp_path, monkeypatch):
    backend, tx, name = duo_insert(tmp_path, monkeypatch)
    state, helper, driver = backend.publisher.state, backend.publisher.helper, backend.driver
    target, peer = slot(0, 0), "/devices/0/inputs/1"
    before = deepcopy(state.get(peer, recursive=True))
    assert before
    create = Mock(wraps=driver.create)
    driver.create = create
    assert tx.load(target, name).committed
    handle, = driver.active
    assert driver.calls[0] == ("create", handle, True, True)
    assert driver.pairs == [(0, 32)]
    create.assert_called_once()
    request = create.call_args.kwargs
    assert (request["dsp"], request["render_id"]) == (1, 2054)
    # Check the directory WRITE independently of the composer's mask decoder.
    assert request["commands"][:10] == (0x0014000A, 0, 0xA4, 0x40000000, 1, 1, 0x22, 2, 0x846, 2054)
    assert [c for c in driver.calls if c[0] == "write"] == [("write", handle, request["commands"])]
    assert driver.calls.count(("start", handle)) == 1
    start = driver.calls.index(("start", handle))
    for calls in (driver.calls[:start], driver.calls[start+1:]):
        for span in ((0, 0, 3), (0, 4, 2), (0, 7, 1), (0, 9, 1),
                     (1, 1, 2), (1, 4, 1), (10, 1, 2), (10, 4, 1)):
            assert ("read", handle, span) in calls
    words = driver.memory[handle]
    assert (words[0, 0], words[0, 4], words[0, 5]) == (0x40000000, 0x22, 2)
    for row in (0, 1, 10):
        assert (words[row, 1], words[row, 2]) == (1, 1)
    assert (words[0, 7], words[0, 9]) == (0x846, 2054)
    assert words[1, 4] == 4 and not words[10, 4] & 4
    assert (words[1, 16], words[1, 8], words[1, 5]) == (200, 0, 256)
    lease = tx.current_remote_handle(target)
    for tree in (state, helper):
        assert tree.get_value(target + "/EffectInstance") == lease.value
        assert tree.get_value(target + "/EffectName") == name
    assert state.get(peer, recursive=True) == before
    calls = list(driver.calls)
    assert backend.prepare(target, name).status is Outcome.FAILED
    assert driver.calls == calls and tx.current_remote_handle(target) == lease
    assert tx.unload(target).committed
    assert driver.calls[-1] == ("destroy", handle)
    assert not driver.active and not driver.memory and not backend._leases
    assert tx.current_remote_handle(target) is None
    for tree in (state, helper):
        assert tree.get_value(target + "/EffectInstance") == 0
        assert tree.get_value(target + "/EffectName") == ""
    assert state.get(peer, recursive=True) == before
    assert state.get_value("/devices/0/inputs/0/RecordPreEffects") is True


def test_duo_nonzero_latency_requires_compensation_before_io(tmp_path, monkeypatch):
    backend, tx, name = duo_insert(tmp_path, monkeypatch, latency=31)
    result = backend.prepare(slot(0, 0), name)
    assert result.status is Outcome.FAILED and "requires compensation" in result.detail
    assert not backend.driver.calls and tx.current_remote_handle(slot(0, 0)) is None


@pytest.mark.parametrize("active", [False, True])
@pytest.mark.parametrize("fault", [(0, 4), (0, 7), (0, 9), (1, 4), (10, 4)])
def test_duo_bad_route_retires_without_publication(tmp_path, monkeypatch, active, fault):
    from test_plugin_native_chain import corrupt_route

    backend, tx, name = duo_insert(tmp_path, monkeypatch)
    driver, target = backend.driver, slot(0, 0)
    state, helper = backend.publisher.state, backend.publisher.helper
    before = deepcopy((state.root, helper.root))
    tx.publish_on = Mock(wraps=tx.publish_on)
    injected = corrupt_route(driver, fault, active=active)
    result = tx.load(target, name)
    assert injected == [fault]
    tx.publish_on.assert_not_called()
    assert not result.committed and not result.quarantined
    assert driver.calls.count(("start", driver.sequence)) == int(active)
    assert driver.calls[-1] == ("destroy", driver.sequence)
    assert not driver.memory and not driver.active and not backend._leases
    assert tx.current_remote_handle(target) is None
    assert not backend._pending and not backend._chains
    assert (state.root, helper.root) == before


@pytest.mark.parametrize("rollback", [False, True])
def test_duo_session_loss_during_destroy_quarantines(tmp_path, monkeypatch, rollback):
    from test_plugin_native_chain import corrupt_route

    backend, tx, name = duo_insert(tmp_path, monkeypatch)
    driver, target = backend.driver, slot(0, 0)
    if rollback:
        injected = corrupt_route(driver, (0, 4))
    else:
        assert tx.load(target, name).committed
    state, helper = backend.publisher.state, backend.publisher.helper
    before = deepcopy((state.root, helper.root))
    tx.publish_on = Mock(wraps=tx.publish_on)
    destroy = driver.destroy
    before_destroy = []

    def lose_session(native):
        before_destroy.append(tx.publish_on.call_count)
        destroy(native)
        backend.session_valid = lambda: False

    driver.destroy = lose_session
    result = tx.load(target, name) if rollback else tx.unload(target)
    if rollback:
        assert injected == [(0, 4)]
    assert result.quarantined and not result.committed and not result.events
    # Unload preflights on the owner. Neither path publishes after DESTROY.
    assert before_destroy == [0 if rollback else 1]
    assert tx.publish_on.call_count == before_destroy[0]
    assert (state.root, helper.root) == before
    assert not backend.publisher.connected and not driver.valid
    assert [c for c in driver.calls if c[0] == "destroy"] == [("destroy", driver.sequence)]
    calls = list(driver.calls)
    assert tx.unload(target).quarantined and tx.load(target, name).quarantined
    assert driver.calls == calls
