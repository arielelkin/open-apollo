"""The router follows the loaded device map, not the x4 layout.

Ground truth: apollo-linux docs/re-notes/parity/16-mixertypes-models.md F17,
F18, F19 (monitor/HP/cue outputs, preamp count, input bus table) and
devices/*.json mixer_inputs synch_in.  Tested on the captured x4 and x8p maps
and on the map generated for every model.
"""

import json
import struct

import pytest

import hardware
from conftest import ENGINE_DIR, FakeBackend
from hardware import (APOLLO_PREAMP_HW_IDS, MAX_PREAMP_CHANNELS,
                      MONITOR_CHANNEL_TYPE, MONITOR_PARAM,
                      PREAMP_CHANNEL_TYPE, HardwareRouter)
from model_info import ModelInfo
from state_tree import StateTree
from test_generated_device_maps import DEVICES, ROOT, load_generator

X4 = ENGINE_DIR / "device_maps" / "device_map_apollo_x4.json"
X8P = ENGINE_DIR / "device_maps" / "device_map_apollo_x8p.json"
IN = "/devices/0/inputs"
OUT = "/devices/0/outputs"


def router_for(path):
    tree = StateTree()
    tree.load_device_map(path)
    backend = FakeBackend()
    return HardwareRouter(backend, tree), backend


@pytest.fixture(scope="module")
def gen():
    return load_generator()


@pytest.fixture(scope="module")
def generated(gen, tmp_path_factory):
    """slug -> (router, backend, descriptor) on the model's generated map."""
    out = {}
    d = tmp_path_factory.mktemp("maps")
    for p in DEVICES:
        slug = p.stem
        mp = d / f"{slug}.json"
        mp.write_text(gen.dump(gen.generate_for(slug)))
        r, be = router_for(mp)
        out[slug] = (r, be, json.loads(p.read_text()))
    return out


# ── output roles ─────────────────────────────────────────────────────

def test_x4_roles():
    r, _ = router_for(X4)
    assert r.monitor_output_index() == 18
    assert [r.output_index("hp", n) for n in (0, 1, 2)] == [19, 20, None]
    assert [r.output_index("cue", n) for n in range(4)] == [14, 15, 16, 17]
    assert r._output_role(21) is None          # MONITOR R FOR SURROUND
    assert r._output_role(0) is None           # a line output


def test_x8p_roles():
    r, _ = router_for(X8P)
    assert r.monitor_output_index() == 22
    assert [r.output_index("hp", n) for n in (0, 1)] == [23, 24]
    assert [r.output_index("cue", n) for n in range(4)] == [18, 19, 20, 21]
    assert r._output_role(25) is None          # MONITOR R FOR SURROUND


def test_x8p_monitor_is_output_22_not_18():
    r, be = router_for(X8P)
    r.on_set(f"{OUT}/22/CRMonitorLevel/value", -20.0)
    assert be.mixer_params == [(MONITOR_CHANNEL_TYPE, 1,
                                MONITOR_PARAM["CRMonitorLevel"], 152)]
    be.clear()
    r.on_set(f"{OUT}/22/Mute/value", True)
    r.on_set(f"{OUT}/22/DimOn/value", True)
    assert (MONITOR_CHANNEL_TYPE, 0, MONITOR_PARAM["MonitorMute"], 2) \
        in be.mixer_params
    be.clear()
    # output 18 is CUE 1 on the x8p: the x4's monitor index must not fire
    r.on_set(f"{OUT}/18/CRMonitorLevel/value", -20.0)
    r.on_set(f"{OUT}/18/MixToMono/value", True)
    assert be.mixer_params == [(MONITOR_CHANNEL_TYPE, 0, 0x06, 1)]


def test_x8p_headphone_level_param():
    r, be = router_for(X8P)
    r.on_set(f"{OUT}/23/CRMonitorLevel/value", -10.0)
    r.on_set(f"{OUT}/24/CRMonitorLevel/value", -10.0)
    params = [p for _, _, p, _ in be.mixer_params]
    assert params == [MONITOR_PARAM["HP1Level"], MONITOR_PARAM["HP2Level"]]
    assert MONITOR_PARAM["CRMonitorLevel"] not in params


