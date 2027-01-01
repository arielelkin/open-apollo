"""Loopback tests of the existing Console protocol. No real device paths."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest
import panel_readback as panel
import ua_mixer_daemon as daemon
from conftest import ENGINE_DIR

CLI = ENGINE_DIR.parent / "tools/oa-daemon-client.py"
TEXT = """headphone_focus unset
selected_input 0
altmon_select	0
readback generation 41
direct monitor off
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
    assert rb["direct_monitor"] == "off"
    assert lanes == (0x80004000, 0x04000200)
    source.last = time.monotonic() - 2
    with pytest.raises(ValueError, match="stalled"):
        source.poll()


def test_input_fx_is_independent_of_physical_readback(source):
    assert source.poll() is None and source.input_fx is None
    stamp = source.last
    source.path.write_text(TEXT + "input_fx 1 rec\ninput_fx 2 mon\n")
    assert source.poll() is None and source.input_fx == ("rec", "mon")
    assert source.last == stamp
    for generation, (rows, expected) in enumerate((
        ("input_fx 1 pending\ninput_fx 2 none\n", ("pending", "none")),
        ("input_fx 2 none\n", ("unknown", "none")),
        ("input_fx 1 none\ninput_fx 1 rec\ninput_fx 2 mon\n", ("unknown", "mon")),
        ("input_fx 1 none\ninput_fx 2 bad\n", ("none", "unknown")),
        ("", ("unknown", "unknown")),
        ("input_fx 1 none\ninput_fx 2 none\n", ("none", "none")),
    ), 42):
        source.path.write_text(TEXT.replace("41", str(generation)) + rows)
        assert source.poll() == panel.decode(TEXT)[1:]
        assert source.input_fx == expected


def test_input_fx_binding_is_separate_from_source_and_expires_on_ambiguous_feedback(source):
    base = TEXT + ("relay_mode parked_pair\ninput_fx 1 rec\ninput_fx 2 mon\ninput_fx_live_edit 1\n"
                   "controls attempted 0 published 0 verified 0 busy 0 invalid 0\n")
    source.path.write_text(base)
    assert source.poll() is None and source.input_fx_source is None
    valid = base + "input_fx_source 1 line\ninput_fx_source 2 mic\n"
    source.path.write_text(valid)
    assert source.poll() is None and source.input_fx_source == ("line", "mic")
    for bad in (valid + "input_fx_source 1 line\n", valid.replace("1 line\n", "1 other\n"),
                valid.replace("input_fx_live_edit 1", "input_fx_live_edit 0"), valid.replace("busy 0", "busy 1"),
                valid.replace("invalid 0", "invalid 1"), base):
        source.path.write_text(bad)
        assert source.poll() is None and source.input_fx_source[0] == "unknown"


def test_panel_generation_floor_is_separate_from_fresh_readback(source):
    assert source.poll() is None and source.generation_floor == 0  # Older driver.
    row = TEXT.replace("41", "42") + "panel changed generation 39\n"
    source.path.write_text(row)
    sample = source.poll()
    assert source.generation_floor == 39 and sample == panel.decode(TEXT)[1:]
    # A refused command can require a newer sample even before it arrives.
    row = row.replace("generation 39", "generation 43")
    source.path.write_text(row)
    assert source.poll() is None and source.generation_floor == 43
    assert source.generation == 42
    source.path.write_text(row.replace("42", "43"))
    assert source.poll() == sample and source.generation_floor == 43


@pytest.mark.parametrize("records", [
    (), ("0",), ("01",), ("bad",), ("1", "2"), pytest.param(("1" * 5000,), id="oversized")
])
def test_bad_generation_floor_withholds_controls_only(source, records):
    source.path.write_text(TEXT + "panel changed generation 40\n")
    assert source.poll() is None
    rows = "".join(f"panel changed generation {n}\n" for n in records)
    source.path.write_text(TEXT.replace("41", "42") + rows)
    assert source.poll() == panel.decode(TEXT)[1:]
    assert source.generation_floor > source.generation


@pytest.mark.parametrize("flags", [(), ("0",), ("1",), ("01",), ("2",), ("1", "1"), ("1", "bad")])
def test_unmute_latch_requires_one_current_record(source, flags):
    source.path.write_text(TEXT + "monitor unmuted_at_zero 1\n")
    assert source.poll() is None and source.unmuted_at_zero
    rows = "".join(f"monitor unmuted_at_zero {v}\n" for v in flags)
    source.path.write_text(TEXT + rows)
    assert source.poll() is None and source.unmuted_at_zero
    source.path.write_text(TEXT.replace("41", "42") + rows)
    sample = source.poll()[0]
    assert source.unmuted_at_zero is (flags == ("1",))
    assert "unmuted_at_zero" not in sample


