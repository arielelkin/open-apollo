# SPDX-License-Identifier: GPL-2.0-only
"""Replay a synthetic ALSA cache through the normal engine wire protocol."""
import asyncio
from pathlib import Path
import sys
from unittest.mock import AsyncMock, Mock

import pytest

import json_frame_codec
import ua_mixer_daemon as daemon
from test_console_gain import MemoryWriter, decode
from test_panel_readback import TEXT, sends, source  # noqa: F401


@pytest.fixture
def observer(source, tmp_path, monkeypatch, request):
    def forbidden(*args, **kwargs):
        pytest.fail("passive path reached hardware, session setup, editing or persistence")

    for key in ("make_backend", "HardwareBackend", "make_meter", "ConsoleCommands",
                "AutoGainService", "BonjourAnnouncer", "load_network_id"):
        monkeypatch.setattr(daemon, key, forbidden)
    for key in ("_push_defaults_to_hardware", "_handle_set", "_handle_post"):
        monkeypatch.setattr(daemon.MixerDaemon, key, forbidden)
    for key in ("enable_persistence", "save_now", "_schedule_save", "set"):
        monkeypatch.setattr(daemon.StateTree, key, forbidden)
    monkeypatch.setattr(daemon.HardwareRouter, "link_readback", forbidden)
    initial = getattr(request, "param", TEXT)
    source.path.write_text(initial)
    obs = daemon.PanelObserver(source, 0, tmp_path)
    assert obs.host == "127.0.0.1" and obs.helper_port == 0
    assert obs.hw_router is obs.state.on_set is obs.helper_tree is None
    assert obs.state.get_value("/devices/0/DeviceOnline") is False
    assert not obs.refresh_panel()
    assert obs.state.get_value("/MeterPulse") is None
    source.path.write_text(initial.replace("41", "42"))
    assert obs.refresh_panel()
    yield obs
    assert not obs.state._dirty and obs.state._save_path is None


def test_direct_sends_share_the_mixer_without_replaying_meter_samples(source, tmp_path):
    obs = daemon.PanelObserver(source, 0, tmp_path)
    source.path.write_text(sends())
    assert not obs.refresh_panel()
    pulse = "/MeterPulse"
    for rev, (route, left, right) in enumerate((
            ("off", "off", "off"), ("input1", "on", "off"), ("input2", "off", "on"),
            ("both", "on", "on"), ("unknown", "unknown", "unknown")), 1):
        source.path.write_text(sends(rev, route, int(route != "unknown")).replace("41", "42"))
        assert obs.refresh_panel() is (rev == 1)
        assert obs.state.get_value(pulse) == 1
        assert obs.state.get_value("/devices/0/DirectMonitor") == route
        for path, state in zip(obs.profile.inputs, (left, right)):
            prop = obs.state.get_prop_dict(path + "/DirectMonitor")
            assert prop["value"] == state and prop["panel_readback"] and prop["readonly"]


def test_observed_properties(observer):
    state, profile = observer.state, observer.profile
    for path in ("/devices/0/DeviceOnline", "/devices/0/PanelReadOnly"):
        assert state.get_value(path) is True
        assert "panel_readback" not in state.get_prop_dict(path)
    left, right = profile.inputs
    assert state.get_value(left + "/Stereo") is True
    assert state.get_value(right + "/Stereo") is False
    assert state.get_value(profile.mon + "/CRMonitorLevel") == -96.0
    assert state.get_value(profile.hp + "/CRMonitorLevel") == -74.0
    for path in ("/TalkbackOn", profile.mon + "/Mute", profile.mon + "/MixToMono",
                 profile.mon + "/DimOn", left + "/preamps/0/48V"):
        assert type(state.get_value(path)) is bool
        assert state.get_prop_dict(path)["panel_readback"] is True
    assert state.get_prop_dict(profile.mon + "/CRMonitorLevelTapered")["panel_readback"] is True
    for path in ("/SampleRate", left + "/FaderLevel", left + "/Solo", left + "/Pan"):
        prop = state.get_prop_dict(path)
        assert prop["value"] is None and prop["readonly"] is True
        assert "default" not in prop and "panel_readback" not in prop
    assert len([p for p in observer.panel_meters if p.endswith("/MeterLevel")]) == 4
    assert not observer.refresh_panel()
    assert state.get_value("/MeterPulse") == 1


