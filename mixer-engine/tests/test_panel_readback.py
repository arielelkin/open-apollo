# SPDX-License-Identifier: GPL-2.0-only
"""Cold DUO panel fixtures. All device paths point inside tmp_path."""
from pathlib import Path
from types import SimpleNamespace

import pytest

import panel_readback as panel
from hardware import HardwareRouter
from model_features import load_descriptor
from state_tree import StateTree
from ua_mixer_daemon import descriptor_model, generate_device_map


# Shared observer fixtures replace "41" to advance both generation and
# the previous readback request in this simulated 100 ms sequence.
TEXT = """headphone_focus\tunset
selected_input\t1
altmon_select\t0
low_noise\t0
temperature_raw\t0
analog_board_id\t0
readback generation 41
panel sample_ns 4100000000
direct monitor off
monitor raw 0 mute 0 dim 0 mono 1
headphone raw 44 talk 0
meter words 80004000 04000200
switches 1 pad 1 lowcut 0 phase 0 link 1
input 1 line 0 phantom 1 gain 38 hiz1 0
switches 2 pad 0 lowcut 1 phase 1 link 0
input 2 line 1 phantom 0 gain 39 hiz1 0
"""


@pytest.fixture
def source(tmp_path, monkeypatch):
    clock = SimpleNamespace(CLOCK_BOOTTIME=panel.time.CLOCK_BOOTTIME, now=4_500_000_000)

    def clock_gettime_ns(clock_id):
        assert clock_id == clock.CLOCK_BOOTTIME
        return clock.now

    clock.clock_gettime_ns = clock_gettime_ns
    monkeypatch.setattr(panel, "time", clock)
    address = "0000:01:00.0"
    device = tmp_path / address
    device.mkdir()
    for name, value in (("vendor", "0x1a00"), ("device", "0x0002"),
                        ("subsystem_vendor", "0x1a00"), ("subsystem_device", "0x000d")):
        (device / name).write_text(value + "\n")
    driver = tmp_path / "ua_apollo"
    driver.mkdir()
    (device / "driver").symlink_to(driver)
    card = tmp_path / "card4"
    card.mkdir()
    (card / "device").symlink_to(device)
    bdf = tmp_path / "mkii_duplex_bdf"
    bdf.write_text(address + "\n")
    monkeypatch.setattr(panel, "PARAMETER", bdf)
    monkeypatch.setattr(panel, "ASOUND", tmp_path)
    monkeypatch.setattr(panel, "SOUND", tmp_path)
    (card / "mixer_state").write_text(TEXT)
    return panel.Panel(4)


def test_progress(source):
    source.path.write_text("no mixer readback yet\n")
    assert source.poll() is None
    source.path.write_text(TEXT)
    assert source.poll() is None
    assert source.poll() is None and source.sample_ns == 4_100_000_000
    source.path.write_text(TEXT.replace("41", "43"))
    values, lanes = source.poll()
    assert values["direct_monitor"] == "off"
    assert lanes == (0x80004000, 0x04000200)
    source.path.write_text(TEXT)
    with pytest.raises(ValueError, match="restarted"):
        source.poll()


def test_busy_observer_accepts_fresh_progress(source):
    assert source.poll() is None
    panel.time.now += 2_000_000_000
    source.path.write_text(TEXT.replace("41", "64"))
    assert source.poll() == panel.decode(TEXT)[1:]


@pytest.mark.parametrize("generation", ["41", "42"])
def test_old_previous_request_expires_even_after_a_new_drain(source, generation):
    assert source.poll() is None
    source.path.write_text(TEXT.replace("41", generation))
    panel.time.now = int(generation) * 100_000_000 + 1_000_000_000
    with pytest.raises(ValueError, match="stale"):
        source.poll()


def test_subsecond_delay(source):
    assert source.poll() is None
    source.path.write_text(TEXT.replace("41", "42"))
    panel.time.now = 5_199_999_999
    assert source.poll() is not None


@pytest.mark.parametrize("stamp", [
    "0", "04000000000", "4000000000", "4100000000", "4500000001", "18446744073709551616",
    "4200000000\npanel sample_ns 4300000000",
])
def test_invalid_or_nonadvancing_request(source, stamp):
    assert source.poll() is None
    source.path.write_text(TEXT.replace("generation 41", "generation 42").replace("4100000000", stamp))
    with pytest.raises(ValueError):
        source.poll()


