# SPDX-License-Identifier: GPL-2.0-only
"""Synthetic panel and local sockets. No access to a physical PCM."""
import asyncio
from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from conftest import ENGINE_DIR
import panel_audio as audio
import pipewire_dump
from panel_fixture import CLI, Panel
import panel_readback
import ua_mixer_daemon as daemon

MAP = ENGINE_DIR.parent / "configs/pipewire/tests/twin-mkii-io_map-48k.txt"


@pytest.mark.parametrize("lanes,title", [
    ("1", "bx20st"), ("2", "bx20st"), ("1", "eqpst"), ("2", "eqpst"),
    ("1", "grayst"), ("2", "grayst"), ("4", "bx20"),
    ("1", "pdelay"), ("1", "pdelayl"), ("1", "preflect"),
    ("2", "pdelay"), ("2", "pdelayl"), ("2", "preflect"),
])
def test_insert_connection_rejects_title_on_wrong_live_lanes(monkeypatch, lanes, title):
    monkeypatch.delenv("OA_1176_CONTROL", raising=False)
    monkeypatch.setenv("OA_INSERT_KEY", "live")
    monkeypatch.setenv("OA_LIVE_KEYS", f"1176,{title}")
    monkeypatch.setenv("OA_LIVE_LANES", lanes)
    with ExitStack() as lease, pytest.raises(ValueError, match="invalid live DAW lane setup"):
        audio.insert_connection(7, lease)


@pytest.mark.parametrize("title", [
    "bx20", "bx20st", "reve", "pchannel",
    "pchannelst", "pdelayst", "pdelaylst", "preflectst",
])
@pytest.mark.parametrize("lanes", ["1", "2", "4"])
def test_insert_connection_rejects_offline_titles_before_taking_socket(monkeypatch, title, lanes):
    monkeypatch.delenv("OA_1176_CONTROL", raising=False)
    monkeypatch.setenv("OA_INSERT_KEY", "live")
    monkeypatch.setenv("OA_LIVE_KEYS", f"1176,{title}")
    monkeypatch.setenv("OA_LIVE_LANES", lanes)
    with ExitStack() as lease, pytest.raises(ValueError, match="invalid live DAW"):
        audio.insert_connection(7, lease)


@pytest.mark.parametrize("title", ["bx20", "bx20st", "reve", "eqpst", "grayst", "pdelay", "pdelayl", "preflect"])
def test_insert_connection_rejects_unavailable_static_insert(monkeypatch, title):
    monkeypatch.delenv("OA_1176_CONTROL", raising=False)
    monkeypatch.setenv("OA_INSERT_KEY", title)
    with ExitStack() as lease, pytest.raises(ValueError, match="unknown DAW insert"):
        audio.insert_connection(7, lease)


def test_insert_connection_accepts_four_lane_live_inserts(monkeypatch):
    name = "insert-" + "7" * 24
    monkeypatch.delenv("OA_1176_CONTROL", raising=False)
    monkeypatch.setenv("OA_INSERT_KEY", "live")
    monkeypatch.setenv("OA_LIVE_KEYS", "1176,gray,eqpst,grayst,pdelay,pdelayl,preflect")
    monkeypatch.setenv("OA_LIVE_LANES", "4")
    monkeypatch.setenv("OPEN_APOLLO_LIVE_SESSION", name)
    monkeypatch.setattr(audio.struct, "unpack", Mock(return_value=(123, 0, 0)))
    owner, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with owner, peer, ExitStack() as lease:
        monkeypatch.setenv("OA_INSERT_CONTROL", str(peer.fileno()))
        inherit = Mock(return_value=peer)
        monkeypatch.setattr(audio.socket, "socket", inherit)
        assert audio.insert_connection(7, lease) == (7, peer, name, "live")
        inherit.assert_called_once_with(fileno=peer.fileno())


@pytest.mark.parametrize("private", [False, True])
def test_jack_pretty_names_are_scoped_to_the_stereo_ports(monkeypatch, private):
    metadata = []
    graph = [{"type": ":Metadata", "props": {"metadata.name": "default"}, "metadata": metadata}]

    def add(kind, key, props):
        graph.append({"type": ":" + kind, "id": key, "info": {"props": props}})
        return props

    client = add("Client", 1, {"pipewire.sec.pid": 88})
    source = add("Node", 2, {"node.name": "line", "object.serial": 30, "client.id": 1})
    add("Node", 3, {"node.name": "mon", "object.serial": 31, "client.id": 1})
    for node, prefix, direction in ((2, "capture", "out"), (3, "playback", "in"), (3, "monitor", "out")):
        for channel in ("FL", "FR"):
            add("Port", len(graph), {"node.id": node, "port.name": f"{prefix}_{channel}",
                                     "audio.channel": channel, "port.direction": direction})

    env = {"PIPEWIRE_RUNTIME_DIR": "/isolated"}
    writes = []

    def run(argv, **kwargs):
        assert kwargs["env"] == env and 0 < kwargs["timeout"] <= .2
        if argv == ("pw-dump",):
            return json.dumps(graph)
        writes.append(argv)

    tool = Mock(side_effect=run)
    monkeypatch.setattr(pipewire_dump.subprocess, "check_output", tool)
    names = {"source": "line", "sink": "mon"}
    owner = ({"bridge_pid": 88} if private else
             {"published": {"source": (7, "30", None), "sink": (8, "31", None)}})
    pipewire_dump.label_stereo_ports(env, names, **owner)
    key = "http://jackaudio.org/metadata/pretty-name"
    assert writes == [("pw-metadata", "-n", "default", str(i), key, name, "text/plain")
                      for i, name in enumerate(("Apollo Input 1", "Apollo Input 2",
                                                "Apollo MON L", "Apollo MON R"), 4)]
    metadata.extend({"subject": int(argv[3]), "key": key, "value": argv[5]} for argv in writes)
    writes.clear()
    pipewire_dump.label_stereo_ports(env, names, **owner)
    assert not writes  # Reopening an existing adapter leaves the metadata alone.
    metadata[2]["value"] = "User name"
    pipewire_dump.label_stereo_ports(env, names, **owner)
    assert not writes
    metadata[:] = [metadata[2]]
    source["object.serial"] = 99
    client["pipewire.sec.pid"] = 99
    graph[7]["info"]["props"]["audio.channel"] = "FL"
    pipewire_dump.label_stereo_ports(env, names, **owner)
    assert not writes
    for failure in (FileNotFoundError(), subprocess.TimeoutExpired("pw-dump", .2)):
        tool.side_effect = failure
        pipewire_dump.label_stereo_ports(env, names, **owner)
    assert not writes


def test_desktop_jack_labels_match_ardour(tmp_path, monkeypatch):
    """Identical labels make PipeWire JACK append an unstable node number."""
    monkeypatch.syspath_prepend(str(ENGINE_DIR.parent / "tools"))
    import oa_desktop as desktop

    template = (ENGINE_DIR / "ardour/open_apollo_stereo.lua").read_text()
    assert len(set(desktop.LABELS.values())) == 2
    for kind, prefix in (("source", "capture"), ("sink", "playback")):
        props = desktop.tunnel(tmp_path, kind)[-1]
        name = desktop.LABELS[kind]
        assert f'node.description = "{name}"' in props and f'node.nick = "{name}"' in props
        assert f'"{name}:{prefix}_"' in template


@pytest.mark.parametrize("key", ["sink_inputs", "source_outputs"])
def test_desktop_start_requires_idle_streams(key, monkeypatch):
    monkeypatch.syspath_prepend(str(ENGINE_DIR.parent / "tools"))
    from oa_desktop import Desktop

    state = {"sink_inputs": [], "source_outputs": []}
    state[key].append({"corked": True})
    Desktop.require_idle(state)
    state[key].append({"corked": False, "mute": True})
    with pytest.raises(RuntimeError, match="pause playback"):
        Desktop.require_idle(state)


@pytest.mark.parametrize("kind", ["sink", "source"])
def test_desktop_preflight_uses_local_server_without_changing_devices(tmp_path, monkeypatch, kind):
    monkeypatch.syspath_prepend(str(ENGINE_DIR.parent / "tools"))
    import oa_desktop as desktop

    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr(Path, "is_socket", lambda path: path in
                        (tmp_path / "pulse/native", tmp_path / "pipewire-0"))
    env = {"XDG_RUNTIME_DIR": str(tmp_path), "PULSE_SERVER": "other", "PIPEWIRE_REMOTE": "other"}
    session = desktop.Desktop(env=env)
    headset = dict(name="headset", index=2, mute=False, properties={"object.serial": "8"})
    state = dict(sinks=[], sources=[], sink_inputs=[], source_outputs=[])
    state[kind + "s"].append(headset)
    session.pact = Mock(side_effect=lambda *args: json.dumps(state))
    assert session.preflight() == {(kind, "headset"): headset}
    session.pact.assert_called_once_with("-f", "json", "list")
    assert session.env["PULSE_SERVER"] == "unix:" + str(tmp_path / "pulse/native")
    assert session.env["PIPEWIRE_REMOTE"] == "pipewire-0"
    assert session.env["PIPEWIRE_RUNTIME_DIR"] == str(tmp_path)
    assert env["PULSE_SERVER"] == env["PIPEWIRE_REMOTE"] == "other"
    with pytest.raises(ValueError, match="stereo session"):
        session.__enter__()
    state[kind + "s"].append(dict(headset, index=3))
    with pytest.raises(RuntimeError, match="ambiguous"):
        session.preflight()
    state[kind + "s"][-1]["name"] = desktop.NAMES[kind]
    with pytest.raises(RuntimeError, match="already published"):
        session.preflight()
    assert not session.changed and not session.children


def test_desktop_dump_handles_client_removal_without_ignoring_a_lost_link(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ENGINE_DIR.parent / "tools"))
    import oa_desktop as desktop

    # A three-digit tombstone ends at byte 44 on Ubuntu 24.04.
    removed = '[\n  {\n    "id": 105,\n    "info": null\n  }\n]\n'
    assert len(removed) == 44
    graph = [
        {"id": 0, "type": "PipeWire:Interface:Core"},
        {"id": 105, "type": "PipeWire:Interface:Node", "info": {"props": {"node.name": "a"}}},
        {"id": 2, "type": "PipeWire:Interface:Node", "info": {"props": {"node.name": "b"}}},
        {"id": 3, "type": "PipeWire:Interface:Port", "info": {"props": {"port.name": "out"}}},
        {"id": 4, "type": "PipeWire:Interface:Port", "info": {"props": {"port.name": "in"}}},
        {"id": 5, "type": "PipeWire:Interface:Link", "info": {
            "output-node-id": 105, "output-port-id": 3, "input-node-id": 2, "input-port-id": 4}},
    ]
    notices = removed * 6 + '[{"id":11,"props":null}]\n[{"id":12}]\n'
    session = desktop.Desktop(tmp_path, normal=True)
    for prefix, suffix in (("", ""), (notices, ""), ("", notices), (removed, notices)):
        session.pipewire = Mock(return_value=prefix + json.dumps(graph) + suffix)
        assert list(session.desktop_links()) == [("a:out", "b:in")]
        session.pipewire.assert_called_once_with("pw-dump")
        session.pipewire.return_value = prefix + json.dumps(graph[:-1]) + suffix
        assert list(session.desktop_links()) == []

    for extra in ("", "[]", removed, "broken", '[{"id":4,"info":{}}]',
                  '[{"id":"4","info":null}]', '[{"id":4,"info":null,"other":true}]',
                  '[{"id":1},{"id":2}]', '{"id":3}'):
        with pytest.raises(ValueError):
            desktop.graph_objects(extra)
        if extra and extra != removed:
            with pytest.raises(ValueError):
                desktop.graph_objects(json.dumps(graph) + extra)
    with pytest.raises(ValueError):
        desktop.graph_objects(json.dumps(graph) * 2)


