# SPDX-License-Identifier: GPL-2.0-only
"""Decode the driver records and bind one observer to one card."""
import time

import pytest

import panel_readback as panel
import ua_mixer_daemon as daemon
from panel_fixture import TEXT, source as source


def test_lifetime(source):
    assert source.poll() is None
    assert source.poll() is None
    source.last = time.monotonic() - 3
    source.path.write_text(TEXT.replace("41", "42"))
    rb, lanes = source.poll()
    assert rb["preamp_0_48v"] and rb["preamp_0_micline"]
    assert rb["direct_monitor"] == "off"
    assert lanes == (0x80004000, 0x04000200)
    source.last = time.monotonic() - 2
    with pytest.raises(ValueError, match="stalled"):
        source.poll()


def test_twin_monitor_minimum_and_mute_are_independent(source, tmp_path):
    # Twin MkII DUO cold probe. Preserve the reported flag independently
    # of the level. This does not establish analog mute behavior.
    first = """headphone_focus	unset
selected_input	0
altmon_select	0
low_noise	0
temperature_raw	0
analog_board_id	0
readback generation 37
monitor raw 0 mute 0 dim 0 mono 0
headphone raw 148 talk 0
meter words 00000000 00000000
switches 1 pad 0 lowcut 0 phase 0 link 0
input 1 line 1 phantom 0 gain 39 hiz1 0
switches 2 pad 0 lowcut 0 phase 0 link 0
input 2 line 1 phantom 0 gain 40 hiz1 0
"""
    source.path.write_text(first)
    observer = daemon.PanelObserver(source, 0, tmp_path)
    assert not observer.refresh_panel()
    monitor = f"/devices/0/outputs/{observer.topology.monitor_output_index()}"
    value = observer.state.get_value
    for generation, mute in [(57, False), (58, True), (59, False)]:
        row = first.replace("generation 37", f"generation {generation}")
        source.path.write_text(row.replace("mute 0", f"mute {int(mute)}"))
        assert observer.refresh_panel()
        assert value(monitor + "/CRMonitorLevel/value") == -96
        assert value(monitor + "/Mute/value") is mute
        assert value("/devices/0/DirectMonitor/value") == "unknown"
        for index in (0, 1):
            channel = f"/devices/0/inputs/{index}"
            assert value(channel + "/IOType/value") == "Line"
            assert value(channel + "/preamps/0/48V/value") is False
            assert value(channel + "/preamps/0/Gain/value") == 39 + index


def test_replacement(source):
    source.poll()
    source.path.rename(source.path.with_name("old"))
    source.path.write_text(TEXT)
    with pytest.raises(ValueError, match="replaced"):
        source.poll()


@pytest.mark.parametrize("bad", [TEXT + TEXT, TEXT.replace("hiz1 0", "hiz1 1", 1),
                                 TEXT.replace("gain 38", "gain 90"), TEXT.replace("raw 84", "raw 255")])
def test_bad_panel(bad):
    with pytest.raises(ValueError):
        panel.decode(bad)


@pytest.mark.parametrize("extra", [
    "input 1 line 1 phantom 0 gain 38 hiz1 ?",
    "switches 2 pad 0 lowcut 0 phase 0 link",
    "  monitor raw 61 mute 0 dim 0 mono 1",
    "headphone raw ?", "selected_input ?", "headphone_focus mic",
    "meter words bad", "altmon_select 4", "readback generation ?",
    "no mixer readback yet", "invalid mixer readback",
])
def test_corrupt_rows_cannot_hide_behind_valid_readback(extra):
    with pytest.raises(ValueError):
        panel.decode(TEXT + extra + "\n")


def test_ambiguous_optional_route_never_confirms_off():
    extra = "  direct monitor input1\n"
    assert panel.decode(TEXT + extra)[1]["direct_monitor"] == "unknown"


def test_changed_device(source):
    source.poll()
    panel.hardware.PANEL_BDF.write_text("0000:02:00.0")
    with pytest.raises(ValueError, match="device changed"):
        source.poll()


def test_restarted_generation(source):
    source.poll()
    source.path.write_text(TEXT.replace("41", "40"))
    with pytest.raises(ValueError, match="restarted"):
        source.poll()


def test_observer_preserves_disagreeing_link_bits_without_pair_writes(source, tmp_path, monkeypatch):
    monkeypatch.setattr(daemon.HardwareRouter, "link_readback", lambda *a: pytest.fail("link write"))
    observer = daemon.PanelObserver(source, 0, tmp_path)
    assert not observer.refresh_panel()
    for i, expected in enumerate(((True, False), (False, True))):
        text = TEXT.replace("41", str(i + 42))
        rows = [row.replace("link 0", "link 1") if row.startswith(f"switches {i+1} ") else row
                for row in text.splitlines()]
        source.path.write_text("\n".join(rows) + "\n")
        assert observer.refresh_panel()
        for n, linked in enumerate(expected):
            base = f"/devices/0/inputs/{n}"
            assert observer.state.get_value(base + "/Stereo/value") is linked
            assert observer.state.get_value(base + "/preamps/0/Gain/value") == 38 + n


def test_panel_selection(source, tmp_path):
    observer = daemon.PanelObserver(source, 0, tmp_path)
    assert not observer.refresh_panel()
    mon = observer.topology.monitor_output_index()
    cue = observer.topology.output_index("cue", 0)
    hp = observer.topology.output_index("hp", 0)
    paths = ["inputs/0", "inputs/1", f"outputs/{mon}", f"outputs/{cue}"]
    for i, (focus, selected) in enumerate((("unset", 0), ("unset", 1), ("monitor", 1), ("headphone", 1))):
        row = TEXT.replace("unset", focus).replace("selected_input 0", f"selected_input {selected}")
        route = ("off", "unknown", "unknown", "off")[i]
        row = row.replace("direct monitor off", "direct monitor " + route)
        source.path.write_text(row.replace("41", str(i+42)))
        assert observer.refresh_panel()
        assert observer.state.get_value("/devices/0/DirectMonitor/value") == route
        flags = [observer.state.get_value(f"/devices/0/{p}/SelectedOnFront/value") for p in paths]
        assert flags == [n == i for n in range(4)]
        assert observer.state.get_value(f"/devices/0/outputs/{hp}/SelectedOnFront/value") == (i == 3)
        assert observer.state.get_value("/devices/0/FrontPanelFocus/value") == (
            "input1", "input2", "monitor", "headphone")[i]
    with pytest.raises(ValueError):
        panel.decode(TEXT.replace("selected_input 0", "selected_input 7"))
