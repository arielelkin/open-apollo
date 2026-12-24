"""Loopback tests of the existing Console protocol. No real device paths."""
import asyncio
import json
from pathlib import Path
import subprocess
import sys
import time

import pytest
import panel_readback as panel
import ua_mixer_daemon as daemon
from conftest import ENGINE_DIR

CLI = ENGINE_DIR.parent / "tools/oa-daemon-client.py"
TEXT = """altmon_select	0
readback generation 41
monitor raw 84 mute 1 dim 0 mono 1
headphone raw 44 talk 0
meter words 80004000 04000200
switches 1 pad 1 lowcut 0 phase 0 link 0
input 1 line 1 phantom 1 gain 38 hiz1 0
switches 2 pad 0 lowcut 1 phase 1 link 0
input 2 line 1 phantom 0 gain 39 hiz1 0
"""


@pytest.fixture
def source(tmp_path, monkeypatch):
    address = "0000:01:00.0"
    device = tmp_path / address
    device.mkdir()
    driver = tmp_path / "ua_apollo"
    driver.mkdir()
    (device / "driver").symlink_to(driver)
    card = tmp_path / "card4"
    card.mkdir()
    (card / "device").symlink_to(device)
    bdf = tmp_path / "mkii_test_bdf"
    bdf.write_text(address)
    monkeypatch.setattr(panel, "PARAMETER", bdf)
    monkeypatch.setattr(panel, "ASOUND", tmp_path)
    monkeypatch.setattr(panel, "SOUND", tmp_path)
    (card / "mixer_state").write_text(TEXT)
    return panel.Panel(4)


def test_lifetime(source):
    assert source.poll() is None
    assert source.poll() is None
    source.last = time.monotonic() - 3
    source.path.write_text(TEXT.replace("41", "42"))
    rb, lanes = source.poll()
    assert rb["preamp_0_48v"] and rb["preamp_0_micline"]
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
panel attempted 0 published 0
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