def test_native_links_pin_the_bridge_and_the_published_adapters(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ENGINE_DIR.parent / "tools"))
    import oa_desktop as desktop

    session = desktop.Desktop(tmp_path, normal=True, native=Mock())
    session.bridge_pid = 45
    session.adapters = {"sink": "speaker", "source": "mic"}
    graph = [{"id": 0, "type": ":Client", "info": {"props": {"pipewire.sec.pid": 45}}}]
    for kind, name in session.names.items():
        for props in ({"node.name": name, "object.path": session.adapters[kind]},
                      {"node.name": desktop.TARGETS[kind] + "_45", "client.id": 0}):
            props["object.serial"] = len(graph) + 10
            graph.append({"id": len(graph), "type": ":Node", "info": {"props": props}})
    session.pipewire = lambda *args: json.dumps(graph)
    assert list(session.desktop_links()) == []
    for index, key, value in ((0, "pipewire.sec.pid", 44), (1, "object.path", "other"),
                              (2, "object.serial", 500), (4, "node.name", "oa_monitor_45")):
        with monkeypatch.context() as edit:
            edit.setitem(graph[index]["info"]["props"], key, value)
            with pytest.raises(RuntimeError):
                list(session.desktop_links())

    # A link can still have both ports after it fails. Require all four
    # live connections again immediately before opening the audio gate.
    for kind in session.names:
        src, dst = (1, 2) if kind == "sink" else (4, 3)
        for side in ("FL", "FR"):
            out = len(graph)
            for name in ("out", "in"):
                graph.append({"id": len(graph), "type": ":Port",
                              "info": {"props": {"port.name": name + side}}})
            link = {"state": "active", "output-node-id": src, "output-port-id": out,
                    "input-node-id": dst, "input-port-id": out + 1}
            graph.append({"id": len(graph), "type": ":Link", "info": link})
            session.links.add((graph[src]["info"]["props"]["node.name"] + ":out" + side,
                               graph[dst]["info"]["props"]["node.name"] + ":in" + side))
    session.require_links()
    for state in ("paused", "error", "negotiating"):
        link["state"] = state
        with pytest.raises(RuntimeError, match="lost desktop audio link"):
            session.activate()
        session.native.sendall.assert_not_called()
    link["state"] = "active"
    session.native.recv.return_value = b"A"
    session.activate()
    session.native.sendall.assert_called_once_with(b"A")


@pytest.mark.parametrize("reply", [b"", b"B", b"AA", TimeoutError(), BrokenPipeError()])
def test_native_activation_needs_an_acknowledgement(tmp_path, monkeypatch, reply):
    monkeypatch.syspath_prepend(str(ENGINE_DIR.parent / "tools"))
    import oa_desktop as desktop

    gate = Mock()
    gate.recv.side_effect = [reply]
    session = desktop.Desktop(tmp_path, normal=True, native=gate)
    session.require_links = Mock()
    with pytest.raises(RuntimeError):
        session.activate()
    session.require_links.assert_called_once_with()
    gate.sendall.assert_called_once_with(b"A")


@pytest.mark.parametrize("reply", [b"", ConnectionResetError(), TimeoutError(), b"A"])
def test_native_shutdown_waits_for_eof(tmp_path, monkeypatch, reply):
    from unittest.mock import MagicMock
    monkeypatch.syspath_prepend(str(ENGINE_DIR.parent / "tools"))
    import oa_desktop as desktop

    gate = MagicMock()
    gate.fileno.return_value = 5
    gate.recv.side_effect = [reply]
    session = desktop.Desktop(tmp_path, normal=True, native=gate)
    session.retire_adapters = Mock()
    if isinstance(reply, TimeoutError) or reply == b"A":
        with pytest.raises((TimeoutError, RuntimeError)):
            session.close()
    else:
        session.close()
    # Native route retirement belongs to the owner after the bridge exits.
    session.retire_adapters.assert_not_called()
    gate.shutdown.assert_called_once_with(socket.SHUT_WR)
    gate.__exit__.assert_called_once()


@pytest.mark.parametrize("final", [b"", b"A", b"?"])
def test_native_interrupted_activation_still_needs_shutdown_eof(tmp_path, monkeypatch, final):
    from unittest.mock import MagicMock
    monkeypatch.syspath_prepend(str(ENGINE_DIR.parent / "tools"))
    import oa_desktop as desktop

    gate = MagicMock()
    gate.fileno.return_value = 5
    gate.recv.side_effect = [TimeoutError(), b"A", final]
    session = desktop.Desktop(tmp_path, normal=True, native=gate)
    session.require_links = Mock()
    with pytest.raises(RuntimeError, match="during activation"):
        session.activate()
    if final:
        with pytest.raises(RuntimeError, match="shutdown"):
            session.close()
    else:
        session.close()
    assert gate.recv.call_count == 3
    gate.shutdown.assert_called_once_with(socket.SHUT_WR)


def test_desktop_failed_second_tunnel_never_publishes(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ENGINE_DIR.parent / "tools"))
    import oa_desktop as desktop

    (tmp_path / "ready").touch()
    session = desktop.Desktop(tmp_path, normal=True)
    session.preflight = Mock(return_value={})
    session.publish_adapter = Mock()
    sink, source = Mock(poll=lambda: None), Mock(poll=lambda: 1)
    monkeypatch.setattr(desktop.sp, "Popen", Mock(side_effect=[sink, source]))
    monkeypatch.setattr(desktop.secrets, "token_hex", lambda _: "test")
    ports = [session.names["sink"] + "_bridge_test:input_" + side for side in ("FL", "FR")]
    session.pipewire = Mock(return_value="\n".join(ports))
    with pytest.raises(desktop.DesktopPortsUnavailable, match="source tunnel exited"):
        session.__enter__()
    session.publish_adapter.assert_not_called()
    assert session.children == [sink, source]
    for child in session.children:
        child.terminate.assert_called_once()
        child.wait.assert_called_once()


@pytest.mark.parametrize("matched", [False, True])
def test_desktop_unresponsive_tunnel_is_reaped_before_return(tmp_path, monkeypatch, matched):
    monkeypatch.syspath_prepend(str(ENGINE_DIR.parent / "tools"))
    import oa_desktop as desktop

    (tmp_path / "ready").touch()
    prefix = tmp_path / "runtime"
    server, lib = pipewire_install(prefix, "lib64")
    client = server.with_name("pw-cli")
    client.touch(mode=0o700)
    if matched:
        (lib / "pipewire-0.3/libpipewire-module-pulse-tunnel.so").touch()
    session = desktop.Desktop(tmp_path, env={"PIPEWIRE_REMOTE": "pipewire-0"}, normal=True,
                              pipewire_prefix=prefix)
    session.preflight = Mock(return_value={})
    session.publish_adapter = Mock()
    child = Mock(poll=lambda: None)
    child.wait.side_effect = [desktop.sp.TimeoutExpired("pw-cli", 3), -9]
    launch = Mock(return_value=child)
    monkeypatch.setattr(desktop.sp, "Popen", launch)
    monkeypatch.setattr(desktop.secrets, "token_hex", lambda _: "test")
    monkeypatch.setattr(desktop.time, "monotonic", Mock(side_effect=[0, 9]))
    name = session.names["sink"] + "_bridge_test:input_"
    session.pipewire = Mock(return_value=name + "FL")
    with pytest.raises(desktop.DesktopPortsUnavailable, match=name + "FR") as failure:
        session.__enter__()
    assert name + "FL" not in str(failure.value)
    session.publish_adapter.assert_not_called()
    child.terminate.assert_called_once()
    child.kill.assert_called_once()
    assert child.wait.call_count == 2
    (argv,), kwargs = launch.call_args
    assert session.env == {"PIPEWIRE_REMOTE": "pipewire-0"}
    assert kwargs["env"]["PIPEWIRE_REMOTE"] == "pipewire-0"
    if matched:
        assert client in argv
        assert kwargs["env"]["PIPEWIRE_MODULE_DIR"] == str(lib / "pipewire-0.3")
        assert kwargs["env"]["LD_LIBRARY_PATH"] == str(lib)
        assert kwargs["env"]["SPA_PLUGIN_DIR"] == str(lib / "spa-0.2")
    else:
        assert "pw-cli" in argv and kwargs["env"] == session.env


def desktop_stream(tmp_path, monkeypatch, kind, endpoints=None):
    monkeypatch.syspath_prepend(str(ENGINE_DIR.parent / "tools"))
    import oa_desktop as desktop

    (tmp_path / "ready").touch()
    session = desktop.Desktop(tmp_path, endpoints=endpoints or desktop.DESKTOP_ENDPOINTS)
    session.children = [Mock(poll=lambda: None) for _ in session.names]
    fallback = dict(name="builtin", index=2, mute=True, properties={"object.serial": "8"})
    session.original = {(kind, "builtin"): dict(fallback, mute=False)}
    state = dict(sink_inputs=[], source_outputs=[])
    for index, (direction, name) in enumerate(session.names.items(), 4):
        state[direction + "s"] = [dict(
            name=name, index=index, properties={"object.serial": str(index)}, mute=False,
            description=session.endpoints[direction][2], channel_map="front-left,front-right",
            sample_specification="s32le 2ch 48000Hz", state="RUNNING",
            volume={"front-right": {"value": 41000}, "front-left": {"value": 32000}})]
    state[kind + "s"].append(fallback)
    stream = {kind: fallback["index"], "corked": True}
    streams = state[desktop.STREAMS[kind]]
    streams.append(stream)
    if kind == "source":
        state["sources"].append(dict(name="monitor", index=9, properties={"media.class": "Audio/Sink"}))
        streams.append(dict(source=9, corked=False))
    session.snapshot = Mock(return_value=state)
    defaults = {"get-default-" + k: v for k, v in session.names.items()}
    session.pact = defaults.__getitem__
    return session, state, stream, fallback


def test_desktop_uses_the_backend_endpoint_names(tmp_path, monkeypatch):
    endpoints = {"source": ("unit_line", "capture", "Studio Line"),
                 "sink": ("unit_mon", "playback", "Studio Monitors")}
    session, state, _, _ = desktop_stream(tmp_path, monkeypatch, "sink", endpoints)
    import oa_desktop as desktop

    assert all(node["selected"] for node in session.check().values())
    for kind, (name, target, label) in endpoints.items():
        props = desktop.tunnel(tmp_path, kind, session.endpoints)[-1]
        assert f"target.object = {target}" in props and f"node.name = {name}" in props
        assert f'node.description = "{label}"' in props
    state["sources"][0]["description"] = desktop.LABELS["source"]
    with pytest.raises(RuntimeError, match="missing or changed"):
        session.check()


@pytest.mark.parametrize("row", [None, "abc", ("node", "target"), (None, "target", "Label"),
                                ("bad }", "target", "Label"), ("ok", "target", " "),
                                ("ok", "target", "Duplicate")])
def test_stereo_endpoint_validation(monkeypatch, row):
    monkeypatch.syspath_prepend(str(ENGINE_DIR.parent / "tools"))
    from oa_desktop import Desktop

    with pytest.raises(ValueError):
        Desktop(endpoints={"sink": ("play", "output", "Duplicate"), "source": row})


@pytest.mark.parametrize("kind", ["sink", "source"])
def test_desktop_stream_resumes_elsewhere(tmp_path, monkeypatch, kind):
    """A paused stream can keep its old target even after Apollo becomes the default."""
    session, state, stream, fallback = desktop_stream(tmp_path, monkeypatch, kind)
    import oa_desktop as desktop

    apollo = state[kind + "s"][0]["index"]
    streams = state[desktop.STREAMS[kind]]

    def counts():
        status = session.check()
        assert status[kind]["selected"] and fallback["mute"]
        assert status[kind]["volume"] == [32000, 41000]
        return status[kind]["active"], status[kind]["elsewhere"]

    assert counts() == (0, 0)
    stream["corked"] = False
    assert counts() == (0, 1)
    streams.append({kind: apollo, "corked": False})
    assert counts() == (1, 1)
    stream[kind] = 4294967295  # Unlinked while changing targets.
    assert counts() == (1, 0)
    stream[kind] = apollo
    assert counts() == (2, 0)


@pytest.mark.parametrize("kind", ["sink", "source"])
@pytest.mark.parametrize("case", ["port", "hotplug", "gone", "unmute", "ignored", "lost",
                                  "replacement", "lost-first", "replacement-first", "strict",
                                  "starting"])