@pytest.mark.parametrize("record, expected", [
    ("", 0), ("monitor hp_ceiling 88\n", 88), ("monitor hp_ceiling 148\n", 148),
    ("monitor hp_ceiling 149\n", 0), ("monitor hp_ceiling 01\n", 0),
    ("monitor hp_ceiling 3\nmonitor hp_ceiling bad\n", 0),
])
def test_headphone_ceiling_requires_one_current_record(source, record, expected):
    source.path.write_text(TEXT + "monitor hp_ceiling 148\n")
    assert source.poll() is None
    source.path.write_text(TEXT.replace("41", "42") + record)
    sample = source.poll()[0]
    assert source.hp_ceiling == expected
    assert "hp_ceiling" not in sample


@pytest.mark.parametrize("record, expected", [
    ("", None), ("10 47", (10, 47)), ("41 37", (41, 37)),
    ("09 47", None), ("47 48", None), ("19", None), ("0 0", None),
    ("010 29", None), ("33 33 33", None), ("33 33\nmonitor line_ceiling bad", None),
])
def test_line_limits_are_a_single_current_pair(source, record, expected):
    source.path.write_text(TEXT + "monitor line_ceiling 47 47\n")
    assert source.poll() is None
    row = f"monitor line_ceiling {record}\n" if record else ""
    source.path.write_text(TEXT.replace("41", "42") + row)
    sample = source.poll()[0]
    assert source.line_ceiling == expected
    assert "line_ceiling" not in sample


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


def test_cached_diagnostics_do_not_look_like_control_rows():
    extra = ("monitor hp_ceiling 100\nmonitor unmuted_at_zero 1\n"
             "source failure waiter generation 40 seq_wr 5 input 1 line 0 moved 1 error -5\n")
    assert panel.decode(TEXT + extra) == panel.decode(TEXT)


def test_relay_preamp_focus_requires_one_exact_row():
    marker = "relay_focus monitor input1 input2\n"
    assert panel.decode(TEXT + marker)[1]["relay_preamp_focus"] is True
    for extra in ("", " " + marker, marker * 2, marker.rstrip() + " extra\n",
                  marker + "  relay_focus ?\n"):
        assert panel.decode(TEXT + extra)[1]["relay_preamp_focus"] is False


def test_parked_pair_requires_a_single_consistent_driver_marker():
    marker = "relay_mode parked_pair\n"
    assert panel.decode(TEXT + marker)[1]["relay_parked_pair"] is True
    for extra in (" " + marker, marker * 2, marker.upper(), marker.rstrip() + " extra\n",
                  marker + "relay_focus monitor input1 input2\n"):
        values = panel.decode(TEXT + extra)[1]
        assert values["relay_invalid"] and not values.get("relay_parked_pair")


def test_manual_phantom_needs_explicit_profile_and_matching_raw_gain_codes():
    pair = "relay_mode parked_pair\n"
    manual = "phantom_mode manual\n"
    raw = "panel sample_ns 47000000000 words 0000000a 8001002b 0000079d c0000040\n"
    valid = TEXT.replace("line 1", "line 0") + pair + raw + manual
    assert panel.decode(valid)[1]["phantom_manual"] is True
    for bad in ("", " " + manual, manual * 2, manual.upper(), manual.rstrip() + " extra\n",
                manual + "phantom_mode disabled\n"):
        assert not panel.decode(valid.replace(manual, bad))[1].get("phantom_manual")
    for bad in (valid.replace(pair, ""), valid.replace(raw, ""), valid + raw,
                valid.replace("79d", "79c"), valid.replace("79d", "7bf").replace("gain 38", "gain 65")):
        values = panel.decode(bad)[1]
        assert not values.get("phantom_manual") and values["preamp_0_48v"]


def test_unconfirmed_phantom_off_keeps_flag_visible_but_withdraws_idle_binding(source):
    rows = (TEXT.replace("line 1", "line 0") + "relay_mode parked_pair\nphantom_mode manual\n"
            "panel sample_ns 47000000000 words 0000000a 8001002b 0000079d c0000040\n"
            "input_fx 1 none\ninput_fx 2 none\ninput_fx_live_edit 1\n"
            "input_fx_source 1 none\ninput_fx_source 2 none\n")
    source.path.write_text(rows + "controls attempted 0 published 0 verified 0 busy 0 invalid 0\n")
    assert source.poll() is None and source.input_fx_source == ("none", "none")
    source.path.write_text(rows.replace("generation 41", "generation 42") +
                           "controls attempted 1 published 1 verified 0 busy 0 invalid 1\n"
                           "phantom failure waiter generation 42 seq_wr 12 input 1 enabled 0 moved 0 "
                           "error -110 xor0 00000000 xor2 00000000 xor3 00000000 xor6 00000000\n")
    values, _ = source.poll()
    assert values["preamp_0_48v"] and not values["preamp_1_48v"]
    assert source.input_fx_source == ("unknown", "unknown")