def test_roles_without_iotype_fall_back_to_names_and_the_level_carrier():
    tree = StateTree()
    for i, (name, level) in enumerate([("LINE 1", False), ("CUE 1", False),
                                       ("MAIN", True), ("HP 1", False)]):
        tree.add_runtime_property(f"{OUT}/{i}/Name", {
            "type": "string", "value": name})
        if level:
            tree.add_runtime_property(f"{OUT}/{i}/CRMonitorLevel", {
                "type": "float", "value": -20.0})
    r = HardwareRouter(FakeBackend(), tree)
    assert r._output_roles() == {1: ("cue", 0), 2: ("monitor", 0),
                                 3: ("hp", 0)}


def test_monitor_iotype_without_level_is_not_the_monitor():
    r, _ = router_for(X4)
    # the x4's "Monitor R for Surround" has no IOType "Monitor" and no level;
    # give a second Monitor-typed output without a level: it is ignored
    r.state_tree.add_runtime_property(f"{OUT}/22/Name", {
        "type": "string", "value": "EXTRA"})
    r.state_tree.add_runtime_property(f"{OUT}/22/IOType", {
        "type": "string", "value": "Monitor"})
    assert r.monitor_output_index() == 18
    assert r._output_role(22) is None


def test_router_without_a_tree_keeps_the_x4_layout():
    r = HardwareRouter(FakeBackend())
    assert r.monitor_output_index() == 18
    assert r.preamp_inputs() == frozenset(range(4))


# ── preamp count ─────────────────────────────────────────────────────

def test_x4_has_four_preamps():
    r, be = router_for(X4)
    assert r.preamp_inputs() == frozenset(range(4))
    r.on_set(f"{IN}/4/preamps/0/48V/value", True)     # ADAT 1: no preamp
    assert be.mixer_params == []


def test_x8p_has_eight_preamps():
    r, be = router_for(X8P)
    assert r.preamp_inputs() == frozenset(range(8))
    for ch in (4, 7):
        be.clear()
        r.on_set(f"{IN}/{ch}/preamps/0/Gain/value", 30)
        assert [(t, c, p) for t, c, p, _ in be.mixer_params] == [
            (PREAMP_CHANNEL_TYPE, ch, 0x0A), (PREAMP_CHANNEL_TYPE, ch, 0x09),
            (PREAMP_CHANNEL_TYPE, ch, 0x06)]
    be.clear()
    r.on_set(f"{IN}/7/preamps/0/48V/value", True)
    assert (PREAMP_CHANNEL_TYPE, 7, 0x03, 1) in be.mixer_params
    be.clear()
    r.on_set(f"{IN}/8/preamps/0/48V/value", True)    # ADAT 1
    assert be.mixer_params == []


def test_x8p_iotype_on_input_five():
    r, be = router_for(X8P)
    r.on_set(f"{IN}/5/IOType/value", "Line")
    assert be.mixer_params == [(PREAMP_CHANNEL_TYPE, 5, 0x00, 1)]


def test_hw_id_table_covers_eight_preamps():
    assert MAX_PREAMP_CHANNELS == 8
    assert APOLLO_PREAMP_HW_IDS[0] == 0 and APOLLO_PREAMP_HW_IDS[3] == 0x1800
    assert APOLLO_PREAMP_HW_IDS[7] == 0x3800


# ── generated maps, every model ──────────────────────────────────────

@pytest.mark.parametrize("path", DEVICES, ids=lambda p: p.stem)
def test_generated_map_roles_match_the_generators_plan(gen, generated, path):
    r, _, d = generated[path.stem]
    plan = gen.plan_outputs(d)
    want, counts = {}, {}
    for i, o in enumerate(plan):
        kind = {"cue": "cue", "hp": "hp", "monitor": "monitor"}.get(o["role"])
        if kind:
            want[i] = (kind, counts.get(kind, 0))
            counts[kind] = counts.get(kind, 0) + 1
    assert r._output_roles() == want
    mon = [i for i, o in enumerate(plan) if o["role"] == "monitor"]
    assert r.monitor_output_index() == (mon[0] if mon else None)
    # cue outputs: one per bus the model can have
    assert counts.get("cue", 0) == (d["cue_buses"]["max"] or 0)