def test_desktop_fallback_changes(tmp_path, monkeypatch, kind, case):
    session, state, stream, fallback = desktop_stream(tmp_path, monkeypatch, kind)
    import oa_desktop as desktop

    session.allow_fallback_changes = case != "strict"
    session.changed = [(kind, "builtin")]
    session.check()
    nodes = state[kind + "s"]
    stream["corked"] = False
    if case == "gone":
        nodes.remove(fallback)
        assert session.check()[kind]["elsewhere"] == 0
        return
    if case == "hotplug":
        fallback = dict(fallback, index=12, name="usb", properties={"object.serial": "12"})
        nodes.append(fallback)
    elif case != "unmute":
        fallback["active_port"] = "speakers"
    fallback["mute"] = False
    if case == "lost-first":
        nodes.pop(0)
    if case == "replacement-first":
        nodes[0]["properties"]["object.serial"] = "92"
    if case == "ignored":
        monkeypatch.setattr(desktop, "time", SimpleNamespace(
            monotonic=Mock(side_effect=[0, .1, .3]), sleep=Mock()))
    writes = []

    def pact(command, *args):
        if command.startswith("get-default-"):
            return desktop.NAMES[command.removeprefix("get-default-")]
        writes.append((command, *args))
        if case == "lost":
            nodes.pop(0)
        if case == "replacement":
            nodes[0]["properties"]["object.serial"] = "92"
        stream[kind] = fallback["index"]
        if case != "ignored":
            fallback["mute"] = True

    session.pact = pact
    if case in ("port", "hotplug"):
        assert session.check()[kind]["elsewhere"] == 1
        assert session.check()[kind]["elsewhere"] == 1
    else:
        message = {"lost": "Apollo", "replacement": "Apollo", "ignored": "confirm"}
        with pytest.raises(RuntimeError, match=message.get(case.removesuffix("-first"), "unmuted")):
            session.check(starting=case == "starting")
    assert writes == [(f"set-{kind}-mute", fallback["index"], 1)] * (2 if case == "ignored" else 1)


@pytest.mark.parametrize("phase", ["active", "known", "close", "removal"])
def test_desktop_fallback_usb_pair(tmp_path, monkeypatch, phase):
    """The USB input can appear while confirming the output mute."""
    session, state, _, fallback = desktop_stream(tmp_path, monkeypatch, "source")
    session.allow_fallback_changes = True
    session.check()
    sink = dict(fallback, index=12, name="usb", mute=False, properties={"object.serial": "12"})
    source = dict(sink, index=13, properties={"object.serial": "13"})
    removed = dict(state, sinks=[], sources=[fallback])
    first = removed if phase == "removal" else state
    output = dict(first, sinks=first["sinks"] + [sink])
    input_node = fallback if phase == "known" else source
    others = [n for n in first["sources"] if n is not input_node]
    pair = dict(first, sinks=first["sinks"] + [dict(sink, mute=True)],
                sources=others + [dict(input_node, mute=False)])
    confirmed = dict(pair, sources=others + [dict(input_node, mute=True)])
    snapshots = [output, pair, confirmed]
    if phase == "removal":
        snapshots.insert(0, state)
    if phase == "close":
        snapshots.append(removed)
    session.snapshot = Mock(side_effect=snapshots)
    session.pact = Mock()
    session.restore_defaults = Mock()
    if phase == "known":
        with pytest.raises(RuntimeError, match="unmuted"):
            session.check()
    elif phase == "active":
        session.check()
    else:
        session.close()
    assert [c.args for c in session.pact.call_args_list if c.args[0].startswith("set-")] == [
        ("set-sink-mute", 12, 1), ("set-source-mute", input_node["index"], 1)]
    assert session.snapshot.call_count == len(snapshots)


@pytest.mark.parametrize("selection", ["ours", "user", "replacement", "missing", "missing-user"])
def test_desktop_restore_defaults(tmp_path, monkeypatch, selection):
    monkeypatch.syspath_prepend(str(ENGINE_DIR.parent / "tools"))
    import oa_desktop as desktop

    session = desktop.Desktop(tmp_path)
    session.published = {"sink": (4, "11", None), "source": (5, "12", None)}
    present = session.published.copy()
    sink, source = ("default.configured.audio." + k for k in ("sink", "source"))
    session.previous = {sink: "usb"}
    current = {sink: desktop.NAMES["sink"], source: desktop.NAMES["source"]}
    if selection in ("user", "missing-user"):
        current[sink] = "headphones"
    if selection == "replacement":
        present["sink"] = (4, "21", None)
    if selection in ("missing", "missing-user"):
        del present["sink"]
    monkeypatch.setattr(desktop, "defaults", lambda env: current)
    write = Mock()
    monkeypatch.setattr(desktop.sp, "run", write)
    session.restore_defaults(present)
    commands = [c.args[0] for c in write.call_args_list]
    prefix = ["pw-metadata", "-n", "default"]
    expected = [prefix + ["-d", "0", source]]
    if selection in ("ours", "missing"):
        expected.insert(0, prefix + ["0", sink, json.dumps({"name": "usb"}), "Spa:String:JSON"])
    assert commands == expected


@pytest.mark.parametrize("remember", [False, True])
@pytest.mark.parametrize("case", ["paused", "active", "orphan", "volume-key", "port",
                                  "muted-port", "hotplug", "replaced", "level", "late-loss",
                                  "late-playback", "unlinked", "missing", "detached",
                                  "detached-pending", "late-port", "late-ignored", "port-back"])
def test_desktop_fallback_mute(tmp_path, monkeypatch, case, remember):
    """A stream waiting for a replacement target can appear corked."""
    monkeypatch.syspath_prepend(str(ENGINE_DIR.parent / "tools"))
    import oa_desktop as desktop

    def node(name, serial, muted):
        return dict(index=serial, properties={"object.serial": str(serial)}, name=name,
                    volume={}, mute=muted)

    session = desktop.Desktop(tmp_path)
    if case != "orphan":
        (tmp_path / "ready").touch()
    session.children = [Mock(poll=lambda: None), Mock(poll=lambda: None)]
    key = ("sink", "builtin")
    session.original = {key: node("builtin", 7, False)}
    session.changed = [key]
    session.previous = {}
    fallback = node("builtin", 7, case not in ("volume-key", "port"))
    if case in ("port", "muted-port"):
        fallback["active_port"] = "speakers"
    if case == "replaced":
        fallback["properties"]["object.serial"] = "34"
    if case == "level":
        fallback["volume"] = {"front-left": {"value": 48000}}
    sink, source = [node(name, i, False) for i, name in enumerate(desktop.NAMES.values(), 8)]
    session.published = {"sink": desktop.identity(sink), "source": desktop.identity(source)}
    session.keep_defaults = remember
    session.detached = case.startswith("detached")
    stream = dict(index=12, sink=4294967295 if case == "orphan" else 8, corked=case != "active")
    target = 4294967295 if case in ("orphan", "unlinked") else 7
    state = dict(sinks=[fallback], sources=[], sink_inputs=[dict(stream, sink=target)], source_outputs=[])
    before = dict(state, sinks=[fallback, sink], sources=[source], sink_inputs=[stream])
    if case in ("orphan", "detached"):
        before = state
    if case == "missing":
        before = dict(state, sources=[source])
    if case == "hotplug":
        before["sinks"].append(node("new", 17, False))
    during = dict(before, sink_inputs=[dict(stream, corked=False)]) if case == "late-playback" else before
    if case == "port-back":
        during = dict(before, sinks=[dict(fallback, active_port="speakers"), sink])
    snapshots = [before, during, state]
    if case in ("volume-key", "port", "hotplug"):
        snapshots.insert(1, before)
    if case in ("late-port", "late-ignored"):
        state["sinks"] = [dict(fallback, active_port="speakers", mute=False)]
        snapshots.append(state)
    if case == "late-ignored":
        monkeypatch.setattr(desktop, "time", SimpleNamespace(
            monotonic=Mock(side_effect=[0, 0, 0, .1, 2.1]), sleep=Mock()))
    session.snapshot = Mock(side_effect=snapshots)

    def pact(command, index, mute):
        if case != "late-ignored":
            for entry in before["sinks"] + state["sinks"]:
                if entry["index"] == index:
                    entry["mute"] = bool(mute)

    session.pact = Mock(side_effect=pact)
    if case == "late-loss":
        session.children[0].terminate.side_effect = (tmp_path / "ready").unlink
    if case in ("volume-key", "port", "hotplug"):
        def verify_muted():
            session.pact.assert_called_once_with("set-sink-mute", 17 if case == "hotplug" else 7, 1)
        session.children[0].terminate.side_effect = verify_muted
    monkeypatch.setattr(desktop, "defaults", lambda env: {})
    session.restore_defaults = Mock(wraps=session.restore_defaults)
    if case == "late-ignored":
        with pytest.raises(RuntimeError, match="confirm"):
            session.close()
    else:
        session.close(clean=case != "volume-key")
    if not remember or case in ("orphan", "missing", "volume-key", "port", "hotplug"):
        session.restore_defaults.assert_called_once()
    else:
        session.restore_defaults.assert_not_called()
    if case == "paused":
        session.pact.assert_called_once_with("set-sink-mute", 7, 0)
    elif case in ("late-port", "late-ignored"):
        assert [c.args for c in session.pact.call_args_list] == [
            ("set-sink-mute", 7, 1)] * (2 if case == "late-ignored" else 1)
        assert session.snapshot.call_count == 4
    elif case in ("volume-key", "port", "hotplug"):
        verify_muted()
    else:
        session.pact.assert_not_called()
    for child in session.children:
        child.terminate.assert_called_once()
    assert session.left_muted == (case != "paused")


@pytest.mark.parametrize("case", ["paused", "resumed", "replaced", "gone", "timeout", "elsewhere",
                                  "ambiguous", "unknown", "different-sink", "already-active",
                                  "late", "replacement-after-link", "replacement-between-restores"])
def test_desktop_paused_sink_handoff(tmp_path, monkeypatch, case):
    """The retiring sink can disappear before policy relinks its paused player."""
    session, state, stream, fallback = desktop_stream(tmp_path, monkeypatch, "sink")
    import oa_desktop as desktop

    session.check()
    session.keep_defaults = True
    session.changed = list(session.original)
    session.original["sink", "builtin"]["volume"] = fallback["volume"] = {}
    if case != "elsewhere":
        stream["sink"] = session.published["sink"][0]
    stream.update(index=12, properties={} if case == "unknown" else {"object.serial": "32"})
    if case == "already-active":
        stream["corked"] = False
    unlinked = dict(state, sinks=[fallback], sources=[], sink_inputs=[dict(stream, sink=4294967295, corked=True)])
    linked = dict(stream, sink=fallback["index"], corked=case != "resumed")
    if case == "replaced":
        linked["properties"] = {"object.serial": "33"}
    after = dict(unlinked, sink_inputs=[] if case == "gone" else [linked])
    if case == "ambiguous":
        after["sink_inputs"].append(dict(linked, index=13))
    if case == "different-sink":
        linked["sink"] = 9
        after["sinks"] = [fallback, dict(fallback, index=9, name="usb", properties={"object.serial": "9"})]
    snapshots = [state, unlinked, after]
    if case.startswith("replacement-"):
        snapshots.append(dict(after, sink_inputs=[dict(linked, properties={"object.serial": "33"})]))
        if case == "replacement-after-link":
            unlinked["sources"] = after["sources"] = state["sources"]
        else:
            mic = dict(fallback, index=8, name="mic", properties={"object.serial": "8"})
            session.original["source", "mic"] = dict(mic, mute=False)
            session.changed.insert(0, ("source", "mic"))
            for snapshot in snapshots:
                snapshot["sources"] = snapshot["sources"] + [mic]
    times = [0, 0, 2 if case == "timeout" else .1, 2.04 if case == "late" else .15, .2, .25]
    clock = SimpleNamespace(monotonic=Mock(side_effect=times), sleep=Mock())
    monkeypatch.setattr(desktop, "time", clock)
    session.snapshot = Mock(side_effect=snapshots)
    session.pact = Mock()
    session.close()
    if case == "paused":
        session.pact.assert_called_once_with("set-sink-mute", fallback["index"], 0)
    elif case == "replacement-between-restores":
        session.pact.assert_called_once_with("set-source-mute", mic["index"], 0)
    else:
        session.pact.assert_not_called()
    waited = case not in ("timeout", "elsewhere", "unknown", "already-active")
    assert session.snapshot.call_count == (len(snapshots) if waited else 2)
    assert session.left_muted == (case != "paused")