def test_timestamp_alone_cannot_refresh_generation(source):
    assert source.poll() is None
    source.path.write_text(TEXT.replace("4100000000", "4200000000"))
    with pytest.raises(ValueError, match="without a new generation"):
        source.poll()


def test_legacy_replay_has_no_live_timestamp(source):
    old = TEXT.replace("panel sample_ns 4100000000\n", "")
    assert panel.decode(old) == panel.decode(TEXT)
    source.path.write_text(old)
    with pytest.raises(ValueError, match="sample_ns missing"):
        source.poll()


UNTIMED = TEXT.replace("generation 41", "generation 1").replace("4100000000", "0")


@pytest.mark.parametrize("pending", ["no mixer readback yet\n", UNTIMED])
def test_startup_wait_is_bounded(source, pending):
    source.path.write_text(pending)
    assert source.poll() is None
    panel.time.now += 1_000_000_000
    with pytest.raises(ValueError, match="stalled"):
        source.poll()


def test_first_generation_can_be_untimed(source):
    source.path.write_text(UNTIMED)
    assert source.poll() is None
    source.path.write_text(TEXT.replace("generation 41", "generation 2"))
    assert source.poll() is not None


@pytest.mark.parametrize("field,bad", [
    ("vendor", "0xffff"), ("device", "0x0001"),
    ("subsystem_vendor", "0x0000"), ("subsystem_device", "0x000e"),
])
def test_wrong_card(source, field, bad):
    (source.device / field).write_text(bad)
    with pytest.raises(ValueError, match="PCI identity"):
        panel.Panel(4)


def test_replacement_during_read(source, monkeypatch):
    assert source.poll() is None
    original = Path.read_text

    def replace(path, *args, **kwargs):
        result = original(path, *args, **kwargs)
        if path == source.path:
            path.rename(path.with_name("old"))
            path.write_text(TEXT)
        return result

    source.path.write_text(TEXT.replace("41", "42"))
    monkeypatch.setattr(Path, "read_text", replace)
    with pytest.raises(ValueError, match="replaced"):
        source.poll()


def test_binding(source):
    panel.PARAMETER.write_text("0000:01:00.1")
    with pytest.raises(ValueError, match="changed"):
        source.poll()
    panel.PARAMETER.write_text(source.bdf)
    (source.device / "driver").unlink()
    (source.device / "driver").symlink_to(source.path.parent)
    with pytest.raises(ValueError, match="changed"):
        source.poll()


@pytest.mark.parametrize("before,after", [
    ("41", "0"), ("41", "18446744073709551616"),
    ("41", "41\nreadback generation bad"), ("link 1", "link 1\n switches 1 invalid"),
    ("direct monitor off", "direct monitor on"), ("mute 0", "mute 2"),
    ("selected_input\t1", "selected_input\t2"), ("gain 38", "gain 9"),
    ("gain 39 hiz1 0", "gain 39 hiz1 1"), ("raw 44", "raw 193"),
    ("80004000", "8000400"), ("input 2", "input 3"),
    ("41", "41\ninvalid mixer readback"),
])
def test_invalid_snapshot(before, after):
    with pytest.raises(ValueError):
        panel.decode(TEXT.replace(before, after))


def test_physical_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    slug = panel.Panel.model
    desc = load_descriptor(slug)
    state = StateTree()
    state.load_device_map(generate_device_map(slug))
    topology = HardwareRouter(SimpleNamespace(connected=False), state, model=descriptor_model(slug))
    profile = panel.PROFILES[slug](topology, state, desc)
    _, sample, packed = panel.decode(TEXT.replace("monitor off", "monitor unknown"))
    readings = profile.readbacks(sample)
    assert all(state.get_prop_dict(path) is not None for path in readings)
    left, right = profile.inputs
    assert readings[left + "/Stereo"] is True and readings[right + "/Stereo"] is False
    assert readings[left + "/preamps/0/48V"] is True
    assert readings[left + "/preamps/0/HiZ"] is False
    assert right + "/preamps/0/HiZ" not in readings
    assert readings[left + "/IOType"] == "Mic" and readings[right + "/IOType"] == "Line"
    assert readings[right + "/SelectedOnFront"] is True
    assert readings[right + "/DirectMonitor"] == "unknown"
    assert readings[profile.mon + "/CRMonitorLevel"] == -96.0
    assert readings[profile.mon + "/Mute"] is False
    assert readings[profile.hp + "/CRMonitorLevel"] == -74.0
    assert profile.meter_frame((0xffffffff, 0xf0000000))[1] == {8, 18}
    assert profile.meter_frame(packed)[1] == set()
    assert list(profile.meters) == [left + "/meters/0", right + "/meters/0",
                                    profile.mon + "/meters/0", profile.mon + "/meters/1"]