@pytest.mark.parametrize("path", DEVICES, ids=lambda p: p.stem)
def test_generated_map_preamps(generated, path):
    r, be, d = generated[path.stem]
    want = min(d["preamps"], MAX_PREAMP_CHANNELS)
    assert r.preamp_inputs() == frozenset(range(want))
    # a write to every preamp reaches the backend, the next input's does not
    for ch in range(want):
        be.clear()
        r.on_set(f"{IN}/{ch}/preamps/0/Pad/value", True)
        assert be.mixer_params, f"input {ch}"
    be.clear()
    r.on_set(f"{IN}/{want}/preamps/0/Pad/value", True)
    assert be.mixer_params == []


@pytest.mark.parametrize("path", DEVICES, ids=lambda p: p.stem)
def test_generated_map_input_buses_equal_synch_in(generated, path):
    r, _, d = generated[path.stem]
    synch = {e["name"]: e["synch_in"] for e in d["mixer_inputs"]
             if e["name"] not in ("UNAVAILABLE", "TALKBACK")}
    table = r._input_buses()
    names = []
    i = 0
    while (n := r._tree_value(f"{IN}/{i}/Name/value")) is not None:
        names.append(n)
        i += 1
    assert len(names) == len(table)
    for name, bus in zip(names, table):
        if name in synch:
            assert bus == synch[name], name
        elif name == "TALKBACK":
            assert bus == 10          # the name rule's default
        else:
            assert bus is None, name  # "N/A 1" placeholder


def test_every_json_input_follows_the_name_rule():
    from hardware import bus_id_for_input_name
    for p in DEVICES:
        d = json.loads(p.read_text())
        for e in d["mixer_inputs"]:
            if e["name"] in ("UNAVAILABLE", "TALKBACK"):
                continue
            assert bus_id_for_input_name(e["name"]) == e["synch_in"], \
                (p.stem, e["name"])


def test_x8p_analog_buses_follow_synch_in():
    r, _ = router_for(X8P)
    assert [r._input_bus(i) for i in range(8)] == list(range(8))


def test_input_bus_override_wins():
    # Twin MkII: the talkback input is synch-in 2, not the x4's 10
    tree = StateTree()
    tree.load_device_map(X4)
    r = HardwareRouter(FakeBackend(), tree, input_buses={"TALKBACK": 2})
    assert r._input_bus(22) == 2
    assert r._input_bus(0) == 0
    assert HardwareRouter(FakeBackend(), tree)._input_bus(22) == 10


def test_twin_mkii_descriptor_gives_its_talkback_bus():
    import ua_mixer_daemon
    buses = ua_mixer_daemon.descriptor_input_buses("apollo-twin-mkii")
    assert buses["TALKBACK"] == 2 and buses["ANALOG 1"] == 0
    assert "UNAVAILABLE" not in buses
    assert ua_mixer_daemon.descriptor_input_buses("no-such-model") == {}


def test_input_count():
    assert router_for(X4)[0].input_count() == 24
    assert router_for(X8P)[0].input_count() == 28


def test_x8p_init_defaults_go_to_its_monitor_output_and_all_inputs():
    from ua_mixer_daemon import MixerDaemon
    r, be = router_for(X8P)
    be.readback = None
    MixerDaemon(r.state_tree, r)._push_defaults_to_hardware()
    # monitor level (param 0x01, ch_idx 1) was written from output 22's path
    assert (MONITOR_CHANNEL_TYPE, 1, MONITOR_PARAM["CRMonitorLevel"], 0) \
        in be.mixer_params
    # every one of the x8p's 28 inputs got its fader/mute pushed (talkback
    # at index 26 writes bus 0x0A, analog 8 writes bus 0x07)
    buses = {b for b, _, _ in be.bus_params}
    assert 0x07 in buses and 0x0A in buses