@pytest.mark.parametrize("fault", ["duplicate", "timeout"])
def test_desktop_fallback_fault_still_guards_removal(tmp_path, monkeypatch, fault):
    session, state, _, fallback = desktop_stream(tmp_path, monkeypatch, "source")
    import oa_desktop as desktop

    session.allow_fallback_changes = True
    session.check()
    session.restore_defaults = Mock()
    session.pact = Mock()
    before = dict(state, sources=state["sources"] + [
        dict(fallback, index=12, mute=False, name="builtin" if fault == "duplicate" else "usb",
             properties={"object.serial": "12"})])
    late = dict(fallback, index=13, mute=False, properties={"object.serial": "13"})
    after = dict(state, sources=[], sinks=[late])
    confirmed = dict(after, sinks=[dict(late, mute=True)])
    if fault == "duplicate":
        fallback["mute"] = False
        session.snapshot = Mock(return_value=before)
        with pytest.raises(RuntimeError, match="ambiguous"):
            session.check()
        assert [c.args for c in session.pact.call_args_list] == [
            ("set-source-mute", 2, 1), ("set-source-mute", 12, 1)]
        session.pact.reset_mock()
        session.snapshot = Mock(side_effect=[before, after, confirmed])
    else:
        monkeypatch.setattr(desktop, "time", SimpleNamespace(
            monotonic=Mock(side_effect=[0, .1, .3, 1, 1.1]), sleep=Mock()))
        session.snapshot = Mock(side_effect=[before, before, after, confirmed])

    def before_termination():
        assert [c.args for c in session.pact.call_args_list] == [
            ("set-source-mute", 2 if fault == "duplicate" else 12, 1), ("set-source-mute", 12, 1)]

    session.children[0].terminate.side_effect = before_termination
    with pytest.raises(RuntimeError, match="ambiguous" if fault == "duplicate" else "confirm"):
        session.close()
    session.pact.assert_called_with("set-sink-mute", 13, 1)
    assert session.snapshot.call_count == (3 if fault == "duplicate" else 4)
    if fault == "timeout":
        session.restore_defaults.assert_called_once_with(session.published)


@pytest.mark.parametrize("changed", [True, False])
def test_desktop_failed_close_tracks_unconfirmed_mutes(tmp_path, monkeypatch, changed):
    monkeypatch.syspath_prepend(str(ENGINE_DIR.parent / "tools"))
    import oa_desktop as desktop

    session = desktop.Desktop(tmp_path)
    if changed:
        session.changed.append(("sink", "builtin"))
    child = Mock()
    session.children = [child]
    session.snapshot = Mock(side_effect=subprocess.TimeoutExpired("pactl", 2))
    with pytest.raises(subprocess.TimeoutExpired):
        session.close()
    assert session.left_muted == changed
    child.terminate.assert_called_once()
    child.wait.assert_called_once_with(3)


@pytest.mark.parametrize("case", ["idle", "paused", "hotplug", "recording", "timeout"])
def test_desktop_start_rollback(tmp_path, monkeypatch, case):
    """The first tunnel can succeed before the second fails to launch."""
    monkeypatch.syspath_prepend(str(ENGINE_DIR.parent / "tools"))
    import oa_desktop as desktop

    folder = tmp_path / "private"
    folder.mkdir()
    (folder / "ready").touch()
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    monkeypatch.setattr(Path, "is_socket", lambda path: True)
    monkeypatch.setattr(desktop, "defaults", lambda env: {})
    session = desktop.Desktop(folder, env={"XDG_RUNTIME_DIR": str(tmp_path)})
    builtin = dict(name="builtin", index=2, mute=False, volume={}, properties={"object.serial": "8"})
    mic = dict(builtin, name="mic", index=3, mute=True, properties={"object.serial": "9"})
    initial = dict(sinks=[builtin], sources=[mic], sink_inputs=[], source_outputs=[])
    muted = dict(initial, sinks=[dict(builtin, mute=True)])
    sink = dict(builtin, name=desktop.NAMES["sink"], index=4, properties={"object.serial": "10"},
                description=desktop.LABELS["sink"], channel_map="front-left,front-right",
                sample_specification="s32le 2ch 48000Hz", state="IDLE",
                volume={"front-left": {"value": 65536}, "front-right": {"value": 65536}})
    published = dict(muted, sinks=muted["sinks"] + [sink])
    if case == "paused":
        published["sink_inputs"] = [dict(sink=4, corked=True)]
    if case == "hotplug":
        muted["sinks"].append(dict(builtin, name="usb", index=5, properties={"object.serial": "11"}))
    if case == "recording":
        muted["source_outputs"] = [dict(source=3, corked=False)]
    session.snapshot = Mock(side_effect=[initial, muted, published, published, muted])
    session.pact = Mock()
    child = Mock(poll=lambda: None)
    launch = Mock(side_effect=[child, OSError("second tunnel")])
    monkeypatch.setattr(desktop.sp, "Popen", launch)
    if case == "timeout":
        session.pact.side_effect = [subprocess.TimeoutExpired("pactl", 2), None]
        session.snapshot.side_effect = [initial, muted, muted]
        with pytest.raises(subprocess.TimeoutExpired):
            session.__enter__()
        launch.assert_not_called()
    elif case in ("hotplug", "recording"):
        session.snapshot.side_effect = [initial, muted, muted, muted]
        with pytest.raises(RuntimeError, match="unexpected audio device|stop recording"):
            session.__enter__()
        launch.assert_not_called()
    else:
        with pytest.raises(OSError, match="second tunnel"):
            session.__enter__()
        child.terminate.assert_called_once()
    writes = [c.args for c in session.pact.call_args_list if c.args[0].startswith("set-")]
    assert session.left_muted == (case == "paused")
    expected = [("set-sink-mute", 2, 1)]
    if case != "paused":
        expected.append(("set-sink-mute", 2, 0))
    assert writes == expected


def state():
    panel = Panel()
    panel.state = (0, True)
    return panel.poll()[0]


@pytest.mark.parametrize("key,value", [
    ("monitor_mute", False), ("monitor_level_raw", 1), ("altmon_selection", 1),
    ("direct_monitor", "unknown"), ("direct_monitor", "on"), ("direct_monitor", "changing"),
    ("monitor_mono", True), ("monitor_dim", True), ("talkback_active", True),
    ("preamp_0_hiz", True), ("preamp_1_link", True), ("preamp_0_link", True),
    ("preamp_0_micline", False), ("preamp_1_micline", False),
    ("preamp_0_48v", True), ("preamp_1_48v", True),
])
def test_bad_initial_panel(key, value):
    with pytest.raises(ValueError):
        audio.validate_panel({**state(), key: value}, initial=True)


def test_direct_only_during_h5():
    for value in ("on", "input1", "input2", "changing"):
        sample = dict(state(), direct_monitor=value)
        with pytest.raises(ValueError):
            audio.validate_panel(sample)
        with pytest.raises(ValueError):
            audio.validate_panel(sample, initial=True, h5=True)
        audio.validate_panel(sample, h5=True)
    with pytest.raises(ValueError):
        audio.validate_panel(dict(sample, monitor_mute=False), h5=True)


@pytest.mark.parametrize("owner", ["desktop", "h5"])
def test_desktop_pipe_lifetime(owner):
    r, w = os.pipe()
    with os.fdopen(r) as reader:
        with os.fdopen(w, "wb", buffering=0) as writer:
            audio.check_owner(owner, reader.fileno())
            writer.write(b"x")
            with pytest.raises(ValueError):
                audio.check_owner(owner, reader.fileno())
            assert os.read(r, 1) == b"x"
        with pytest.raises(ValueError):
            audio.check_owner(owner, reader.fileno())


def test_running_panel():
    sample = dict(state(), monitor_mute=False, monitor_level_raw=148)
    audio.validate_panel(sample)
    with pytest.raises(ValueError):
        audio.validate_panel(dict(sample, monitor_level_raw=149))


def test_desktop_follows_the_panel_without_granting_extra_writes(tmp_path):
    from panel_control import PanelControls, capabilities

    controls = PanelControls(Mock(), tmp_path / "observer")
    base = state()
    # A user can turn MON while muted, unmute there and use the whole knob.
    for level, mute in ((1, True), (42, True), (42, False), (149, False), (192, True)):
        live = dict(base, monitor_level_raw=level, monitor_mute=mute)
        audio.validate_panel(live, controls=controls, desktop=True)
        with pytest.raises(ValueError):
            audio.validate_panel(live, initial=True, controls=controls, desktop=True)
    for key, value in (("preamp_0_micline", False), ("preamp_1_48v", True),
                       ("preamp_0_hiz", True), ("altmon_selection", 1),
                       ("talkback_active", True), ("preamp_1_link", True)):
        changed = dict(base, **{key: value})
        audio.validate_panel(changed, controls=controls, desktop=True)
        assert not capabilities(changed, False)
        for kwargs in ({"initial": True, "desktop": True}, {"h5": True}, {}):
            with pytest.raises(ValueError):
                audio.validate_panel(changed, controls=controls, **kwargs)
    for change in ({"direct_monitor": "unknown"}, {"direct_monitor": "input2"},
                   {"monitor_level_raw": 193}, {"monitor_level_raw": -1}):
        with pytest.raises(ValueError):
            audio.validate_panel(dict(base, **change), controls=controls, desktop=True)
    controls.invalid = True
    with pytest.raises(ValueError, match="unconfirmed"):
        audio.validate_panel(base, controls=controls, desktop=True)


def test_unity_desktop_preserves_physical_panel_at_startup(tmp_path):
    from panel_control import PanelControls

    observer = daemon.PanelObserver(Panel(), 0, tmp_path)
    controls = PanelControls(observer, tmp_path / "observer", desktop=True, desktop3=True)
    settings = dict(state(), monitor_level_raw=192, hp1_level_raw=192, monitor_mute=False,
                    monitor_dim=True, monitor_mono=True, front_panel_focus="headphone",
                    altmon_selection=1, talkback_active=True, preamp_0_micline=False,
                    preamp_0_48v=True, preamp_0_hiz=True, preamp_1_link=True)
    params = dict(controls=controls, desktop=True)
    audio.validate_panel(settings, initial=True, **params)
    audio.validate_panel(settings, initial=False, **params)
    for change in ({"direct_monitor": "unknown"}, {"direct_monitor": "input2"},
                   {"direct_monitor": "changing"}, {"monitor_level_raw": 193}, {"hp1_level_raw": -1}):
        with pytest.raises(ValueError):
            audio.validate_panel(dict(settings, **change), initial=True, **params)
    changing = dict(settings, direct_monitor="changing")
    with pytest.raises(ValueError, match="direct monitoring"):
        audio.validate_panel(changing, **params)
    controls.busy = True
    controls.target = dict(settings, direct_monitor="input2")
    audio.validate_panel(changing, **params)
    controls.invalid = True
    with pytest.raises(ValueError, match="unconfirmed"):
        audio.validate_panel(changing, **params)