@pytest.mark.parametrize("row", [
    "outputs since 41", "outputs since 42 manual 41", "outputs since 41 manual 0",
    "outputs since 40 manual 41", "outputs since 0 manual 42", "outputs since 01 manual 1",
    "outputs since 41 manual 1\nmute since 0",
])
def test_invalid_output_evidence(row):
    with pytest.raises(ValueError):
        panel.decode(TEXT + row + "\n")


def test_output_evidence_bound_to_generation(source):
    source.path.write_text(TEXT + "outputs since 41 manual 40\n")
    assert source.poll() is None
    assert (source.outputs_since, source.manual_generation, source.mute_since) == (41, 40, 0)
    source.path.write_text(TEXT + "outputs since 0 manual 40\n")
    assert source.poll() is None and not source.outputs_since
    source.path.write_text(TEXT + "outputs since 41 manual 40\n")
    assert source.poll() is None and not source.outputs_since
    source.path.write_text(TEXT.replace("41", "42"))
    assert source.poll() is not None and not source.outputs_since
    source.path.write_text(TEXT.replace("41", "43") + "outputs since 43 manual 39\n")
    with pytest.raises(ValueError, match="manual change"):
        source.poll()


OUTPUT_ROW = "outputs since 41 manual 40\n"
GAIN_ROW = "gains mask 3 raw 29 30\n"
PARKED = (TEXT.replace("phantom 1", "phantom 0").replace("link 1", "link 0")
          .replace("mute 0", "mute 1").replace("mono 1", "mono 0") + GAIN_ROW)
RELAY_ROW = "relays mask 7\n"
LINK_ROW = "link eligible 1\n"
MATCHED = (PARKED.replace("line 0", "line 1").replace("gain 39", "gain 38")
           .replace("29 30", "29 29").replace("pad 1 lowcut 0 phase 0", "pad 0 lowcut 1 phase 1")
           + "relays mask 3\n" + LINK_ROW)
LINKED = MATCHED.replace("link 0", "link 1").replace("mask 3", "mask 0")


def sends(revision=1, route="off", eligible=1):
    rows = (PARKED.replace("gains mask 3", "gains mask 0").replace("direct monitor off", f"direct monitor {route}")
            + "outputs since 0 manual 40\nrelays mask 0\nlink eligible 0\n")
    return rows + f"sends revision {revision} eligible {eligible}\n"


@pytest.mark.parametrize("old,new", [
    ("revision 1", "revision 0"), ("revision 1", "revision 18446744073709551616"),
    ("revision 1", "revision 01"), ("eligible 1", "eligible 2"),
    ("monitor off", "monitor unknown"), ("monitor off", "monitor input3"),
    ("link eligible 0\n", ""), ("relays mask 0\n", ""), ("phantom 0", "phantom 1"),
    ("sends revision 1 eligible 1", "sends revision 2 eligible 1\nsends revision 1 eligible 1"),
])
def test_invalid_send_status(old, new):
    with pytest.raises(ValueError):
        panel.decode(sends().replace(old, new))


def test_route_revision_does_not_refresh_the_hardware_sample(source):
    source.path.write_text(sends())
    assert source.poll() is None
    source.path.write_text(sends(2, "input1"))
    changed, lanes = source.poll()
    assert lanes is None and changed["direct_monitor"] == "input1"
    assert source.sample_ns == 4_100_000_000 and source.generation == 41
    assert not source.send_eligible and source.send_revision == 2
    assert source.poll() is None and not source.send_eligible
    source.path.write_text(sends(2, "input1").replace("41", "42"))
    _, lanes = source.poll()
    assert source.send_eligible and lanes == (0x80004000, 0x04000200)
    source.path.write_text(sends(2, "input1", 0).replace("41", "42"))
    assert source.poll() is None and not source.send_eligible
    source.path.write_text(sends(2, "input1").replace("41", "42"))
    assert source.poll() is None and not source.send_eligible


@pytest.mark.parametrize("bad", [
    sends(2, "input2"), sends(1, "input1"), sends(3).replace("mute 1", "mute 0"),
    sends(2).replace("41", "42"),
    PARKED + OUTPUT_ROW,
])
def test_send_status_is_bound_to_physical_page_and_revision(source, bad):
    source.path.write_text(sends(2, "input1"))
    assert source.poll() is None
    source.path.write_text(bad)
    with pytest.raises(ValueError):
        source.poll()