def test_dispatch_refuses_edits_in_all_formats(observer):
    writer = MemoryWriter()
    client = daemon.MixerClient(None, writer)

    def send(data):
        observer._feed_client_data(client, data)

    send(b"set /Sleep false\0")
    assert not writer.frames and not client.sleep
    mute = observer.profile.mon + "/Mute/value"
    for request in (f"set {mute}?func_id=5 true", "post /NewSession?func_id=5 {}",
                    "set /Sleep/value?func_id=5 true", "set /Sleep?func_id=5 1"):
        send(request.encode() + b"\0")
    for msg in decode(writer.frames, False):
        assert "read-only" in msg["error"] and msg["parameters"]["func_id"] == 5
    assert len(writer.frames) == 4
    send(daemon.json_encode_frame({"cmd": "post", "url": "/Reset", "data": {}}))
    assert "read-only" in json_frame_codec.decode_frame(writer.frames[-1])["error"]
    send(daemon.ubjson_encode_response({"cmd": "set", "url": mute, "value": True}))
    assert "read-only" in decode(writer.frames[-1:], True)[0]["error"]
    assert observer.state.get_value(mute) is False


def test_null_subscription_and_recovery(observer):
    source, state = observer.source, observer.state
    path = observer.profile.inputs[0] + "/meters/0/MeterLevel/value"
    assert state.get_value(path) == pytest.approx(-6.02, abs=.05)
    source.path.write_text(TEXT.replace("41", "43").replace("80004000", "f0000000"))
    assert observer.refresh_panel()
    assert state.get_prop_dict(path)["panel_readback"] is True
    assert state.get_value(path) is None
    writer = MemoryWriter()
    client = daemon.MixerClient(None, writer)
    state.register_callback(client.id, lambda p, v: observer._send_response(client, p, v))
    observer._feed_client_data(client, f"get {path}?func_id=3\0subscribe {path}\0".encode())
    assert decode(writer.frames, False) == [
        {"path": path, "data": None, "parameters": {"func_id": 3}},
        {"path": path, "data": None},
    ]
    source.path.write_text(TEXT.replace("41", "44"))
    assert observer.refresh_panel()
    assert decode(writer.frames, False)[-1]["data"] == pytest.approx(-6.02, abs=.05)