def test_device_checks(tmp_path, monkeypatch):
    proc = tmp_path / "card5"
    proc.mkdir()
    (tmp_path / "MkII").symlink_to(proc)
    (proc / "id").write_text("MkII")
    (proc / "io_map").write_text(MAP.read_text())
    (tmp_path / "mkii_duplex").write_text("Y")
    flag = tmp_path / "mkii_monitor_test"
    flag.write_text("N")
    monkeypatch.setattr(panel_readback, "PARAMETER", tmp_path / "mkii_test_bdf")
    monkeypatch.setattr(panel_readback, "ASOUND", tmp_path)
    monkeypatch.setattr(os, "geteuid", lambda: 1000)
    source = SimpleNamespace(binding=lambda: 1, identity=1, path=proc / "mixer_state",
                             last=time.monotonic())
    observer = SimpleNamespace(last_panel=state(), source=source)
    (tmp_path / "pcm_live_start").write_text("Y")
    calls = []
    monkeypatch.setattr(audio, "require_access", lambda *args: calls.append(args))
    config = audio.device_config(observer, 5)
    assert config.count('card "MkII" device 0') == 2 and calls == [(5, proc)]
    source.last -= 2
    with pytest.raises(ValueError, match="stale panel"):
        audio.device_config(observer, 5)
    source.last = time.monotonic()
    (tmp_path / "pcm_live_start").write_text("N")
    with pytest.raises(ValueError, match="pcm_live_start"):
        audio.device_config(observer, 5)
    (tmp_path / "pcm_live_start").write_text("Y")
    flag.write_text("Y")
    assert audio.device_config(observer, 5, True) == config
    with pytest.raises(ValueError, match="monitor_test"):
        audio.device_config(observer, 5)
    flag.write_text("N")
    modes = tmp_path / "mkii_controls"
    legacy = SimpleNamespace(desktop3=False)
    normal = SimpleNamespace(desktop3=True, bench=False)
    options = {name: tmp_path / ("mkii_" + name) for name in ("source_switch", "mic_controls", "mic_gain")}
    for option in options.values():
        option.write_text("Y\n")
    modes.write_text("1")
    assert audio.device_config(observer, 5) == config
    assert audio.device_config(observer, 5, controls=legacy) == config
    with pytest.raises(ValueError, match="mkii_controls"):
        audio.device_config(observer, 5, controls=normal)
    with pytest.raises(ValueError, match="mkii_controls"):
        audio.device_config(observer, 5, True)
    with pytest.raises(ValueError, match="mkii_controls"):
        audio.device_config(observer, 5, True, legacy)
    modes.write_text("2")
    with pytest.raises(ValueError, match="mkii_controls"):
        audio.device_config(observer, 5)
    with pytest.raises(ValueError, match="mkii_controls"):
        audio.device_config(observer, 5, controls=legacy)
    assert audio.device_config(observer, 5, True, legacy) == config
    assert not any(hasattr(legacy, name) for name in options)
    with pytest.raises(ValueError, match="mkii_controls"):
        audio.device_config(observer, 5, controls=normal)
    modes.write_text("3")
    observer.last_panel.update(monitor_level_raw=192, monitor_mute=False, monitor_dim=True)
    normal.insert_key = "live"
    direct = tmp_path / "mkii_live_direct"
    for flag in (None, b"N", b"Y Y", b"Y\nN", b"Y", b"Y\n"):
        if flag is not None:
            direct.write_bytes(flag)
        assert audio.device_config(observer, 5, controls=normal) == config
        assert normal.live_direct is (flag in (b"Y", b"Y\n"))
    normal.insert_key = "1176"
    assert audio.device_config(observer, 5, controls=normal) == config
    assert not normal.live_direct
    normal.insert_key = None
    for option in options.values():
        option.unlink()
    for name, option in options.items():
        for flag in (b"Y\n", b"N\n", b"y", b"1", b"Y Y", b" Y", b"Y\nN", b"\xff", b"Y"):
            option.write_bytes(flag)
            assert audio.device_config(observer, 5, controls=normal) == config
            assert getattr(normal, name) is (flag in (b"Y", b"Y\n"))
            assert not any(getattr(normal, other) for other in options if other != name)
        option.unlink()
    for option in options.values():
        option.write_bytes(b"Y")
    assert audio.device_config(observer, 5, controls=normal) == config
    assert all(getattr(normal, name) for name in options)
    options["mic_gain"].write_bytes(b"N")
    options["preamp_edits"] = tmp_path / "mkii_preamp_edits"
    options["preamp_edits"].write_bytes(b"Y")
    clock = proc / "clock"
    native = b"rate acks to the DSPs (rate_ack_real=1): 1, last 48000 Hz\n"
    converted = native.replace(b": 1,", b": 2,")
    for data in (None, b"", native, converted, native + converted, native + native,
                 native.replace(b"48000", b"44100"), native.replace(b"real=1", b"real=0")):
        if data is not None:
            clock.write_bytes(data)
        assert audio.device_config(observer, 5, controls=normal) == config
        assert normal.preamp_edits and not normal.mic_gain
        assert normal.source_switch == normal.mic_controls == (data == native)
    clock.write_bytes(native)
    observer.last_panel["relay_preamp_focus"] = True
    assert audio.device_config(observer, 5, controls=normal) == config
    assert normal.source_switch and normal.mic_controls
    for name, option in options.items():
        original = option.read_bytes()
        for bad in (b"", b"Y\nN", b"Y\n\n"):
            option.write_bytes(bad)
            assert audio.device_config(observer, 5, controls=normal) == config
            assert not normal.source_switch and not normal.mic_controls
        option.unlink()
        assert audio.device_config(observer, 5, controls=normal) == config
        assert not normal.source_switch and not normal.mic_controls
        option.mkdir()  # Present but unreadable, not an earlier driver.
        assert audio.device_config(observer, 5, controls=normal) == config
        assert not normal.source_switch and not normal.mic_controls
        option.rmdir()
        option.write_bytes(original)
    del observer.last_panel["relay_preamp_focus"]
    observer.last_panel["relay_parked_pair"] = True
    assert audio.device_config(observer, 5, controls=normal) == config
    assert normal.source_switch and normal.mic_controls
    options["source_switch"].write_bytes(b"N")
    assert audio.device_config(observer, 5, controls=normal) == config
    assert not normal.source_switch and not normal.mic_controls
    options["source_switch"].write_bytes(b"Y")
    del observer.last_panel["relay_parked_pair"]
    options["mic_gain"].write_bytes(b"Y")
    assert audio.device_config(observer, 5, controls=normal) == config
    assert normal.preamp_edits and not normal.source_switch and not normal.mic_controls
    for option in options.values():
        option.unlink()
    assert audio.device_config(observer, 5, controls=normal) == config
    assert not any(getattr(normal, name) for name in options)
    for controls in (None, legacy):
        with pytest.raises(ValueError, match="mkii_controls"):
            audio.device_config(observer, 5, controls=controls)
    observer.last_panel = state()
    modes.write_text("0")
    (proc / "io_map").write_text(MAP.read_text().replace("48000", "44100"))
    with pytest.raises(ValueError, match="channel map"):
        audio.device_config(observer, 5)
    for original, wrong in (("0x0902  MON R", "0x0901  MON L"),
                            ("MIC/LINE/HIZ 2", "MIC/LINE/HIZ 1"),
                            ("  ch  0  slot  0", "  ch  0  slot  1")):
        (proc / "io_map").write_text(MAP.read_text().replace(original, wrong))
        with pytest.raises(ValueError, match="stereo channel"):
            audio.device_config(observer, 5)
    source.path = tmp_path / "card6/mixer_state"
    with pytest.raises(ValueError, match="wrong panel"):
        audio.device_config(observer, 5)
    source.identity = 2
    with pytest.raises(ValueError, match="changed"):
        audio.device_config(observer, 5)


@pytest.mark.parametrize("card_id", ["", "0", "Apollo\n", 'MkII" }', "hw:1", "../x"])
def test_card_name(card_id):
    with pytest.raises(ValueError):
        audio.alsa_config(card_id)


def test_audio_requires_own_mode(monkeypatch):
    def unexpected(*args):
        pytest.fail("launched a session for invalid arguments")
    monkeypatch.setattr(daemon, "observe_panel", unexpected)
    for extra in (["--observe-panel", "1"], ["--no-hardware"], ["--host", "192.0.2.1"]):
        monkeypatch.setattr(sys, "argv", ["daemon", "--stereo-session", "3", *extra])
        with pytest.raises(SystemExit) as exc:
            daemon.main()
        assert exc.value.code == 2


def graph_snapshot(names, version="1.4.9"):
    core = {"type": "PipeWire:Interface:Core", "info": {"version": version}}
    return json.dumps([core] + [{"type": "PipeWire:Interface:Node",
                                "info": {"props": {"node.name": name, "node.async": flag}}}
                               for name, flag in names])


@pytest.mark.parametrize("version", ["1.0.5", "1.4.8", "", "1.4"])
def test_private_runtime_checks_core_version(version):
    with pytest.raises(ValueError, match="PipeWire 1.4.9"):
        audio.require_async_endpoints(graph_snapshot([("oa_monitor", True), ("oa_line", True)],
                                                    version))


@pytest.mark.parametrize("names", [
    [("oa_monitor", True)], [("oa_monitor", True), ("oa_line", False)],
    [("oa_monitor", False), ("oa_line", True)],
    [("oa_monitor", True), ("oa_monitor", True), ("oa_line", True)],
])
def test_synchronous_or_missing_endpoint_rejected(names):
    with pytest.raises(ValueError, match="asynchronous"):
        audio.require_async_endpoints(graph_snapshot(names))


def test_private_pipewire_requires_stereo_session(tmp_path, monkeypatch):
    observe = Mock()
    monkeypatch.setattr(daemon, "observe_panel", observe)
    argv = ["daemon", "--stereo-pipewire-prefix", str(tmp_path)]
    for mode in ([], ["--no-hardware"], ["--observe-panel", "3"]):
        monkeypatch.setattr(sys, "argv", argv + mode)
        with pytest.raises(SystemExit) as exc:
            daemon.main()
        assert exc.value.code == 2
    observe.assert_not_called()
    monkeypatch.setattr(sys, "argv", argv + ["--stereo-session", "3", "--port", "4820"])
    daemon.main()
    observe.assert_called_once_with(3, 4820, True, tmp_path, "terminal", None,
                                    bench_inputs=False, desktop_controls=False, desktop_unity=False)


def test_relay_owner_requires_explicit_h5_selection(tmp_path, monkeypatch):
    observe = Mock()
    monkeypatch.setattr(daemon, "observe_panel", observe)
    argv = ["daemon", "--stereo-session", "3", "--port", "4820", "--bench-inputs"]
    control = ["--monitor-socket", str(tmp_path / "panel.sock")]
    for mode in ([], control, [*control, "--stereo-owner", "desktop"], ["--stereo-owner", "h5"]):
        monkeypatch.setattr(sys, "argv", argv + mode)
        with pytest.raises(SystemExit) as exc:
            daemon.main()
        assert exc.value.code == 2
    observe.assert_not_called()
    monkeypatch.setattr(sys, "argv", argv + control + ["--stereo-owner", "h5"])
    daemon.main()
    observe.assert_called_once_with(3, 4820, True, None, "h5", tmp_path / "panel.sock",
                                    bench_inputs=True, desktop_controls=False, desktop_unity=False)


def test_desktop_controls_require_desktop_owner_and_socket(tmp_path, monkeypatch):
    observe = Mock()
    monkeypatch.setattr(daemon, "observe_panel", observe)
    argv = ["daemon", "--stereo-session", "3", "--port", "4820", "--desktop-controls"]
    control = ["--monitor-socket", str(tmp_path / "panel.sock")]
    for mode in ([], control, [*control, "--stereo-owner", "h5"], ["--stereo-owner", "desktop"]):
        monkeypatch.setattr(sys, "argv", argv + mode)
        with pytest.raises(SystemExit) as exc:
            daemon.main()
        assert exc.value.code == 2
    observe.assert_not_called()
    monkeypatch.setattr(sys, "argv", argv + control + ["--stereo-owner", "desktop"])
    daemon.main()
    observe.assert_called_once_with(3, 4820, True, None, "desktop", tmp_path / "panel.sock",
                                    bench_inputs=False, desktop_controls=True, desktop_unity=False)


def test_unity_requires_managed_desktop(tmp_path, monkeypatch):
    observe = Mock()
    monkeypatch.setattr(daemon, "observe_panel", observe)
    argv = ["daemon", "--stereo-session", "3", "--port", "4820", "--desktop-unity",
            "--monitor-socket", str(tmp_path / "panel.sock")]
    for mode in ([], ["--stereo-owner", "desktop"], ["--stereo-owner", "h5", "--desktop-controls"]):
        monkeypatch.setattr(sys, "argv", argv + mode)
        with pytest.raises(SystemExit) as exc:
            daemon.main()
        assert exc.value.code == 2
    observe.assert_not_called()
    monkeypatch.setattr(sys, "argv", argv + ["--stereo-owner", "desktop", "--desktop-controls"])
    daemon.main()
    observe.assert_called_once_with(3, 4820, True, None, "desktop", tmp_path / "panel.sock",
                                    bench_inputs=False, desktop_controls=True, desktop_unity=True)


@pytest.mark.skipif(os.geteuid() == 0, reason="session requires a desktop user")
@pytest.mark.parametrize("unity", [False, True])
def test_managed_playback_follows_requested_profile(tmp_path, monkeypatch, unity):
    from contextlib import nullcontext
    import panel_alsa

    source = Panel()
    source.state = (192, False) if unity else (0, True)
    source.last = time.monotonic()
    observer = daemon.PanelObserver(source, 0, tmp_path)
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(audio, "check_owner", Mock())
    monkeypatch.setattr(audio, "device_config", lambda *args: "simulated")
    monkeypatch.setattr(panel_alsa, "control", lambda *args: nullcontext(source.write))
    serve = AsyncMock()
    monkeypatch.setattr(audio, "serve", serve)
    asyncio.run(daemon._run_panel_observer(observer, 3, owner="desktop",
                                          monitor_socket=runtime / "monitor.sock",
                                          desktop_controls=True, desktop_unity=unity))
    serve.assert_awaited_once()
    assert serve.await_args.kwargs["unity"] is unity