def test_send_uncertainty_removes_grants_immediately_and_does_not_prove_silence(source):
    source.path.write_text(sends(2, "input1", 0))
    assert source.poll() is None
    source.path.write_text(sends(2, "unknown", 0))
    values, lanes = source.poll()
    assert lanes is None and values["direct_monitor"] == "unknown"
    assert not source.send_eligible and not source.outputs_since
    source.path.write_text(sends(2))
    with pytest.raises(ValueError):
        source.poll()
    source.path.write_text(sends(3).replace("41", "42"))
    assert source.poll()[0]["direct_monitor"] == "off"


def test_idle_send_binding_can_appear_without_a_command(source):
    source.path.write_text(sends(1, "unknown", 0))
    assert source.poll() is None
    source.path.write_text(sends(1))
    assert source.poll()[0]["direct_monitor"] == "off" and not source.send_eligible
    with pytest.raises(ValueError):
        panel.decode(sends(1, "unknown", 0).replace("outputs since 0", "outputs since 41"))


@pytest.mark.parametrize("old,new", [
    (LINK_ROW, LINK_ROW * 2), ("eligible 1", "eligible 01"),
    ("input 2 line 1", "input 2 line 0"), ("pad 0", "pad 1"),
    ("phase 1", "phase 0"), ("lowcut 1", "lowcut 0"), ("link 0", "link 1"),
    ("gains mask 3", "gains mask 0"), ("hiz1 0", "hiz1 1"), ("phantom 0", "phantom 1"),
])
def test_invalid_link_evidence(old, new):
    with pytest.raises(ValueError):
        panel.decode((MATCHED + OUTPUT_ROW).replace(old, new, 1))


def test_link_needs_both_valid_raw_gains_without_relay_limits():
    page = LINKED.replace("mute 1", "mute 0") + OUTPUT_ROW
    for raw, db in [(0, 0), (1, 10), (56, 65), (57, 65)]:
        sample = page.replace("gain 38", f"gain {db}").replace("29 29", f"{raw} {raw}")
        if 1 <= raw <= 56:
            _, values, _ = panel.decode(sample)
            assert not panel.TwinMkII.can_mute(values) and not panel.TwinMkII.possible_relays(values)
        else:
            with pytest.raises(ValueError, match="link eligibility"):
                panel.decode(sample)
    with pytest.raises(ValueError, match="link eligibility"):
        panel.decode(page.replace("gain 38", "gain 39", 1).replace("29 29", "30 29"))
    with pytest.raises(ValueError, match="link eligibility"):
        panel.decode(page.replace("gains mask 0", "gains mask 3"))


@pytest.mark.parametrize("old,new", [
    ("mask 7", "mask 07"), ("mask 7", "mask 16"), ("mask 7", "mask -1"),
    ("mask 7", "mask 7 0"), (RELAY_ROW, RELAY_ROW * 2), (GAIN_ROW, ""),
    ("mask 3", "mask 2"), ("mask 7", "mask 15"),  # PAD 2 on LINE
    ("monitor off", "monitor unknown"), ("mute 1", "mute 0"), ("mono 0", "mono 1"),
    ("dim 0", "dim 1"), ("monitor raw 0", "monitor raw 1"), ("talk 0", "talk 1"),
    ("altmon_select\t0", "altmon_select\t1"), ("link 0", "link 1"),
    ("phantom 0", "phantom 1"), ("hiz1 0", "hiz1 1"),
])
def test_invalid_relay_evidence(old, new):
    with pytest.raises(ValueError):
        panel.decode((PARKED + OUTPUT_ROW + RELAY_ROW).replace(old, new))


@pytest.mark.parametrize("raw,db", [(0, 0), (1, 10), (38, 47), (39, 48)])
def test_relay_limits_include_peer_gain(raw, db):
    page = PARKED.replace("gain 39", f"gain {db}").replace("29 30", f"29 {raw}") + OUTPUT_ROW
    if 1 <= raw <= 38:
        assert panel.decode(page + RELAY_ROW) == panel.decode(page)
    else:
        with pytest.raises(ValueError, match="relay eligibility"):
            panel.decode(page + RELAY_ROW)