def _tree_set(r, path, value):
    """Put a value in the tree without routing it (as after an earlier SET)."""
    r.state_tree.set_value(path, value)


@pytest.mark.parametrize("path,mon", [(X4, 18), (X8P, 22)])
def test_monitor_mute_and_mono_go_together(path, mon):
    # Param 0x03 is bit 1 mute, bit 0 mono, and the driver writes both bits
    # every time: setting one switch must carry the other's state
    r, be = router_for(path)
    _tree_set(r, f"{OUT}/{mon}/MixToMono/value", True)
    r.on_set(f"{OUT}/{mon}/Mute/value", True)
    assert be.mixer_params == [(MONITOR_CHANNEL_TYPE, 0,
                                MONITOR_PARAM["MonitorMute"], 3)]
    be.clear()
    _tree_set(r, f"{OUT}/{mon}/Mute/value", True)
    r.on_set(f"{OUT}/{mon}/MixToMono/value", False)
    assert be.mixer_params == [(MONITOR_CHANNEL_TYPE, 0,
                                MONITOR_PARAM["MixToMono"], 2)]
    be.clear()
    _tree_set(r, f"{OUT}/{mon}/MixToMono/value", False)
    r.on_set(f"{OUT}/{mon}/Mute/value", False)
    assert be.mixer_params == [(MONITOR_CHANNEL_TYPE, 0,
                                MONITOR_PARAM["MonitorMute"], 0)]


def test_device_mode_word_carries_every_field():
    # CMxMixer::PushDeviceMode: one word (other param 0x21) for TOSLink out
    # (0x08), TOSLink in (0x10), ConverterMode (0x20/0x28/0x30) and the
    # multi-unit order [7:6]; setting one keeps the others
    r, be = router_for(X4)
    be.toslink_in_bit = True        # the driver's toslink_in_bit module param
    _tree_set(r, "/devices/0/TOSLink/value", "ADAT")
    r.on_set("/devices/0/TOSLinkOutput/value", "ADAT")
    assert be.mixer_params == [(MONITOR_CHANNEL_TYPE, 0,
                                MONITOR_PARAM["DigitalOutputMode"], 0x18)]
    be.clear()
    _tree_set(r, "/devices/0/TOSLinkOutput/value", "ADAT")
    r.on_set("/devices/0/TOSLink/value", "S/PDIF")
    assert be.mixer_params[-1][3] == 0x08
    be.clear()
    _tree_set(r, "/devices/0/TOSLink/value", "S/PDIF")
    r.on_set("/devices/0/MultiUnitOrder/value", 2)
    assert be.mixer_params[-1][3] == 0x08 | (2 << 6)
    assert r._device_mode_word(out_adat=False, in_adat=False,
                               converter=3, order=0) == 0x30


@pytest.mark.parametrize("path", [X4, X8P])
@pytest.mark.parametrize("param_on, want", [(False, 0x08), (True, 0x18)])
def test_toslink_in_bit_only_with_the_driver_parameter(path, param_on, want):
    # The driver passes bit 0x10 through unless its toslink_in_bit is on, so
    # the daemon sends it only then: by default a TOSLink-in = ADAT tree
    # (the x8p default) still writes what it did before 1047eab
    r, be = router_for(path)
    be.toslink_in_bit = param_on
    _tree_set(r, "/devices/0/TOSLink/value", "ADAT")
    r.on_set("/devices/0/TOSLinkOutput/value", "ADAT")
    assert be.mixer_params == [(MONITOR_CHANNEL_TYPE, 0,
                                MONITOR_PARAM["DigitalOutputMode"], want)]