def pipewire_install(root, libdir):
    binary = root / "bin/pipewire"
    binary.parent.mkdir(exist_ok=True, parents=True)
    binary.touch(mode=0o700)
    lib = root / libdir
    for part in ("libpipewire-0.3.so.0", "pipewire-0.3/libpipewire-module-protocol-native.so",
                 "spa-0.2/support/libspa-support.so"):
        (lib / part).parent.mkdir(exist_ok=True, parents=True)
        (lib / part).touch()
    return binary, lib


def test_private_pipewire_refuses_incomplete_or_ambiguous_install(tmp_path):
    with pytest.raises(ValueError, match="absolute"):
        audio.graph_environment(Path("."), {})
    with pytest.raises(ValueError, match="executable"):
        audio.graph_environment(tmp_path, {})
    _, lib = pipewire_install(tmp_path, "lib")
    (lib / "spa-0.2/support/libspa-support.so").unlink()
    with pytest.raises(ValueError, match="modules or SPA"):
        audio.graph_environment(tmp_path, {})
    pipewire_install(tmp_path, "lib64")
    with pytest.raises(ValueError, match="one matching"):
        audio.graph_environment(tmp_path, {})


@pytest.mark.parametrize("libdir", [None, "lib", "lib64", "lib/test-linux-gnu"])
def test_private_graph_scope(tmp_path, monkeypatch, libdir):
    labels = Mock()
    monkeypatch.setattr(audio, "label_stereo_ports", labels)
    policy = tmp_path / "policy.conf"
    policy.touch()
    monkeypatch.setattr(audio, "policy_dir", lambda path: tmp_path)
    session = audio.Supervisor(tmp_path, lambda: None)
    session.launch = Mock()
    session.wait = AsyncMock()
    session.command = AsyncMock(return_value=(
        "Compiled with libwireplumber 0.4.17\nLinked with libwireplumber 0.4.17\n"))
    prefix = tmp_path / "private" if libdir else None
    if prefix:
        binary, lib = pipewire_install(prefix, libdir)
    asyncio.run(session.prepare(prefix))
    server, policy = session.launch.call_args_list
    env = server.kwargs["env"]
    assert env is session.graph_env
    config = (tmp_path / "session.conf").read_text()
    assert ("stream.properties = { node.async = true }" in config) == bool(prefix)
    assert env["PIPEWIRE_RUNTIME_DIR"] == str(tmp_path)
    assert policy.args[0] == "wireplumber" and not policy.kwargs
    assert not {"LD_LIBRARY_PATH", "PIPEWIRE_MODULE_DIR", "SPA_PLUGIN_DIR"} & session.env.keys()
    if prefix:
        assert (tmp_path / "graph-libdir").read_text() == str(lib)
        assert server.args[0] == binary
        assert env["LD_LIBRARY_PATH"] == str(lib)
        assert env["PIPEWIRE_MODULE_DIR"] == str(lib / "pipewire-0.3")
        assert env["SPA_PLUGIN_DIR"] == str(lib / "spa-0.2")
    else:
        assert server.args[0] == "pipewire" and env == session.env
        assert not (tmp_path / "graph-libdir").exists()
    session.command = AsyncMock(side_effect=[
        "oa_monitor:playback_FL\noa_monitor:playback_FR\noa_line:capture_FL\noa_line:capture_FR",
        "",
        graph_snapshot([("oa_monitor", True), ("oa_line", True)]),
    ])
    try:
        asyncio.run(session.connect(0, 1))
        labels.assert_called_once_with(session.env, {"source": "oa_line", "sink": "oa_monitor"},
                                       bridge_pid=session.launch.return_value.pid)
        assert session.command.await_count == (3 if prefix else 2)
        assert session.launch.call_args.kwargs["env"] is env
        session.start_pcm("test", 0, 1)
        for call in session.launch.call_args_list[-2:]:
            assert "LD_LIBRARY_PATH" not in call.kwargs["env"]
            assert "ALSA_CONFIG_PATH" in call.kwargs["env"]
    finally:
        session.channel.close()


@pytest.mark.skipif(os.geteuid() == 0, reason="session requires a desktop user")
@pytest.mark.parametrize("reason", ["checked range", "stale panel"])
@pytest.mark.parametrize("private", [False, True])
def test_panel_loss_ends_session(tmp_path, monkeypatch, reason, private, capsys):
    panel = Panel()
    panel.state = (0, True)
    panel.last = time.monotonic()
    observer = daemon.PanelObserver(panel, 0, tmp_path)
    runtime = tmp_path / "user"
    runtime.mkdir(mode=0o700)
    alias = tmp_path / "alias"
    alias.symlink_to(runtime)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(alias))
    monkeypatch.setattr(os, "isatty", lambda fd: True)
    monkeypatch.setattr(os, "tcgetpgrp", lambda fd: os.getpgrp())
    events = []
    prefix = tmp_path / "test prefix" if private else None
    monkeypatch.setattr(audio, "device_config", lambda *a: "fixture")

    async def serve(folder, config, check, announce, *, card, pipewire_prefix, unity, desktop, insert):
        assert desktop is insert is None
        assert not unity
        assert card == 3 and folder.parent == runtime
        assert pipewire_prefix == prefix
        if private:
            (folder / "graph-libdir").write_text(str(prefix / "lib"))
        check()
        assert observer.server.is_serving()
        announce(folder)
        events.append("started")
        try:
            if reason == "stale panel":
                panel.last -= 2
                panel.stalled = True
            else:
                panel.state = (149, False)
            while True:
                await asyncio.sleep(.02)
                check()
        finally:
            events.append("stopped")

    async def test():
        monkeypatch.setattr(audio, "serve", serve)
        with pytest.raises(ValueError, match=reason):
            await asyncio.wait_for(daemon._run_panel_observer(observer, 3, prefix), 5)
        assert not observer.server.is_serving()
        assert events == ["started", "stopped"]

    asyncio.run(test())
    output = capsys.readouterr().out
    assert ("Pulse:" in output) == private
    assert ("--jack-libdir" in output) == private
    if private:
        assert f"--jack-libdir '{prefix / 'lib'}'" in output
        assert "XDG_CONFIG_HOME" in output


@pytest.mark.skipif(os.geteuid() == 0, reason="session requires a desktop user")
def test_cli_checks_server_and_scopes_client():
    import tempfile
    with tempfile.TemporaryDirectory(dir="/tmp") as directory, \
            socket.socket(socket.AF_UNIX) as native, socket.socket(socket.AF_UNIX) as pulse:
        folder = Path(directory)
        (folder / "pulse").mkdir()
        for addr, sock in [("pipewire-0", native), ("pulse/native", pulse)]:
            sock.bind(str(folder / addr))
            sock.listen(5)
        cmd = [sys.executable, "-B", CLI, "audio", directory, sys.executable, "-c",
               'import os, sys; print(os.environ["PULSE_SERVER"], '
               'os.environ["PIPEWIRE_RUNTIME_DIR"], sys.argv[1])', "two words"]

        def launch():
            return subprocess.run(cmd, capture_output=True, timeout=5, text=True)

        ready = folder / "ready"
        assert launch().returncode == 2
        ready.write_text(str(os.getpid() + 1))
        assert launch().returncode == 2
        ready.write_text(str(os.getpid()))
        before = os.environ.get("PULSE_SERVER")
        assert launch().stdout == f"unix:{directory}/pulse/native {directory} two words\n"
        assert os.environ.get("PULSE_SERVER") == before
        # A shell script that writes a broken pipe must receive SIGPIPE
        # just as it would when started without the CLI wrapper.
        signal_cmd = cmd[:5] + ["/bin/sh", "-c", "kill -PIPE $$; exit 42"]
        assert subprocess.run(signal_cmd, timeout=5).returncode == -signal.SIGPIPE
        folder.chmod(0o755)
        assert launch().returncode == 2


@pytest.mark.skipif(os.geteuid() == 0, reason="session requires a desktop user")
def test_jack_runtime_requires_explicit_matching_directory(tmp_path):
    import tempfile
    _, lib = pipewire_install(tmp_path, "lib")
    with tempfile.TemporaryDirectory(dir="/tmp") as name, \
            socket.socket(socket.AF_UNIX) as native, socket.socket(socket.AF_UNIX) as pulse:
        folder = Path(name)
        (folder / "pulse").mkdir()
        (folder / "ready").write_text(str(os.getpid()))
        for addr, sock in [("pipewire-0", native), ("pulse/native", pulse)]:
            sock.bind(str(folder / addr))
            sock.listen(10)

        def launch(*options):
            cmd = [sys.executable, "-B", CLI, "audio", *options, name, sys.executable, "-c",
                   'import os; print(os.environ.get("LD_LIBRARY_PATH"), '
                   'os.environ.get("PIPEWIRE_PROPS"))']
            return subprocess.run(cmd, capture_output=True, timeout=5, text=True, env={})

        args = ["--jack-libdir", lib]
        assert launch(*args).returncode == 2
        marker = folder / "graph-libdir"
        marker.write_text(str(lib))
        assert launch(*args).returncode == 2
        (lib / "libjack.so.0").touch()
        assert launch(*args).stdout == f"{lib} {{ node.async = true }}\n"
        assert launch().stdout == "None None\n"
        marker.write_text(str(tmp_path))
        assert launch(*args).returncode == 2
        assert launch("--jack-libdir", "relative").returncode == 2


def test_access_requires_desktop_exclusion(tmp_path):
    supervisor = audio.Supervisor(tmp_path, lambda: None)
    for result in ("ACP_IGNORE=1", "PULSE_IGNORE=1", "ACP_IGNORE=0\nPULSE_IGNORE=1",
                   "ACP_IGNORE=1\nPULSE_IGNORE=0\nPULSE_IGNORE=1"):
        supervisor.command = AsyncMock(return_value=result)
        with pytest.raises(ValueError, match="desktop discovery"):
            asyncio.run(supervisor.require_isolation(3))
    supervisor.command = AsyncMock(return_value="ACP_IGNORE=1\nPULSE_IGNORE=1\n")
    asyncio.run(supervisor.require_isolation(3))
    supervisor.command.assert_awaited_once_with(
        "udevadm", "info", "-q", "property", "-p", "/sys/class/sound/card3")


def test_progress_rejects_stale_or_reversed_periods(tmp_path, monkeypatch):
    import struct
    s = audio.Supervisor(tmp_path, lambda: None)
    t = 10 ** 10
    monkeypatch.setattr(audio, "boottime", lambda: t)
    left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with left, right:
        s.channel = left
        left.setblocking(False)
        # No heartbeat until the bridge has entered its startup loop.
        s.heartbeat()
        right.setblocking(False)
        with pytest.raises(BlockingIOError):
            right.recv(8)
        t += 2_000_000_000
        right.send(b"OA01")
        right.send(struct.pack("=QQ", t-4, 4))
        s.heartbeat()
        assert s.periods == 4 and right.recv(8) == struct.pack("=Q", t+700_000_000)
        right.send(struct.pack("=QQ", t-2, 3))
        with pytest.raises(ValueError, match="invalid bridge"):
            s.heartbeat()
        t += 650_000_000
        with pytest.raises(ValueError, match="stale"):
            s.heartbeat()
        right.send(struct.pack("=QQ", t-1, 4))
        with pytest.raises(ValueError, match="stalled"):
            s.heartbeat()