def test_local_status_publishes_only_the_selected_cards_defaults(observer, monkeypatch):
    import json
    import threading
    from test_pipewire_state import desktop, REMOVALS

    state = observer.state
    prefix = "/openapollo/pipewire/"
    sink, source = prefix + "DefaultSink", prefix + "DefaultSource"
    assert state.get_prop_dict(sink) is None  # ordinary passive observer
    observer.observe_defaults(0)
    graph, info, _ = desktop()
    events, calls = [], []
    owner = threading.get_ident()

    def run(cmd, env, **kwargs):
        assert cmd == ["pw-dump"] and env["XDG_RUNTIME_DIR"] == "/mock/session"
        assert threading.get_ident() != owner
        calls.append(cmd)
        return REMOVALS + json.dumps(graph)

    monkeypatch.setenv("XDG_RUNTIME_DIR", "/mock/session")
    monkeypatch.setattr(daemon.pipewire_state, "run_tool", run)
    monkeypatch.setattr(daemon.pipewire_state, "locate", Mock(side_effect=AssertionError))

    async def check():
        observer._poll_pipewire()
        assert observer._pw_task is None
        state.register_callback("test", lambda p, v: events.append((p, v)))
        # A panel watch requests MeterPulse. A GUI can subscribe directly.
        state.subscribe("test", "/MeterPulse/value")
        observer._poll_pipewire()
        await observer._pw_task
        assert state.get_value(sink) == "apollo_monitor"
        assert state.get_value(source) == "apollo_mic_1"
        state.unsubscribe("test", "/MeterPulse/value")
        state.subscribe("test", sink + "/value")
        info[100]["props"]["api.alsa.pcm.card"] = 1
        observer._poll_pipewire()
        assert len(calls) == 1
        observer._pw_next = 0
        observer._poll_pipewire()
        await observer._pw_task
        assert events == [(sink + "/value", "")]
        assert not state.get_value(sink)
        assert state.get_value(source) == "apollo_mic_1"
        assert len(calls) == 2
        assert "panel_readback" not in state.get_prop_dict(sink)
        assert state.get_prop_dict(source)["readonly"] is True
        for field in ("ForceQuantum", "Streams", "Nodes", "Owner"):
            assert state.get_prop_dict(prefix + field) is None
        assert state.get_value("/MeterPulse") == 1
        # A new one-shot CLI must see a pending poll, not the previous
        # session's positive selection or an apparently unrelated default.
        state.unsubscribe_all("test")
        observer._expire_pipewire_if_idle()
        assert state.get_value(source) is None
        state.subscribe("test", "/MeterPulse/value")
        observer._poll_pipewire()
        state.unsubscribe_all("test")
        observer._expire_pipewire_if_idle()
        await observer._pw_task
        assert state.get_value(source) is None
        assert len(calls) == 3

    asyncio.run(check())


def test_meter_gap_clears_only_affected_holds():
    meter = daemon.ReadbackMeter([(8, 16, 16, 0), (18, 16, 12, 1)])
    meter.set_holds(-1, -1)
    words = [0] * 40
    words[8], words[18] = 0xfffe0000, 0x0fff0000
    meter.feed(words)
    assert meter.get_channel_meter(0)[2]
    meter.feed([0] * 40, unavailable={8})
    meter.feed([0] * 40)
    assert meter.get_channel_meter(0) == (daemon.SILENCE_DB, daemon.SILENCE_DB, False)
    assert meter.get_channel_meter(1)[2]


def test_loss_publishes_offline_and_stops(observer, monkeypatch):
    source = observer.source
    source.path.write_text(TEXT.replace("41", "43"))
    events = []
    observer.state.register_callback("test", lambda p, v: events.append((p, v)))
    observer.state.subscribe("test", "/devices/0/DeviceOnline/value")
    observer.state.subscribe("test", "/MeterPulse/value")
    server = Mock()
    writer = MemoryWriter()
    writer.drain = AsyncMock()
    writer.wait_closed = AsyncMock()
    writer.close = Mock()

    async def listen(handler, host, port, **kwargs):
        assert host == "127.0.0.1" and handler == observer._handle_text_client
        reader = asyncio.StreamReader()
        reader.feed_data(b"set /Sleep false\0get /devices/0?func_id=7\0")
        reader.feed_eof()
        await handler(reader, writer)
        assert not observer.clients
        assert {"path": "/initialized/value", "data": True} in decode(writer.frames, False)
        device = decode(writer.frames, False)[-1]
        assert device["parameters"]["func_id"] == 7
        assert device["data"]["properties"]["PanelReadOnly"]["value"] is True
        source.path.rename(source.path.with_name("detached"))
        source.path.write_text(TEXT.replace("41", "44"))
        return server

    monkeypatch.setattr(asyncio, "start_server", listen)
    with pytest.raises(ValueError, match="replaced"):
        asyncio.run(observer.start())
    server.close.assert_called_once()
    writer.wait_closed.assert_awaited_once()
    assert events == [("/MeterPulse/value", 2), ("/devices/0/DeviceOnline/value", False)]


def test_busy_port_never_falls_back(observer, monkeypatch):
    observer.source.path.write_text(TEXT.replace("41", "43"))
    listen = AsyncMock(side_effect=OSError("busy"))
    monkeypatch.setattr(asyncio, "start_server", listen)
    with pytest.raises(OSError, match="busy"):
        asyncio.run(observer.start())
    listen.assert_awaited_once()
    assert observer.state.get_value("/devices/0/DeviceOnline") is False