def test_toslink_in_bit_parameter_read_from_sysfs(tmp_path, monkeypatch):
    import hardware
    b = hardware.HardwareBackend()
    for text, expect in (("Y\n", True), ("1\n", True), ("N\n", False),
                         ("junk", False)):
        f = tmp_path / "p"
        f.write_text(text)
        monkeypatch.setattr(hardware, "TOSLINK_IN_BIT_PARAM", str(f))
        b._toslink_in_bit = None
        assert b.toslink_in_bit_enabled() is expect
    monkeypatch.setattr(hardware, "TOSLINK_IN_BIT_PARAM",
                        str(tmp_path / "missing"))
    b._toslink_in_bit = None
    assert b.toslink_in_bit_enabled() is False
    b.close()                           # nothing open: cache untouched
    assert b._toslink_in_bit is False


def test_single_unit_defaults_keep_the_old_values():
    # A single x4 with S/PDIF in and out: 0, and 8 for ADAT out, as before
    r, be = router_for(X4)
    r.on_set("/devices/0/TOSLinkOutput/value", "S/PDIF")
    r.on_set("/devices/0/TOSLinkOutput/value", "ADAT")
    assert [p[3] for p in be.mixer_params] == [0, 8]


# Direct monitoring is a runtime gate on the analog sub-0 coefficients.
def monitor_router(tree, slug="apollo-x4", device=0x1F, public=0x1A, dsps=4):
    desc = json.loads((ROOT / "devices" / f"{slug}.json").read_text())
    be = FakeBackend()
    be.features = (hardware.UA_FEAT_BUS_PARAM_SIDE | hardware.UA_FEAT_SYSTEM_INFO |
                   hardware.UA_FEAT_PLUGIN_CAPS)
    be.system_info = dict(device_type=device, public_type=public, num_dsps=dsps,
                          sample_rate=48000, connected=1)
    be.input_strips_live = lambda count: count == dsps
    r = HardwareRouter(be, tree, model=ModelInfo.from_descriptor(slug, desc))
    r.set_model_data(desc)
    return r, be


@pytest.mark.parametrize("slug,device,public,dsps,count", [
    ("apollo-x4", 0x1F, 0x1A, 4, 4),
    ("apollo-twin-x-gen-2", 0x3B, 0x25, 2, 2),
    ("apollo-twin-mkii", 0x92, 0x12, 2, 0),
    ("apollo-x8p", 0x22, 0x16, 6, 0),
])
def test_direct_monitor_model_defaults(generated, slug, device, public, dsps, count):
    r, be = monitor_router(generated[slug][0].state_tree, slug, device, public, dsps)
    assert r.configure_direct_monitor() is bool(count)
    assert not r.direct_monitor_enabled
    assert be.bus_params == be.bus_params_r == [(i, 0, 0.0) for i in range(count)]
    assert not be.mixer_params and not be.driver_params
    if not count:
        assert not r.set_direct_monitor(True)
        assert not be.bus_params and not be.bus_params_r


@pytest.mark.parametrize("slug,device,public,dsps,count", [
    ("apollo-x4", 0x1F, 0x1A, 4, 4),
    ("apollo-twin-x-gen-2", 0x3B, 0x25, 2, 2),
])
def test_direct_monitor_restored_device_name(gen, tmp_path, slug, device, public, dsps, count):
    path = X4
    if slug != "apollo-x4":
        path = tmp_path / "map.json"
        path.write_text(gen.dump(gen.generate_for(slug)))
    tree = StateTree()
    tree.load_device_map(path)
    saved = tmp_path / "saved.json"
    saved.write_text(json.dumps({"/devices/0/DeviceName/value": "Studio"}))
    tree.enable_persistence(saved)
    assert tree.get_value("/devices/0/DeviceName/value") == "Studio"

    r, be = monitor_router(tree, slug, device, public, dsps)
    assert r.configure_direct_monitor()
    assert be.bus_params == be.bus_params_r == [(i, 0, 0.0) for i in range(count)]
    be.clear()
    r.on_set(f"{IN}/0/FaderLevel/value", 0.0)
    for writes in (be.bus_params, be.bus_params_r):
        assert [(bus, v) for bus, sub, v in writes if sub == 0] == [(0, 0.0)]