def test_relay_evidence_is_neither_cached_nor_reactivated_on_same_page(source):
    page = PARKED + OUTPUT_ROW
    source.path.write_text(page + RELAY_ROW)
    assert source.poll() is None and source.relay_mask == 7
    for row in ("", RELAY_ROW):
        source.path.write_text(page + row)
        assert source.poll() is None and not source.relay_mask and not source.outputs_since
    source.path.write_text(page.replace("41", "42") + RELAY_ROW)
    assert source.poll() is not None and source.relay_mask == 7
    source.path.write_text(page.replace("41", "43"))
    assert source.poll() is not None and source.gain_mask == 3 and not source.relay_mask


def test_all_gain_codes_and_source_eligibility():
    base = TEXT.replace("phantom 1", "phantom 0").replace("link 1", "link 0")
    for code in range(64):
        db = (0, *range(10, 66), *([65] * 7))[code]
        sample = base.replace("gain 38", f"gain {db}").replace("gain 39", f"gain {db}")
        sample += OUTPUT_ROW
        for mask in range(4):
            text = sample + f"gains mask {mask} raw {code} {code}\n"
            if (mask and code > 56) or (mask & 1 and not code):
                with pytest.raises(ValueError, match="eligibility"):
                    panel.decode(text)
            else:
                _, values, _ = panel.decode(text)
                assert [values[f"preamp_{i}_gain_raw"] for i in range(2)] == [code, code]


@pytest.mark.parametrize("rows", [
    GAIN_ROW, "mute since 41\n" + GAIN_ROW, "outputs since 0 manual 40\n" + GAIN_ROW,
    OUTPUT_ROW + GAIN_ROW * 2, OUTPUT_ROW + "gains mask 4 raw 29 30",
    OUTPUT_ROW + "gains mask 0 raw 29 31", OUTPUT_ROW + "gains mask 1 raw 029 30",
    OUTPUT_ROW + "gains mask 3 raw -1 30", OUTPUT_ROW + "gains mask 2 raw 64 30",
    OUTPUT_ROW + "gains mask 3 raw 29", OUTPUT_ROW + "gains mask 3 raw 29 30 31",
])
def test_invalid_gain_evidence(rows):
    with pytest.raises(ValueError):
        panel.decode(TEXT + rows)


def test_gain_page_conflicts_and_same_generation_withdrawal(source):
    text = TEXT.replace("gain 39", "gain 65")
    source.path.write_text(text + OUTPUT_ROW + "gains mask 0 raw 29 57\n")
    assert source.poll() is None
    source.path.write_text(text + OUTPUT_ROW + "gains mask 0 raw 29 63\n")
    with pytest.raises(ValueError, match="without a new generation"):
        source.poll()
    source.path.write_text(text + "outputs since 0 manual 40\ngains mask 0 raw 29 57\n")
    assert source.poll() is None and not source.outputs_since
    source.path.write_text(text + OUTPUT_ROW + "gains mask 1 raw 29 57\n")
    assert source.poll() is None and not source.outputs_since and not source.gain_mask


def test_busy_gain_write_can_retire_a_peer_without_a_new_sample(source):
    busy = "outputs since 0 manual 40\ngains mask 0 raw 29 30\n"
    source.path.write_text(TEXT + busy)
    assert source.poll() is None and source.manual_generation == 40
    # A wake after publication sees that the peer lost ownership. It marks
    # this page interrupted. It cannot grant an edit or create a new sample.
    source.path.write_text(TEXT + busy.replace("manual 40", "manual 41"))
    assert source.poll() is None and source.manual_generation == 41
    assert not source.gain_mask and not source.outputs_since
    source.path.write_text(TEXT + busy)
    with pytest.raises(ValueError, match="manual change"):
        source.poll()


@pytest.mark.parametrize("initial, later", [
    ("outputs since 0 manual 40\n", "outputs since 0 manual 41\n"),
    (OUTPUT_ROW + GAIN_ROW, OUTPUT_ROW.replace("manual 40", "manual 41") + GAIN_ROW),
    ("outputs since 0 manual 38\n" + GAIN_ROW.replace("mask 3", "mask 0"),
     "outputs since 0 manual 40\n" + GAIN_ROW.replace("mask 3", "mask 0")),
])
def test_manual_change_with_same_sample_requires_busy_gain_fence(source, initial, later):
    source.path.write_text(TEXT + initial)
    assert source.poll() is None
    source.path.write_text(TEXT + later)
    with pytest.raises(ValueError, match="manual change"):
        source.poll()