def test_ambiguous_optional_route_never_confirms_off():
    extra = "  direct monitor input1\n"
    assert panel.decode(TEXT + extra)[1]["direct_monitor"] == "unknown"


@pytest.mark.parametrize("i", [0, 1])
def test_desktop_mic_gain_checks_unclamped_code_per_input(i):
    from panel_control import Change, desktop_options

    def row(word):
        return f"panel sample_ns 47000000000 words 00000000 8001002b {word:08x} c0000040\n"

    text = TEXT.replace("line 1", "line 0").replace("phantom 1", "phantom 0")
    text = text.replace("gain 38", "gain 65").replace("gain 39", "gain 65")
    original = panel.decode(text)[1]  # Older drivers omit the raw words.
    options = desktop_options(original, mic_gain=True)
    full_options = desktop_options(original, mic_controls=True)
    key = f"micgain{i+1}"
    full_targets = {f"gain{i+1}": 10, f"hpf{i+1}": 1-i, f"phase{i+1}": 1-i, f"micpad{i+1}": i}
    assert key in options
    assert full_targets.keys() <= set(full_options)
    change = Change(key, 10, 41, 1, desktop3=True, mic=True)
    full_changes = [Change(k, target, 41, 1, desktop3=True, mic=True) for k, target in full_targets.items()]
    for code in (0, 56, *range(57, 64)):
        word = 0x1000f000 | (code << (6 * i)) | (56 << (6 * (1-i)))
        values = panel.decode(text + row(word))[1]
        assert values[f"preamp_{i}_gain"] == 65
        assert desktop_options(values, mic_gain=True) == tuple(k for k in options if code == 56 or k != key)
        assert bool(change.expected(values)) is (code == 56)
        expected_full = tuple(k for k in full_options if code == 56 or k not in full_targets)
        assert desktop_options(values, mic_controls=True) == expected_full
        for full_change in full_changes:
            assert bool(full_change.expected(values)) is (code == 56)
    for bad in (row(0xe38) * 2, "panel sample_ns bad\n"):
        values = panel.decode(text + bad)[1]
        assert desktop_options(values, mic_gain=True) == desktop_options(original)
        assert desktop_options(values, mic_controls=True) == desktop_options(original)
    line = TEXT.replace("gain 38", "gain 0").replace("gain 39", "gain 0")
    assert panel.decode(line + row(0)) == panel.decode(line)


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
            async def tick():
                gen = 45
                while True:
                    source.path.write_text(TEXT.replace("41", str(gen)))
                    observer.refresh_panel()
                    gen += 1
                    await asyncio.sleep(.05)

            ticks = asyncio.create_task(tick())
            try:
                result = await cli("panel", "--observer", "--meters", "--json")
                assert result.returncode == 0, result
                snapshot = json.loads(result.stdout)
                assert snapshot[base + "/DirectMonitor/value"] == "off"
                for args in ([], ["--meters"]):
                    report = await cli("panel", "--observer", *args)
                    assert report.returncode == 0 and b"Direct monitoring OFF" in report.stdout
            finally:
                ticks.cancel()
                await asyncio.gather(ticks, return_exceptions=True)
            assert snapshot[gain] == 38 and snapshot[mute] is True
            for flag in ("MixToMono", "DimOn"):
                assert type(snapshot[f"{base}/outputs/{mon}/{flag}/value"]) is bool
            assert snapshot[hp_level + "/value"] == -74.0
            assert snapshot[analog + "/SelectedOnFront/value"] is True
            assert snapshot[analog + "/Stereo/value"] is False
            assert snapshot[base + "/inputs/1/Stereo/value"] is False
            assert snapshot[base + "/FrontPanelFocus/value"] == "input1"
            assert snapshot[f"{base}/outputs/{hp}/SelectedOnFront/value"] is False
            assert snapshot["/TalkbackOn/value"] is False
            assert snapshot[base + "/AltMonSelection/value"] == 0
            assert snapshot[meter] == pytest.approx(-6.02, abs=.05)
            assert snapshot[meter.replace("MeterLevel", "MeterPeakLevel")] == pytest.approx(-6.02, abs=.05)
            assert snapshot[meter.replace("MeterLevel", "MeterClip")] is False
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


@pytest.mark.parametrize("option", ["--preserve-hardware", "--usb"])
def test_daemon_rejects_pci_fallback(monkeypatch, option):
    monkeypatch.setattr(daemon, "isolated_panel_probe", lambda: True)
    if option == "--usb":
        monkeypatch.setattr(daemon, "hardware_usb", None)
    monkeypatch.setattr(daemon, "make_backend", lambda *a: pytest.fail("opened test probe"))
    monkeypatch.setattr(sys, "argv", ["daemon", option])
    with pytest.raises(SystemExit) as error:
        daemon.main()
    assert error.value.code == 2