def test_direct_monitor_live_rename_preserves_sends(tree):
    r, be = monitor_router(tree)
    assert r.configure_direct_monitor() and r.set_direct_monitor(True, 0)
    be.clear()
    assert tree.set("/devices/0/DeviceName/value", "Studio")
    assert r.refresh_direct_monitor()
    assert r.direct_monitor_inputs == (True, False, False, False)
    assert not be.bus_params and not be.bus_params_r


def test_direct_monitor_renamed_wrong_map_is_not_admitted():
    tree = StateTree()
    tree.load_device_map(X8P)
    for prop in ("DeviceName", "DeviceTypeID"):
        assert tree.set(f"/devices/0/{prop}/value", "Apollo x4")
    r, be = monitor_router(tree)
    assert not r.configure_direct_monitor()
    assert not be.bus_params and not be.bus_params_r


def test_direct_monitor_missing_map_identity_keeps_legacy_mix(tmp_path):
    data = json.loads(X4.read_text())
    del data["device_name"]
    path = tmp_path / "unnamed.json"
    path.write_text(json.dumps(data))
    tree = StateTree()
    tree.load_device_map(path)
    assert tree.get_value("/devices/0/DeviceName/value") == "Apollo x4"
    r, be = monitor_router(tree)
    assert not r.configure_direct_monitor()
    assert not be.bus_params and not be.bus_params_r
    r.on_set(f"{IN}/0/FaderLevel/value", 0.0)
    assert be.bus_params[0][2] > 0


def test_direct_monitor_requires_positive_capability(tree):
    r, be = monitor_router(tree)
    for key, bad in (("public_type", 0), ("device_type", 0x36), ("connected", 0),
                     ("sample_rate", 96000), ("num_dsps", 2)):
        saved = be.system_info[key]
        be.system_info[key] = bad
        assert not r.configure_direct_monitor()
        be.system_info[key] = saved
    be.features ^= hardware.UA_FEAT_BUS_PARAM_SIDE
    assert not r.configure_direct_monitor()
    be.features |= hardware.UA_FEAT_BUS_PARAM_SIDE
    be.input_strips_live = lambda count: False
    assert not r.configure_direct_monitor()
    be.input_strips_live = lambda count: True
    for writes in (be.bus_params, be.bus_params_r):
        assert writes and all(sub == 0 and value == 0 for b, sub, value in writes)
    be.clear()
    tree.set(f"{IN}/1/Name/value", "VIRTUAL 1")
    assert not r.configure_direct_monitor()
    assert be.bus_params == be.bus_params_r == [(i, 0, 0.0) for i in range(4)]
    be.clear()
    r.on_set(f"{IN}/0/FaderLevel/value", 0.0)
    # This router already reserved the analog layout. Loss of eligibility
    # must not silently open the mix while the user is waiting for strips.
    for writes in (be.bus_params, be.bus_params_r):
        assert [v for b, s, v in writes if b == s == 0] == [0.0]
    ordinary, be = monitor_router(tree)
    ordinary.on_set(f"{IN}/0/FaderLevel/value", 0.0)
    assert be.bus_params[0][2] > 0