@pytest.mark.parametrize("invalid", [
    "format: S16_LE", "access: MMAP_INTERLEAVED", "channels: 2", "rate: 44100 (44100/1)",
    "period_size: 1024", "buffer_size: 4096", "owner_pid   : 400", "state: XRUN",
])
@pytest.mark.parametrize("period", [2048, audio.DESKTOP_FRAMES])
def test_negotiated_params_and_owner(tmp_path, monkeypatch, invalid, period):
    monkeypatch.setattr(panel_readback, "ASOUND", tmp_path)
    players = {}
    for side, channels in (("c", 16), ("p", 10)):
        sub = tmp_path / "card2" / ("pcm0" + side) / "sub0"
        sub.mkdir(parents=True)
        players[side] = SimpleNamespace(pid=100 + channels)
        (sub / "status").write_text(f"state: RUNNING\nowner_pid   : {players[side].pid}\n")
        (sub / "hw_params").write_text(
            "access: RW_INTERLEAVED\nformat: S32_LE\nsubformat: STD\n"
            f"channels: {channels}\nrate: 48000 (48000/1)\nperiod_size: {period}\nbuffer_size: 8192\n")
    audio.require_running(2, players, period)
    for side in "cp":
        sub = tmp_path / "card2" / ("pcm0" + side) / "sub0"
        file = sub / ("status" if invalid.startswith(("owner", "state")) else "hw_params")
        good = file.read_text()
        field = invalid.split(":")[0]
        file.write_text("\n".join(invalid if line.startswith(field) else line
                                  for line in good.splitlines()))
        with pytest.raises(ValueError, match="unexpected"):
            audio.require_running(2, players, period)
        file.write_text(good)


@pytest.mark.parametrize("unity,hello", [(False, b"OA01extra"), (False, b"OAU1"), (True, b"OA01")])
def test_bad_handshake(tmp_path, unity, hello):
    s = audio.Supervisor(tmp_path, lambda: None, unity=unity)
    left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with left, right:
        s.channel = left
        right.send(hello)
        with pytest.raises(ValueError, match="handshake"):
            s.heartbeat()
        assert not s.connected


@pytest.mark.parametrize("bad", [
    "transport 0", "period_irq 1", "owner_rec idle", "owner_play irq",
    "rate 44100", "buffer_frames 4096", "fallbacks 1", "irq_dead 1", "stops 1",
    "transport_gen 6", "elapsed_hrtimer_rec 118", "elapsed_hrtimer_play 112",
    "elapsed_hrtimer_play ?", "elapsed_hrtimer_rec 123\nelapsed_hrtimer_rec 124",
    "transport_gen 5 again",
])
def test_one_live_transport(tmp_path, monkeypatch, bad):
    monkeypatch.setattr(panel_readback, "ASOUND", tmp_path)
    proc = tmp_path / "card6"
    proc.mkdir()
    path = proc / "period_irq"
    values = dict(transport=0, period_irq=0, owner_rec="idle", owner_play="idle",
                  rate=48000, buffer_frames=8192, fallbacks=0, irq_dead=0, stops=0,
                  transport_gen=4, elapsed_hrtimer_rec=100, elapsed_hrtimer_play=89)

    def write():
        path.write_text("".join(f"{key} {value}\n" for key, value in values.items()))

    for key in ("stops", "fallbacks", "irq_dead"):
        values[key] = 1
        write()
        with pytest.raises(ValueError, match=key):
            audio.Transport(6)
        values[key] = 0
    write()
    transport = audio.Transport(6)
    values.update(transport=1, transport_gen=5, owner_rec="hrtimer", owner_play="hrtimer",
                  elapsed_hrtimer_rec=118, elapsed_hrtimer_play=112)
    write()
    with pytest.raises(ValueError):
        audio.Transport(6)
    transport.advance()
    values.update(elapsed_hrtimer_rec=124, elapsed_hrtimer_play=118)
    key, value = bad.split(" ", 1)
    values[key] = value
    write()
    with pytest.raises(ValueError):
        transport.advance()


def test_plain_observer_does_not_activate_audio(tmp_path):
    observer = daemon.PanelObserver(Panel(), 0, tmp_path)
    assert observer.audio_guard is None


def test_stuck_pcm_does_not_hold_other_children(tmp_path, monkeypatch):
    elapsed = 0

    def wait(seconds):
        nonlocal elapsed
        elapsed += seconds

    supervisor = audio.Supervisor(tmp_path, lambda: None)
    supervisor.channel = Mock()
    normal, late, stuck = (Mock(pid=i) for i in [51, 52, 53])
    normal.poll.return_value = 0
    late.poll.side_effect = lambda: -9 if late.kill.called else None
    stuck.poll.return_value = None
    stuck.terminate.side_effect = PermissionError
    supervisor.jobs = [normal, late, stuck]
    monkeypatch.setattr(audio.time, "monotonic", lambda: elapsed)
    monkeypatch.setattr(audio.time, "sleep", wait)
    with pytest.raises(ValueError, match=r"\[53\].*Do not stop"):
        supervisor.stop()
    supervisor.channel.close.assert_called_once()
    for child in supervisor.jobs:
        child.terminate.assert_called_once()
    late.kill.assert_called_once()
    stuck.kill.assert_called_once()
    normal.kill.assert_not_called()
    assert 2 <= elapsed < 2.1


def test_native_tb2_period_history(tmp_path, monkeypatch):
    """Cached counters from the same probe across two duplex sessions.

    The middle two idle samples bracket a separate capture. Elapsed
    counts accumulate across closes. A normal close leaves stops at zero.
    """
    monkeypatch.setattr(panel_readback, "ASOUND", tmp_path)
    proc = tmp_path / "card6"
    proc.mkdir()
    snapshots = Path(__file__).with_name("audio") / "periods.txt"
    names, *values = zip(*(line.split() for line in snapshots.read_text().splitlines()))

    def select(index):
        (proc / "period_irq").write_text("".join(
            f"{k} {v}\n" for k, v in zip(names, values[index])))

    for first in (0, 3):
        select(first)
        current = audio.Transport(6)
        select(first+1)
        current.advance()
        select(first+2)
        closed = audio.Transport(6)
        assert closed.generation == current.generation + 1
        assert all(x > y for x, y in zip(closed.periods, current.periods))


@pytest.mark.parametrize("release", ["0.4.17", "0.5.6", "0.5.10"])
def test_policy_only(tmp_path, monkeypatch, release):
    vendor = tmp_path / "prefix/share/wireplumber"
    vendor.mkdir(parents=True)
    binary = tmp_path / "prefix/bin/wireplumber"
    binary.parent.mkdir()
    binary.touch(mode=0o700)
    monkeypatch.setattr(audio, "SYSTEM_PATH", str(binary.parent))
    monkeypatch.setenv("WIREPLUMBER_CONFIG_DIR", "/wrong")
    monkeypatch.setenv("WIREPLUMBER_DATA_DIR", "/wrong")
    s = audio.Supervisor(tmp_path, lambda: None)
    s.launch = Mock()
    s.wait = AsyncMock()
    s.command = AsyncMock(return_value=(
        f"wireplumber\nCompiled with libwireplumber {release}\nLinked with libwireplumber {release}\n"))
    with pytest.raises(ValueError, match="missing WirePlumber"):
        asyncio.run(s.prepare())
    s.launch.assert_not_called()
    for name in ("policy.conf", "wireplumber.conf"):
        (vendor / name).touch()
    asyncio.run(s.prepare())
    assert s.env["WIREPLUMBER_DATA_DIR"] == str(vendor)
    server = (tmp_path / "session.conf").read_text()
    if release.startswith("0.4."):
        s.launch.assert_called_with("wireplumber", "-c", "policy.conf")
        assert "metadata.name = default" in server and s.command.await_count == 4
        assert s.env["WIREPLUMBER_CONFIG_DIR"] == str(vendor)
    else:
        s.launch.assert_called_with("wireplumber", "--profile=oa-policy")
        assert "metadata.name = default" not in server and s.command.await_count == 2
        assert s.env["WIREPLUMBER_CONFIG_DIR"] == str(tmp_path)
        assert (tmp_path / "wireplumber.conf").resolve() == vendor / "wireplumber.conf"
        fragment = (tmp_path / "wireplumber.conf.d/policy.conf").read_text()
        assert "inherits = [ policy ]" in fragment and "main" not in fragment
        for group in ("audio", "video-capture", "bluetooth"):
            assert f"hardware.{group} = disabled" in fragment


@pytest.mark.parametrize("compiled,linked", [
    ("0.5.5", "0.5.5"), ("0.5.5", "0.5.6"), ("0.5.10", "0.5.4"),
    ("0.4.17", "0.5.10"), ("0.6.1", "0.6.1"), ("10.4.1", "10.4.1"), ("", ""),
])
def test_unsupported_policy(compiled, linked):
    with pytest.raises(ValueError, match="WirePlumber"):
        audio.policy_version(f"Compiled with libwireplumber {compiled}\n"
                             f"Linked with libwireplumber {linked}\n")


def require_clocked_audio(env, *clients):
    if sys.platform != "linux" or os.geteuid() == 0:
        pytest.skip("needs an unprivileged Linux user")
    for tool in ("cc", "pkg-config", "pw-link", "pw-dump", "pipewire", "wireplumber",
                 "setpriv", *clients):
        path = None if tool in ("cc", "pkg-config", "pactl", "pacat") else audio.SYSTEM_PATH
        if not shutil.which(tool, path=path):
            pytest.skip(f"private stereo integration needs {tool}")
    try:
        version = audio.policy_version(subprocess.check_output(
            ["wireplumber", "--version"], env=env, text=True, timeout=3))
    except ValueError as exc:
        pytest.skip(str(exc))
    if version == "0.4" and not shutil.which("pw-metadata", path=audio.SYSTEM_PATH):
        pytest.skip("WirePlumber 0.4 integration needs pw-metadata")
    config = "policy.conf" if version == "0.4" else "wireplumber.conf"
    if not (audio.policy_dir(audio.SYSTEM_PATH) / config).is_file():
        pytest.skip(f"private stereo integration needs WirePlumber {config}")
    if subprocess.run(["pkg-config", "--exists", "alsa", "libpipewire-0.3 >= 0.3.68"]).returncode:
        pytest.skip("private stereo integration needs ALSA and PipeWire >= 0.3.68 development files")
    return version


def test_clocked_audio_session(tmp_path):
    """Run the full private graph when the audio dependencies are present."""
    require_clocked_audio(audio.Supervisor(tmp_path, lambda: None).env, "pw-play", "pw-record")
    runner = Path(__file__).with_name("audio") / "run.py"
    subprocess.run([sys.executable, "-B", runner], check=True, timeout=180)


@pytest.mark.parametrize("outcome", ["temporary", "remember", "detached", "unity", "normal", "crash",
                                     "native", "native-disconnect", "native-loss", "native-loss-ungrouped"])
