"""Ordinary input edits must reach both sides of the control-room mix."""

import json
from math import sqrt

import pytest

from hardware import (HardwareRouter, UA_FEAT_BUS_PARAM_SIDE, UA_FEAT_SYSTEM_INFO,
                      set_monitor_taper)
from model_features import load_descriptor
from state_tree import StateTree
from ua_mixer_daemon import (MixerDaemon, apply_runtime_properties,
                             descriptor_input_buses, descriptor_model, find_device_map)

UA_FEAT_PLUGIN_CAPS = 1 << 13  # driver/ua_ioctl.h
INPUTS = "/devices/0/inputs"
CENTER = 1 / sqrt(2)


@pytest.fixture(params=[False, True], ids=["no-strips", "live-strips"])
def mixer(request, backend, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    backend.features = UA_FEAT_BUS_PARAM_SIDE | UA_FEAT_SYSTEM_INFO | UA_FEAT_PLUGIN_CAPS
    backend.input_strips_live = lambda count: request.param

    def start(slug, dsps, rate, preserve=True, saved=None, online=True):
        desc = load_descriptor(slug)
        device = int(desc["device_type"], 16)
        public = int(desc["public_types"][0], 16)
        backend.system_info = dict(device_type=device, public_type=public, num_dsps=dsps,
                                   sample_rate=rate, connected=1)
        backend.connected = online
        backend.get_device_info = lambda: dict(device_type=device, serial=0xABCD)
        path = find_device_map(device, public)
        tree = StateTree()
        tree.load_device_map(path)
        assert tree.device_name == desc["model"]
        apply_runtime_properties(tree)
        if saved:
            state = tmp_path / "saved.json"
            state.write_text(json.dumps(saved))
            tree.enable_persistence(state)
            assert tree.restored == len(saved)
        router = HardwareRouter(backend, tree, model=descriptor_model(slug),
                                input_buses=descriptor_input_buses(slug))
        router.set_model_data(desc)
        daemon = MixerDaemon(tree, router, loaded_map=path, preserve_hardware=preserve)
        daemon._fire_init_complete()
        if saved:
            tree.save_now()
        return daemon

    yield start
    set_monitor_taper(None)


def assert_send(backend, channel, left, right=None):
    # These models map analog input N to bus N (zero-based), sub-param 0.
    for name, side, expected in (("left", backend.bus_params, left),
                                 ("right", backend.bus_params_r, left if right is None else right)):
        values = [v for bus, sub, v in side if bus == channel and sub == 0]
        assert values, (channel, name, "missing monitor write")
        assert values == pytest.approx([expected] * len(values)), (channel, name)


@pytest.mark.parametrize("slug,dsps,preamps", [
    ("apollo-x4", 4, 4), ("apollo-twin-x-gen-2", 2, 2), ("apollo-x8p", 6, 8),
])
@pytest.mark.parametrize("rate", [44100, 48000, 96000])
def test_input_monitor_edits(mixer, backend, slug, dsps, preamps, rate):
    tree = mixer(slug, dsps, rate).state
    for channel in range(preamps):
        root = f"{INPUTS}/{channel}"
        assert tree.get_value(f"{root}/Name/value") == f"ANALOG {channel + 1}"
        for prop, value, expected in [
            ("Mute", True, 0), ("Mute", False, CENTER),
            ("FaderLevel", -6.0, CENTER * 10 ** (-6 / 20)), ("Mute", True, 0),
        ]:
            backend.clear()
            assert tree.set(f"{root}/{prop}/value", value)
            assert_send(backend, channel, expected)


@pytest.mark.parametrize("preserve", [False, True])
@pytest.mark.parametrize("restore", [False, True])
def test_x4_monitor_startup(mixer, backend, preserve, restore):
    saved = {f"{INPUTS}/0/Mute/value": True,
             f"{INPUTS}/1/Mute/value": False,
             f"{INPUTS}/1/FaderLevel/value": -9.0}
    tree = mixer("apollo-x4", 4, 48000, preserve, saved if restore else None).state
    muted = restore or not preserve
    assert tree.get_value(f"{INPUTS}/0/Mute/value") == muted
    assert_send(backend, 0, 0 if muted else CENTER)
    if restore:
        assert_send(backend, 1, CENTER * 10 ** (-9 / 20))


def test_linked_mix_follows_leader_and_solo(mixer, backend):
    tree = mixer("apollo-x4", 4, 48000).state
    tree.set(f"{INPUTS}/1/Mute/value", True)
    tree.set(f"{INPUTS}/0/Stereo/value", True)
    for control, value, gain in [("0/Mute", True, 0), ("0/Mute", False, 1),
                                 ("2/Solo", True, 0), ("2/Solo", False, 1)]:
        backend.clear()
        assert tree.set(f"{INPUTS}/{control}/value", value)
        assert_send(backend, 0, gain, 0)
        assert_send(backend, 1, 0, gain)


@pytest.mark.parametrize("online", [True, False], ids=["attached", "late-attach"])
def test_availability_changes_keep_ordinary_mix(mixer, backend, online):
    daemon = mixer("apollo-x4", 4, 48000, online=online)
    if not online:
        backend.connected = True
        assert daemon._device_ready()
    tree = daemon.state
    tree.set(f"{INPUTS}/0/Mute/value", False)
    for live, rate, level in [(True, 48000, -3), (False, 48000, -6),
                              (True, 96000, -9), (True, 48000, -12)]:
        backend.input_strips_live = lambda count: live
        backend.system_info["sample_rate"] = rate
        daemon._poll_driver_rate(force=True)
        backend.clear()
        assert tree.set(f"{INPUTS}/0/FaderLevel/value", level)
        assert_send(backend, 0, CENTER * 10 ** (level / 20))


@pytest.mark.parametrize("event", ["resume", "replug"])
def test_ordinary_mix_after_reattach(mixer, backend, event):
    daemon = mixer("apollo-x4", 4, 48000)
    if event == "resume":
        daemon._on_device_paused()
        daemon._on_device_resumed()
    else:
        backend.connected = False
        daemon._device_lost(1.0)
        backend.connected = True
        assert daemon._device_ready()
    path = f"{INPUTS}/0/Mute/value"
    daemon.state.set(path, True)
    backend.clear()
    assert daemon.state.set(path, False)
    assert_send(backend, 0, CENTER)