def test_direct_monitor_only_gates_analog_cr(tree):
    r, be = monitor_router(tree)
    tree.on_set = r.on_set
    assert r.configure_direct_monitor()
    be.features |= hardware.UA_FEAT_BUS_SOLO_FLAG
    tree.set(f"{IN}/1/Mute/value", True)
    tree.set(f"{IN}/0/Stereo/value", True)
    tree.set(f"{IN}/0/sends/0/Gain/value", 0.0)
    tree.set(f"{IN}/0/FaderLevel/value", -6.0)
    tree.set(f"{IN}/0/Pan/value", -0.5)
    tree.set(f"{IN}/0/Pan2/value", 0.75)
    tree.set(f"{IN}/2/Solo/value", True)
    tree.set(f"{IN}/2/Solo/value", False)
    tree.set(f"{IN}/3/Mute/value", True)
    tree.set(f"{IN}/14/FaderLevel/value", -3.0)
    for writes in (be.bus_params, be.bus_params_r):
        assert all(v == 0 for b, s, v in writes if b < 4 and s == 0)
    assert not any(flag for b, s, _, flag in be.bus_flags if b < 4 and s == 0)
    assert (0, 3, pytest.approx(hardware.encode_input_fader(-6))) in be.bus_params
    assert any(v > 0 for b, s, v in be.bus_params if b == 24 and s == 0)
    be.clear()
    assert r.set_direct_monitor(True) and r.direct_monitor_enabled
    for writes, coeff in ((be.bus_params, hardware.encode_mix_coeff),
                          (be.bus_params_r, hardware.encode_mix_coeff_r)):
        assert writes == [(0, 0, pytest.approx(coeff(-6, -0.5))),
                          (1, 0, pytest.approx(coeff(-6, 0.75))),
                          (2, 0, pytest.approx(coeff(0, 0))), (3, 0, 0)]
    assert not be.mixer_params and not be.driver_params
    be.clear()
    assert r.refresh_direct_monitor() and r.direct_monitor_enabled
    assert not be.bus_params
    assert r.set_direct_monitor(False)
    assert be.bus_params == be.bus_params_r == [(i, 0, 0.0) for i in range(4)]
    assert tree.get_value(f"{IN}/0/FaderLevel/value") == -6.0
    assert tree.get_value(f"{IN}/1/Mute/value") is True


@pytest.mark.parametrize("linked", [False, True])
def test_input_monitor_changes_only_the_requested_send(tree, linked):
    r, be = monitor_router(tree)
    tree.on_set = r.on_set
    assert r.configure_direct_monitor()
    tree.set(f"{IN}/0/Stereo/value", linked)
    be.clear()
    for invalid in (-1, 4, True, "2"):
        assert not r.set_direct_monitor(True, invalid)
    assert not be.bus_params
    expected = [False] * 4
    for channel, enabled in ((1, True), (0, True), (1, False), (0, False)):
        be.clear()
        assert r.set_direct_monitor(enabled, channel)
        affected = (0, 1) if linked else (channel,)
        for i in affected:
            expected[i] = enabled
        assert r.direct_monitor_inputs == tuple(expected)
        assert not be.mixer_params and not be.driver_params
        for writes in (be.bus_params, be.bus_params_r):
            assert [(b, sub) for b, sub, gain in writes] == [(i, 0) for i in affected]
            if not enabled:
                assert all(gain == 0 for b, sub, gain in writes)
        be.clear()
        r._handle_solo_recalc()
        for writes in (be.bus_params, be.bus_params_r):
            assert all(not gain for b, sub, gain in writes if b < 4 and not expected[b] and not sub)


def test_direct_monitor_solo_and_device_session(tree):
    r, be = monitor_router(tree)
    tree.set(f"{IN}/1/Solo/value", True)
    assert r.configure_direct_monitor()
    be.clear()
    assert r.set_direct_monitor(True)
    assert [v > 0 for _, _, v in be.bus_params] == [False, True, False, False]
    be.clear()
    be.system_info["connected"] = 0
    assert not r.refresh_direct_monitor() and not r.direct_monitor_enabled
    assert not r.set_direct_monitor(True)
    assert be.bus_params == be.bus_params_r == [(i, 0, 0.0) for i in range(4)]
    be.clear()
    be.system_info["connected"] = 1
    assert r.refresh_direct_monitor() and not r.direct_monitor_enabled
    assert be.bus_params == be.bus_params_r == [(i, 0, 0.0) for i in range(4)]