def test_desktop_tunnels_follow_paused_playback(monkeypatch, outcome):
    """Only the unpinned Pulse stream should follow the new default."""
    from array import array
    from contextlib import ExitStack, suppress
    import tempfile

    monkeypatch.syspath_prepend(str(ENGINE_DIR.parent / "tools"))
    import oa_desktop as desktop
    from audio import run as fixture

    remember = outcome != "temporary"
    detached = outcome == "detached"
    native = outcome.startswith("native")
    lose_bridge = outcome.startswith("native-loss")
    normal = native or outcome in ("normal", "crash")
    unity = outcome == "unity" or normal

    def drive(stop_bridge):
        # fdsrc waits for its first byte, holding both playback branches
        # in PAUSED with their Pulse streams already linked to old sinks.
        player = user.launch("gst-launch-1.0", "-q", "audiotestsrc", "!", "pulsesink",
                             "audiotestsrc", "!", "pulsesink", "device=headset",
                             "fdsrc", "!", "fakesink", stdin=subprocess.PIPE)

        def wait(read, matches):
            deadline = time.monotonic() + 5
            while not matches(value := read()):
                assert time.monotonic() < deadline, value
                time.sleep(.05)
            return value

        def routes(state, paused):
            names = {n["index"]: n["name"] for n in state["sinks"]}
            return {names.get(s["sink"]): s["index"] for s in state["sink_inputs"]
                    if s["corked"] == paused}

        def block(path, channels):
            # The tunnels resample. Check both channels over a block of
            # complete frames without assuming a fixed latency or phase.
            frame = 4 * channels
            start = path.stat().st_size // frame - 1024
            if start < 0:
                return array("i")
            with path.open("rb") as f:
                f.seek(start * frame)
                return array("i", f.read(frame * 1024))

        def stereo(path, channels):
            data = block(path, channels)
            if not data:
                return False
            left, right = data[::channels], data[1::channels]
            if channels == 2:
                return min(left) > 0 and max(right) < 0
            threshold = 2**25 if unity else 65536
            return all(min(side) < -threshold and max(side) > threshold for side in (left, right))

        def new_silence(path, channels):
            # Require new, all-zero frames, not a stalled or empty file.
            beyond = path.stat().st_size + 4096 * channels * 4
            wait(lambda: path.stat().st_size > beyond and not any(block(path, channels)), bool)

        def silence():
            new_silence(capture, 2)
            new_silence(backend / "monitor.raw", 10)

        capture = user.folder / "capture.raw"
        with player.stdin, capture.open("wb") as out:
            before = wait(lambda: routes(session.snapshot(), True),
                          lambda r: r.keys() == {"oa_monitor", "headset"})
            if normal:
                player.stdin.write(b"1")
                player.stdin.flush()
                wait(lambda: routes(session.snapshot(), False), lambda r: r == before)
            early = desktop.Desktop(env=user.env, pactl=session.pactl, normal=normal).preflight()
            assert ("sink", "headset") in early
            assert routes(session.snapshot(), not normal) == before
            with ExitStack() as owner:
                owner.enter_context(session)
                for kind, name in desktop.NAMES.items():
                    session.pact("set-default-" + kind, name)
                status = wait(session.check, lambda s: all(v["selected"] for v in s.values()))
                if not normal:
                    assert not any(v["active"] or v["elsewhere"] or v["muted"] for v in status.values())
                    player.stdin.write(b"1")
                    player.stdin.flush()
                recorder = user.launch(shutil.which("pacat"), "--record", "--raw",
                                       "--latency-msec=100", "--channels=2", "--rate=48000",
                                       "--format=s32le", stdout=out)
                status = wait(session.check, lambda s: all(v["active"] == 1 for v in s.values())
                              and s["sink"]["elsewhere"] == 1)
                assert not status["source"]["elsewhere"]
                assert routes(session.snapshot(), False) == {
                    desktop.NAMES["sink"]: before["oa_monitor"], "headset": before["headset"]}
                if native:
                    # The adapters can attract live streams immediately.
                    # Both directions must remain silent until activation.
                    silence()
                    if outcome == "native-disconnect":
                        extra = ("oa_line:capture_FL", f"oa_monitor_{session.bridge_pid}:input_FL")
                        session.pipewire("pw-link", *extra)
                        with pytest.raises(RuntimeError, match="unexpected desktop bridge link"):
                            session.check()
                        session.pipewire("pw-link", "-d", *extra)
                        session.check()
                    session.activate()
                wait(lambda: stereo(backend / "monitor.raw", 10), bool)
                wait(lambda: stereo(capture, 2), bool)
                if normal:
                    sink = session.published["sink"][0]
                    source = session.published["source"][0]
                    # Check real monitor-link gain. Pulse's 50% is a
                    # factor of 1/8 in the linear samples.
                    session.pact("set-sink-volume", sink, "50%")
                    wait(lambda: max(block(backend / "monitor.raw", 10)),
                         lambda peak: .09 < peak / 2**31 < .11)
                    session.pact("set-sink-mute", sink, 1)
                    session.pact("set-source-mute", source, 1)
                    silence()
                    session.pact("set-sink-mute", sink, 0)
                    session.pact("set-source-mute", source, 0)
                    session.pact("set-sink-volume", sink, "120%")
                    assert min(session.check()["sink"]["volume"]) > 65536
                    assert not session.check()["sink"]["muted"]
                    wait(lambda: stereo(capture, 2), bool)
                    wait(lambda: stereo(backend / "monitor.raw", 10), bool)
                    session.pact("set-sink-mute", "headset", 1)
                    session.check()
                    session.pact("set-sink-mute", "headset", 0)
                    assert session.check()["sink"]["elsewhere"] == 1
                    if outcome == "native-disconnect" or lose_bridge:
                        if lose_bridge:
                            # Remove both live streams and their scheduling
                            # group while both desktop apps are active.
                            stop_bridge()
                            new_silence(capture, 2)
                        else:
                            # Only Console vanished. Check that the bridge
                            # continues to service both PCMs with silence.
                            session.native.close()
                            silence()
                        session.retire_adapters()
                        assert player.poll() is None and recorder.poll() is None
                        assert routes(session.snapshot(), False) == {
                            desktop.NAMES["sink"]: before["oa_monitor"], "headset": before["headset"]}
                        assert session.snapshot()["source_outputs"][0]["source"] == session.published["source"][0]
                        assert set(dict(desktop.devices(session.snapshot()))) == early.keys() | desktop.NAMES.items()
                    elif outcome == "crash":
                        for child in session.children:
                            child.kill()
                            child.wait(3)
                        silence()
                        assert routes(session.snapshot(), False) == {
                            desktop.NAMES["sink"]: before["oa_monitor"], "headset": before["headset"]}
                        assert session.snapshot()["source_outputs"][0]["source"] == session.published["source"][0]
                        owner.close()
                        assert set(dict(desktop.devices(session.snapshot()))) == early.keys() | desktop.NAMES.items()
                        again = owner.enter_context(desktop.Desktop(
                            backend, env=user.env, pactl=session.pactl, normal=True))
                        assert again.published == session.published
                        assert min(again.check()["sink"]["volume"]) > 65536
                        wait(lambda: stereo(capture, 2), bool)
                        wait(lambda: stereo(backend / "monitor.raw", 10), bool)
                    else:
                        for kind, name in desktop.TARGETS.items():
                            session.pact("set-default-" + kind, name)
                        wait(session.check, lambda s: all(not v["selected"] and v["elsewhere"]
                                                         for v in s.values()))
                for child in (player, recorder):
                    child.terminate()
                    child.wait(3)
                wait(session.snapshot, lambda s: not s["sink_inputs"] and not s["source_outputs"])
                session.keep_defaults = remember
                # Simulate the owner's confirmed power-off signal. Even
                # after both clients exit the fallbacks must stay muted.
                session.detached = detached
            assert all(p.poll() is not None for p in session.children)
            assert session.left_muted == detached
            if native:
                if lose_bridge:
                    return
                # Delay service teardown well past the playback lead. An
                # unarmed bridge must keep writing new silence throughout.
                output = backend / "monitor.raw"
                start = output.stat().st_size
                wait(lambda: output.stat().st_size >= start + 8192 * 40, bool)
                assert not any(block(output, 10))
                return
            fallbacks = {k: detached or v["mute"] for k, v in session.original.items()}
            assert {k: v["mute"] for k, v in desktop.devices(session.snapshot())} == fallbacks
            if normal:
                if outcome == "normal":
                    assert desktop.defaults(session.env) == {
                        "default.configured.audio." + k: v for k, v in desktop.TARGETS.items()}
                return
            if not remember:
                assert desktop.defaults(session.env) == session.previous
                return
            expected = {"default.configured.audio." + k: v for k, v in desktop.NAMES.items()}
            assert desktop.defaults(session.env) == expected
            # WirePlumber should choose both returning devices itself.
            with desktop.Desktop(backend, env=user.env, pactl=session.pactl) as again:
                returned = wait(again.check, lambda s: all(v["selected"] for v in s.values()))
                assert not any(v["muted"] for v in returned.values())
                assert again.previous == expected
                again.keep_defaults = True
                paused = user.launch("gst-launch-1.0", "-q", "audiotestsrc", "!", "pulsesink",
                                     "fdsrc", "!", "fakesink", stdin=subprocess.PIPE)
                pending = wait(lambda: routes(again.snapshot(), True),
                               lambda r: r.keys() == {desktop.NAMES["sink"]})
            # Leave a paused default stream open across the disconnect.
            with paused.stdin:
                wait(lambda: routes(again.snapshot(), True),
                     lambda r: None not in r and list(r.values()) == list(pending.values()))
                paused.terminate()
                paused.wait(3)
            assert not again.left_muted
            assert {k: v["mute"] for k, v in desktop.devices(again.snapshot())} == fallbacks
            assert desktop.defaults(session.env) == expected

    async def exercise():
        if native and outcome != "native-loss-ungrouped":
            monkeypatch.setattr(audio, "SERVER", fixture.desktop_server())
        await user.prepare()
        if policy == "0.4":
            # The private policy omits the desktop's default-nodes module.
            # Add only this module to the simulated desktop. No monitors.
            (user.folder / "defaults.conf").write_text("""
                context.modules = [
                    { name = libpipewire-module-protocol-native }
                    { name = libpipewire-module-metadata }
                ]
                wireplumber.components = [
                    { name = libwireplumber-module-default-nodes, type = module }
                ]
            """)
            user.launch("wireplumber", "-c", "defaults.conf",
                        env=dict(user.env, WIREPLUMBER_CONFIG_DIR=str(user.folder)))
        session.pact("load-module", "module-null-sink", "sink_name=oa_monitor")
        session.pact("load-module", "module-null-sink", "sink_name=headset")
        await user.command("pw-cli", "create-node", "adapter",
                           "{ factory.name=support.null-audio-sink node.name=oa_line "
                           "media.class=Audio/Source/Virtual audio.position=[FL FR] "
                           "object.linger=true }")
        for kind, name in desktop.TARGETS.items():
            session.pact("set-default-" + kind, name)
        ready = asyncio.Event()
        task = asyncio.create_task(audio.serve(backend, lambda: fixture.PCM, lambda: None,
                                               lambda _: ready.set(), plugins=backend, unity=unity,
                                               pipewire_prefix=client_prefix,
                                               desktop=(user.folder, peer) if native else None))
        loop = asyncio.get_running_loop()

        async def shutdown():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

        def stop_bridge():
            asyncio.run_coroutine_threadsafe(shutdown(), loop).result(timeout=10)

        try:
            await user.wait(lambda: ready.is_set() or task.done(), "fake duplex", timeout=10)
            if task.done():
                task.result()
            await asyncio.to_thread(drive, stop_bridge)
            assert task.cancelled() if lose_bridge else not task.done()
        finally:
            await shutdown()
        assert not (backend / "ready").exists()
        fixture.lifecycle(backend, True)
        if native:
            session.retire_adapters()
            state = session.snapshot()
            present = {key: value["mute"] for key, value in desktop.devices(state)}
            assert present == {k: v["mute"] for k, v in session.original.items()}
            if outcome == "native":
                assert desktop.defaults(session.env) == {
                    "default.configured.audio." + k: v for k, v in desktop.TARGETS.items()}

    with tempfile.TemporaryDirectory(prefix="oa-test-", dir="/tmp") as name:
        backend = Path(name) / "engine"
        backend.mkdir(mode=0o700)
        user = audio.Supervisor(Path(name) / "desktop", lambda: None)
        user.folder.mkdir(mode=0o700)
        policy = require_clocked_audio(user.env, "pacat", "pactl", "gst-launch-1.0",
                                       "gst-inspect-1.0", "pw-cli", "pw-metadata")
        prefix = Path(shutil.which("pw-cli", path=audio.SYSTEM_PATH)).resolve().parents[1]
        module = "pipewire-0.3/libpipewire-module-pulse-tunnel.so"
        if not native and not any(prefix.glob("lib*/" + module)) and not any(prefix.glob("lib/*/" + module)):
            pytest.skip("desktop tunnel integration needs the PipeWire Pulse tunnel module")
        client_prefix = None
        session = desktop.Desktop(backend, env=user.env, pactl=shutil.which("pactl"), normal=normal)
        for element in ("audiotestsrc", "pulsesink"):
            if subprocess.run(["gst-inspect-1.0", element], env=user.env, timeout=30,
                              stdout=subprocess.DEVNULL).returncode:
                pytest.skip(f"desktop tunnel integration needs GStreamer {element}")
        # build() assigns audio.BRIDGE. Restore it after this test.
        monkeypatch.setattr(audio, "BRIDGE", backend / "oa-pw-duplex")
        fixture.build(backend)
        with (backend / "line.raw").open("wb") as source:
            block = array("i", [2**24, -2**24] + [0] * 14) * fixture.RATE
            for _ in range(20):
                block.tofile(source)
        if native:
            if not os.getenv("OA_TEST_PIPEWIRE_PREFIX") and subprocess.run(
                    ["pkg-config", "--exists", "libpipewire-0.3 >= 1.0.5"]).returncode:
                pytest.skip("set OA_TEST_PIPEWIRE_PREFIX for a PipeWire 1.0.5+ client")
            client_prefix = Path(os.environ.get("OA_TEST_PIPEWIRE_PREFIX", prefix))
            (backend / "desktop-pcm").touch()
            session.native, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        try:
            asyncio.run(exercise())
        finally:
            if native:
                session.native.close()
                peer.close()
            user.stop()
