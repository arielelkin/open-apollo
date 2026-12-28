# SPDX-License-Identifier: GPL-2.0-only
"""Loopback tests of the existing Console protocol. No real device paths."""
import asyncio
import json
import subprocess
import sys

import pytest

import panel_readback as panel
import ua_mixer_daemon as daemon
from conftest import ENGINE_DIR
from panel_fixture import TEXT, source as source

CLI = ENGINE_DIR.parent / "tools/oa-daemon-client.py"


def test_panel_console_and_cli(source, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(daemon, "HardwareBackend", lambda *a: pytest.fail("opened a device"))
    monkeypatch.setattr(daemon.HardwareRouter, "link_readback", lambda *a: pytest.fail("link write"))
    observer = daemon.PanelObserver(source, 0, tmp_path)
    assert observer.hw_router is None
    from unittest.mock import Mock
    client = Mock(sleep=False)
    observer._dispatch_cmd(client, daemon.Command("set", "/Sleep", True))
    assert client.sleep is False
    client.send.assert_not_called()
    for path in ("/Sleep/value", "/devices/0/Sleep", "/devices/0/outputs/4/Mute"):
        assert not observer._panel_sleep_hint(daemon.Command("set", path, True))
    assert not observer._panel_sleep_hint(daemon.Command("set", "/Sleep", 1))
    assert not observer._panel_sleep_hint(daemon.Command("post", "/Sleep", False))
    assert not observer.refresh_panel()
    source.path.write_text(TEXT.replace("41", "42").replace("link 0", "link 1"))
    assert observer.refresh_panel()
    pulse = observer.state.get_value("/MeterPulse/value")
    assert not observer.refresh_panel()
    assert observer.state.get_value("/MeterPulse/value") == pulse
    assert observer.topology.preamp_inputs() == {0, 1}
    mon = observer.topology.monitor_output_index()
    base = "/devices/0"
    analog = base + "/inputs/0"
    gain = analog + "/preamps/0/Gain/value"
    mute = f"{base}/outputs/{mon}/Mute/value"
    state = observer.state
    assert state.get_value(analog + "/IOType/value") == "Line"
    assert state.get_value(analog + "/SelectedOnFront/value") is True
    assert state.get_value(base + "/FrontPanelFocus/value") == "input1"
    assert state.is_readonly(gain.removesuffix("/value"))
    assert state.get_value(base + "/inputs/1/Stereo/value") is True
    assert state.get_value(gain) == 38
    assert state.get_value(analog + "/preamps/0/48V/value") is True
    assert state.get_value(mute) is True
    # The observer client deliberately distinguishes JSON booleans from
    # numeric levels. Check the real decoder and daemon, including startup.
    for path in (base + "/PanelReadOnly", base + "/DeviceOnline",
                 "/TalkbackOn", f"{base}/outputs/{mon}/DimOn",
                 f"{base}/outputs/{mon}/MixToMono"):
        assert type(state.get_value(path + "/value")) is bool, path
    assert state.get_value("/SampleRate/value") is None
    assert state.get_value("/ClockLocked/value") is None
    for name in ("FaderLevel", "FaderLevelTapered", "Solo", "Pan"):
        assert state.get_prop_dict(analog + "/" + name) is not None
        assert state.get_value(analog + "/" + name + "/value") is None
    hp = observer.topology.output_index("hp", 0)
    hp_level = f"{base}/outputs/{hp}/CRMonitorLevel"
    assert state.is_readonly(hp_level)
    assert state.get_value(hp_level + "/value") == -74.0
    assert state.get_prop_dict(hp_level + "Tapered") is None
    assert state.get_value(f"{base}/outputs/{hp}/Mute/value") is None
    assert state.get_value(f"{base}/outputs/{mon}/CRMonitorLevel/value") == -54
    for name, lane, expected in (("inputs/0", 0, -6.02), (f"outputs/{mon}", 1, -18.06)):
        row = observer._parse_meter_path(f"{base}/{name}/meters/{lane}/MeterLevel/value")
        assert observer._read_meter_values(row)[0] == pytest.approx(expected, abs=.05)

    meter = analog + "/meters/0/MeterLevel/value"
    assert state.get_value(meter) == pytest.approx(-6.02, abs=.05)
    source.path.write_text(TEXT.replace("41", "43").replace("80004000", "ffffffff"))
    observer.refresh_panel()
    for i in range(2):
        path = f"{base}/inputs/{i}/meters/0"
        assert state.get_value(path + "/MeterLevel/value") == 0.0
        assert state.get_value(path + "/MeterClip/value") is True

    async def run():
        server = await asyncio.start_server(observer._handle_text_client, "127.0.0.1", 0)
        async with server:
            port = server.sockets[0].getsockname()[1]

            async def cli(*args):
                return await asyncio.to_thread(subprocess.run, [
                    sys.executable, "-B", str(CLI), "--host", "127.0.0.1", "--port", str(port),
                    "--timeout", "0.3", *args], capture_output=True, timeout=8)

            read = await cli("get", gain)
            assert read.returncode == 0 and json.loads(read.stdout) == 38, read
            write = await cli("set", mute, "false")
            assert write.returncode == 1 and b"read-only" in write.stdout, write
            assert state.get_value(mute) is True
    asyncio.run(run())


@pytest.mark.parametrize("source", ["0000:01:00.0", "10000:01:00.0"], indirect=True)
def test_single_high_lane_is_a_reading(source, tmp_path):
    observer = daemon.PanelObserver(source, 0, tmp_path)
    assert not observer.refresh_panel()
    source.path.write_text(TEXT.replace("41", "42").replace("80004000", "f0000000"))
    assert observer.refresh_panel()
    meter = "/devices/0/inputs/0/meters/0/MeterLevel/value"
    assert observer.state.get_value(meter) == pytest.approx(-.56, abs=.05)


def test_default_map_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    path = daemon.generate_device_map("apollo-twin-mkii")
    assert path.is_file() and tmp_path in path.parents
    assert daemon.generate_device_map("apollo-twin-mkii") == path


def test_sparse_profile_only_reports_its_own_channels(tmp_path, monkeypatch):
    """Use a real four-preamp map with a test-only source, without a hardware backend."""
    from types import SimpleNamespace

    class SparseProfile:
        meters = {}

        def __init__(self, topology, state, descriptor):
            assert topology.preamp_inputs() == {0, 1, 2, 3}
            self.mute = f"/devices/0/outputs/{topology.monitor_output_index()}/Mute"
            self.phase = "/devices/0/inputs/3/preamps/0/Phase"

        def readbacks(self, sample):
            result = {self.mute: sample["mute"]}
            if "phase" in sample:
                result[self.phase] = sample["phase"]
            return result

    sample = dict(mute=True, phase=False)
    source = SimpleNamespace(model="apollo-x4", poll=lambda: (sample.copy(), ()))
    with pytest.raises(ValueError, match="unsupported panel source"):
        daemon.PanelObserver(source, 0, tmp_path)
    monkeypatch.setitem(panel.PROFILES, source.model, SparseProfile)
    observer = daemon.PanelObserver(source, 0, tmp_path)
    state, profile = observer.state, observer.profile
    assert observer.refresh_panel()
    assert state.get_value(profile.phase + "/value") is False
    assert state.get_value(profile.mute + "/value") is True
    assert {p for p in state.all_paths() if state.get_prop_dict(p).get("panel_readback")} == {
        profile.phase, profile.mute}
    for path in ("/TalkbackOn", "/devices/0/inputs/3/preamps/0/Gain",
                 "/devices/0/inputs/3/IOType", "/devices/0/inputs/3/Stereo",
                 profile.mute.replace("/Mute", "/CRMonitorLevel")):
        assert state.get_value(path + "/value") is None
    assert state.get_prop_dict("/devices/0/inputs/0/DirectMonitor") is None
    assert state.get_prop_dict("/devices/0/FrontPanelFocus") is None
    # A supported control with temporarily unavailable telemetry should
    # still respond immediately to a new text subscriber.
    sample["phase"] = None
    assert observer.refresh_panel()
    received = []
    client = SimpleNamespace(helper=False, ubjson=False, id="subscriber", send=received.append)
    observer._subscribe_single(client, profile.phase + "/value")
    assert len(received) == 1
    assert json.loads(received[0].strip(b"\0\n"))["data"] is None
    del sample["phase"]
    assert observer.refresh_panel()
    assert state.get_value(profile.phase + "/value") is None
    assert not state.get_prop_dict(profile.phase).get("panel_readback")


def test_twin_reports_only_physical_meter_lanes(source, tmp_path):
    observer = daemon.PanelObserver(source, 0, tmp_path)
    assert not observer.refresh_panel()
    source.path.write_text(TEXT.replace("41", "42"))
    assert observer.refresh_panel()
    state = observer.state
    for p in ("/devices/0/inputs/0/meters/1/MeterLevel", "/devices/0/inputs/14/Active",
              "/devices/0/outputs/5/Mute", "/devices/0/outputs/5/meters/0/MeterLevel"):
        prop = state.get_prop_dict(p)
        assert prop is None or (not prop.get("panel_readback") and prop["value"] is None)
    assert len([p for p in observer.panel_meters if p.endswith("/MeterLevel")]) == 4