@pytest.mark.parametrize("early", ("strips", "disconnected", "no-info"))
def test_direct_monitor_late_strips_and_rate_change(tree, early):
    r, be = monitor_router(tree)
    info = be.system_info.copy()
    if early == "strips":
        be.input_strips_live = lambda count: False
    elif early == "disconnected":
        be.system_info["connected"] = 0
    else:
        be.system_info = None
    assert not r.configure_direct_monitor()
    r._handle_solo_recalc()
    assert not r.set_direct_monitor(True) and not r.set_direct_monitor(False)
    for writes in (be.bus_params, be.bus_params_r):
        guarded = [(b, v) for b, s, v in writes if b < 4 and s == 0]
        if early == "strips":
            # First identification, mix replay and explicit OFF.
            assert guarded == [(i, 0.0) for i in range(4)] * 3
        else:
            assert not guarded
    be.input_strips_live = lambda count: True
    be.system_info = info
    assert r.refresh_direct_monitor() and r.set_direct_monitor(True)
    be.clear()
    be.system_info["sample_rate"] = 96000
    assert not r.refresh_direct_monitor() and not r.set_direct_monitor(True)
    assert be.bus_params == be.bus_params_r == [(i, 0, 0.0) for i in range(4)]
    be.clear()
    assert not r.set_direct_monitor(False)  # best effort, no claim of success
    assert be.bus_params == be.bus_params_r == [(i, 0, 0.0) for i in range(4)]
    be.system_info["sample_rate"] = 48000
    assert r.refresh_direct_monitor() and not r.direct_monitor_enabled
    be.connected = False
    be.clear()
    assert not r.set_direct_monitor(False) and not be.bus_params


def test_direct_monitor_failed_silence_on_strip_loss(tree):
    r, be = monitor_router(tree)
    assert r.configure_direct_monitor() and r.set_direct_monitor(True)
    write = be.set_mixer_bus_param
    be.set_mixer_bus_param = lambda *a, **k: False
    be.system_info["sample_rate"] = 96000
    assert not r.refresh_direct_monitor()
    assert not r.direct_monitor_enabled and r.direct_monitor_needs_mute
    be.set_mixer_bus_param = write
    be.clear()
    assert not r.refresh_direct_monitor()
    assert be.bus_params == be.bus_params_r == [(i, 0, 0.0) for i in range(4)]
    be.clear()
    assert not r.refresh_direct_monitor()
    assert not be.bus_params and not be.bus_params_r


def test_direct_monitor_partial_write_refused(tree):
    r, be = monitor_router(tree)
    assert r.configure_direct_monitor()
    write = be.set_mixer_bus_param

    def reject_right(bus, sub, value, side=0):
        write(bus, sub, value, side)
        return not (bus == 1 and side == 1)

    be.set_mixer_bus_param = reject_right
    assert not r.set_direct_monitor(True)
    assert not r.direct_monitor_enabled and not r.direct_monitor_supported
    assert be.bus_params[-4:] == be.bus_params_r[-4:] == [
        (i, 0, 0.0) for i in range(4)]


@pytest.mark.parametrize("pan", [float("nan"), "invalid"])
def test_direct_monitor_invalid_mix_rolls_back(tree, pan):
    r, be = monitor_router(tree)
    assert r.configure_direct_monitor()
    tree.set(f"{IN}/1/Pan/value", pan)
    be.clear()
    assert not r.set_direct_monitor(True)
    assert not r.direct_monitor_enabled
    assert be.bus_params[-4:] == be.bus_params_r[-4:] == [
        (i, 0, 0.0) for i in range(4)]


def test_direct_monitor_driver_caps(monkeypatch):
    be = hardware.HardwareBackend()
    be.fd = 3
    be._features = hardware.UA_FEAT_PLUGIN_CAPS

    def caps(fd, request, buf):
        assert request == hardware.UA_IOCTL_GET_PLUGIN_CAPS and len(buf) == 64
        return struct.pack("<IIQ6I24x", 64, state, 0, 4, rings, 0, 3, quarantine, 0)

    monkeypatch.setattr(hardware.fcntl, "ioctl", caps)
    for state, rings, quarantine, live in (
            (0x2a, 3, 0, True), (0x0a, 3, 0, False),
            (0x2a, 1, 0, False), (0x2a, 3, 2, False)):
        assert be.input_strips_live(4) is live