def test_explicit_option_precedes_backend_and_state(monkeypatch):
    observe = Mock()
    monkeypatch.setattr(daemon, "observe_panel", observe)
    monkeypatch.setattr(daemon, "make_backend", lambda *a: pytest.fail("hardware fallback"))
    argv = ["daemon", "--observe-panel", "0"]
    monkeypatch.setattr(sys, "argv", argv)
    daemon.main()
    observe.assert_called_once_with(0, 4710, False, engine_socket=None, panel_outputs=False,
                                    panel_preamps=False, panel_direct=False)
    for conflict in (["--usb"], ["--preserve-hardware"], ["--no-hardware"],
                     ["--engine-sock=/mock"], ["--engine-socket", "relative"],
                     ["--panel-outputs"], ["--panel-outputs", "--panel-output-socket=/mock"],
                     ["--engine-socket=/mock", "--panel-outputs", "--panel-outputs"],
                     ["--engine-socket=/mock", "--engine-sock=/other"],
                     ["--engine-socket=/mock", "--panel-output"],
                     ["--panel-preamps"], ["--panel-outputs", "--panel-preamps"],
                     ["--engine-socket=/mock", "--panel-outputs", "--panel-direct"],
                     ["--engine-socket=/mock", "--panel-outputs", "--panel-preamps", "--panel-dir"],
                     ["--engine-socket=/mock", "--panel-outputs", "--panel-preamps",
                      "--panel-direct", "--panel-direct"],
                     ["--engine-socket=/mock", "--panel-preamps"],
                     ["--engine-socket=/mock", "--panel-outputs", "--panel-preamp"],
                     ["--engine-socket=/mock", "--panel-outputs", "--panel-gains"],
                     ["--engine-socket=/mock", "--panel-outputs", "--panel-preamps", "--panel-preamps"],
                     ["--panel-mute-socket=/mock"], ["--panel-output-socket=/mock"],
                     ["--panel-output-s=/mock"],
                     ["--panel", "/nonexistent"], ["--panel-mute=/nonexistent"],
                     ["--panel-out", "foo"], ["--panel-output-socket", "foo", "--panel-mute-socket", "bar"],
                     ["--host", "0.0.0.0"], ["--ws"], ["--port", "0"],
                     ["--native-plugin-bundles"], ["--device-map", "x.json"]):
        monkeypatch.setattr(sys, "argv", argv + conflict)
        with pytest.raises(SystemExit) as exc:
            daemon.main()
        assert exc.value.code == 2
    observe.assert_called_once()
    monkeypatch.setattr(sys, "argv", ["daemon", "--engine-socket", "/mock"])
    with pytest.raises(SystemExit):
        daemon.main()
    monkeypatch.setattr(sys, "argv", argv + ["--engine-socket", "/mock/engine"])
    daemon.main()
    observe.assert_called_with(0, 4710, False, engine_socket=Path("/mock/engine"),
                               panel_outputs=False, panel_preamps=False, panel_direct=False)
    monkeypatch.setattr(sys, "argv", argv + ["--engine-socket=/mock/engine", "--panel-outputs"])
    daemon.main()
    observe.assert_called_with(0, 4710, False, engine_socket=Path("/mock/engine"),
                               panel_outputs=True, panel_preamps=False, panel_direct=False)
    monkeypatch.setattr(sys, "argv", sys.argv + ["--panel-preamps"])
    daemon.main()
    observe.assert_called_with(0, 4710, False, engine_socket=Path("/mock/engine"),
                               panel_outputs=True, panel_preamps=True, panel_direct=False)
    monkeypatch.setattr(sys, "argv", sys.argv + ["--panel-direct"])
    daemon.main()
    observe.assert_called_with(0, 4710, False, engine_socket=Path("/mock/engine"),
                               panel_outputs=True, panel_preamps=True, panel_direct=True)