def test_panel_console_and_cli(source, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr(daemon, "HardwareBackend", lambda *a: pytest.fail("opened a device"))
    monkeypatch.setattr(daemon.HardwareRouter, "link_readback", lambda *a: pytest.fail("link write"))
    observer = daemon.PanelObserver(source, 0, tmp_path)
    assert observer.hw_router is None
    assert not observer.refresh_panel()
    source.path.write_text(TEXT.replace("41", "42").replace("link 0", "link 1"))
    assert observer.refresh_panel()
    assert observer.topology.preamp_inputs() == {0, 1}
    mon = observer.topology.monitor_output_index()
    base = "/devices/0"
    analog = base + "/inputs/0"
    gain = analog + "/preamps/0/Gain/value"
    mute = f"{base}/outputs/{mon}/Mute/value"
    state = observer.state
    assert state.get_value(analog + "/IOType/value") == "Line"
    assert state.get_value(gain) == 38
    assert state.get_value(analog + "/preamps/0/48V/value") is True
    assert state.get_value(mute) is True
    assert state.get_value("/SampleRate/value") is None
    assert state.get_value("/ClockLocked/value") is None
    hp = observer.topology.output_index("hp", 0)
    assert state.get_value(f"{base}/outputs/{hp}/Mute/value") is None
    assert state.get_value(f"{base}/outputs/{mon}/CRMonitorLevel/value") == -54
    for name, lane, expected in (("inputs/0", 0, -6.02), (f"outputs/{mon}", 1, -18.06)):
        row = observer._parse_meter_path(f"{base}/{name}/meters/{lane}/MeterLevel/value")
        assert observer._read_meter_values(row)[0] == pytest.approx(expected, abs=.05)

    meter = analog + "/meters/0/MeterLevel/value"
    assert state.get_value(meter) == pytest.approx(-6.02, abs=.05)
    source.path.write_text(TEXT.replace("41", "43").replace("80004000", "ffffffff"))
    observer.refresh_panel()
    assert state.get_value(meter) is None
    source.path.write_text(TEXT.replace("41", "44"))
    observer.refresh_panel()
    assert state.get_value(meter) == pytest.approx(-6.02, abs=.05)

    async def run():
        server = await asyncio.start_server(observer._handle_text_client, "127.0.0.1", 0)
        async with server:
            port = server.sockets[0].getsockname()[1]

            async def cli(*args):
                return await asyncio.to_thread(subprocess.run, [
                    sys.executable, "-B", str(CLI), "--port", str(port),
                    "--timeout", "0.3", *args], capture_output=True, timeout=8)

            read = await cli("get", gain)
            assert read.returncode == 0 and json.loads(read.stdout) == 38, read
            result = await cli("panel", "--observer", "--json")
            assert result.returncode == 0, result
            snapshot = json.loads(result.stdout)
            assert snapshot[gain] == 38 and snapshot[mute] is True
            assert snapshot[meter] == pytest.approx(-6.02, abs=.05)
            assert sum("/MeterLevel/" in key for key in snapshot) == 4
            assert f"{base}/outputs/{hp}/Mute/value" not in snapshot
            write = await cli("set", mute, "false")
            assert write.returncode == 1 and b"read-only" in write.stdout, write
            assert state.get_value(mute) is True
    asyncio.run(run())


def test_isolated_guard(monkeypatch, tmp_path):
    import hardware
    from io import StringIO
    from unittest.mock import Mock

    path = tmp_path / "fake"
    path.touch()
    backend = hardware.HardwareBackend(str(path))
    for value in ("", "(null)", "0000:01:00.0"):
        monkeypatch.setattr(hardware, "open", lambda *args: StringIO(value), raising=False)
        assert hardware.isolated_panel_probe() == (value == "0000:01:00.0")
    with monkeypatch.context() as m:
        opening = Mock(side_effect=AssertionError("opened test probe"))
        m.setattr(hardware.os, "open", opening)
        assert not backend.open()
        assert not backend.reopen()
        opening.assert_not_called()


def test_daemon_rejects_normal_start(monkeypatch):
    monkeypatch.setattr(daemon, "isolated_panel_probe", lambda: True)
    monkeypatch.setattr(daemon, "make_backend", lambda *a: pytest.fail("opened test probe"))
    monkeypatch.setattr(sys, "argv", ["daemon", "--preserve-hardware"])
    with pytest.raises(SystemExit) as error:
        daemon.main()
    assert error.value.code == 2


def test_observer_server_stops_on_loss(tmp_path, monkeypatch):
    """Cover startup and teardown with a subscriber that never reads."""
    class Synthetic:
        model = "apollo-twin-mkii"
        lost = False

        def poll(self):
            if self.lost:
                raise ValueError("device lost")
            return panel.decode(TEXT)[1:]

    monkeypatch.setattr(daemon, "HardwareBackend", lambda *a: pytest.fail("device open"))
    monkeypatch.setattr(daemon, "make_meter", lambda *a: pytest.fail("audio stream"))
    monkeypatch.setattr(daemon.MixerDaemon, "_push_defaults_to_hardware",
                        lambda *a: pytest.fail("hardware init"))
    source = Synthetic()

    async def run():
        observer = daemon.PanelObserver(source, 0, tmp_path)
        task = asyncio.create_task(observer.observe())
        while not observer.server and not task.done():
            await asyncio.sleep(.01)
        assert not task.done()
        port = observer.server.sockets[0].getsockname()[1]
        _, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            writer.write(b"subscribe /MeterPulse/value\0")
            await writer.drain()
            while not observer.clients:
                await asyncio.sleep(.01)
            client = next(iter(observer.clients.values()))
            client.writer.write(b"x" * (4 * 1024 * 1024))
            source.lost = True
            with pytest.raises(ValueError, match="device lost"):
                await asyncio.wait_for(task, 3)
            assert not observer.server.is_serving()
            # Simulate the first scheduler turn of a just-accepted client.
            from unittest.mock import Mock
            late = Mock()
            await observer._handle_text_client(None, late)
            late.transport.abort.assert_called_once()
            assert all(c.writer is not late for c in observer.clients.values())
            assert observer.state.get_value("/devices/0/DeviceOnline/value") is False
        finally:
            writer.transport.abort()

    asyncio.run(asyncio.wait_for(run(), 8))