def test_isolated_pci_probe_allows_explicit_usb(monkeypatch):
    class SelectedUSB(Exception):
        pass

    def select_usb(**kwargs):
        raise SelectedUSB

    monkeypatch.setattr(daemon, "isolated_panel_probe", lambda: True)
    monkeypatch.setattr(daemon.hardware_usb, "HardwareUSB", select_usb)
    monkeypatch.setattr(daemon, "HardwareBackend", lambda *a, **k: pytest.fail("PCI backend"))
    monkeypatch.setattr(sys, "argv", ["daemon", "--usb"])
    with pytest.raises(SelectedUSB):
        daemon.main()


@pytest.mark.parametrize("detached", [False, True])
def test_observer_server_stops_on_loss(tmp_path, monkeypatch, detached):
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
    # Build the model before timing the asynchronous server lifecycle.
    # Loading the full map is synchronous and unrelated to socket shutdown.
    observer = daemon.PanelObserver(source, 0, tmp_path)

    async def run():
        task = asyncio.create_task(observer.observe())
        while not observer.server and not task.done():
            await asyncio.sleep(.01)
        assert not task.done()
        assert observer.state.get_value("/initialized/value") is True
        port = observer.server.sockets[0].getsockname()[1]
        _, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            writer.write(b"subscribe /MeterPulse/value\0")
            await writer.drain()
            while not observer.clients:
                await asyncio.sleep(.01)
            client = next(iter(observer.clients.values()))
            import socket
            # Bound loopback buffers so the kernel cannot accept the whole
            # pending reply and finish close before we exercise shutdown.
            client.writer.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 16384)
            writer.transport.pause_reading()
            payload = b"x" * (4 * 1024 * 1024)
            if detached:
                # Queue the reply after removal from clients, just before
                # close. An earlier write may stall the normal drain instead.
                close = client.writer.close

                def close_with_reply():
                    if not client.writer.is_closing():
                        client.writer.write(payload)
                    close()

                monkeypatch.setattr(client.writer, "close", close_with_reply)
                writer.write_eof()
                while observer.clients:
                    await asyncio.sleep(.01)
                assert client.writer in observer._panel_writers
                assert client.writer.transport.get_write_buffer_size() > 0
            else:
                client.writer.write(payload)
            source.lost = True
            with pytest.raises(ValueError, match="device lost"):
                await asyncio.wait_for(task, 3)
            assert not observer.server.is_serving()
            await asyncio.wait_for(client.writer.wait_closed(), 2)
            assert not observer._panel_writers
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

def test_panel_sigterm_cancels_and_joins(monkeypatch):
    import signal

    stopped = []

    class Waiting:
        closing = False

        async def observe(self):
            try:
                await asyncio.Future()
            finally:
                await asyncio.sleep(0)
                stopped.append(True)

    async def run():
        loop = asyncio.get_running_loop()
        handlers = {}
        monkeypatch.setattr(loop, "add_signal_handler", handlers.__setitem__)
        monkeypatch.setattr(loop, "remove_signal_handler", handlers.pop)
        task = asyncio.create_task(daemon._run_panel_observer(Waiting()))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        handlers[signal.SIGTERM]()
        await asyncio.sleep(0)
        handlers[signal.SIGTERM]()
        await asyncio.wait_for(task, 1)
        assert not handlers and stopped == [True]

    asyncio.run(run())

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
        route = ("off", "unknown", "on", "off")[i]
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

def test_meter_gap_clears_held_values_per_word():
    from metering import ReadbackMeter, SILENCE_DB
    m = ReadbackMeter([(8, 16, 16, 0), (18, 16, 16, 1)])
    words = [0] * 40
    words[8] = words[18] = 0xfffe0000
    m.feed(words)
    assert m.get_input_meter(0)[2]
    m.feed(words, unavailable={8})
    m.feed([0] * 40)
    assert m.get_input_meter(0) == (SILENCE_DB, SILENCE_DB, False)
    assert m.get_input_meter(1)[2]


def test_sparse_profile_only_reports_its_own_channels(tmp_path, monkeypatch):
    """Use a real four-preamp map with a test-only source, no x4 probe or grants."""
    from types import SimpleNamespace
    from panel_control import PanelControls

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

    async def attach():
        with pytest.raises(RuntimeError, match="matching panel observer"):
            async with PanelControls(observer, tmp_path / "unsupported.sock"):
                pytest.fail("attached a Twin controller to a different profile")

    if os.getuid() != 0:
        asyncio.run(attach())
        assert state.get_prop_dict(PanelControls.property_path) is None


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
