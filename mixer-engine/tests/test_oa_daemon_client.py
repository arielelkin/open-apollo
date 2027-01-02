"""tools/oa-daemon-client.py against a scripted NUL-framed server."""

import importlib.util
import json
import os
import socket
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from conftest import ENGINE_DIR

TOOL = ENGINE_DIR.parent / "tools" / "oa-daemon-client.py"


@pytest.fixture(scope="module")
def client():
    spec = importlib.util.spec_from_file_location("oa_daemon_client", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Server:
    """One-connection server: records the NUL-framed commands it gets and
    answers each with the messages `reply(cmd)` returns."""

    def __init__(self, reply):
        self.reply = reply
        self.commands = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        conn, _ = self.sock.accept()
        buf = b""
        with conn:
            while True:
                data = conn.recv(4096)
                if not data:
                    break
                buf += data
                while b"\0" in buf:
                    raw, buf = buf.split(b"\0", 1)
                    cmd = raw.decode()
                    self.commands.append(cmd)
                    for msg in self.reply(cmd):
                        if msg is None:
                            conn.shutdown(socket.SHUT_WR)
                            break
                        conn.sendall(json.dumps(msg).encode() + b"\0")
        self.sock.close()


def run(client, server, *argv):
    return client.main(["--host", "127.0.0.1", "--port", str(server.port), "--timeout", "0.3",
                        *argv])


def test_get_prints_the_value(client, capsys):
    srv = Server(lambda c: [{"path": "/a/b", "data": 0},
                            {"path": "/a/b", "data": -6.5, "parameters": {"func_id": 1}}])
    assert run(client, srv, "get", "/a/b") == 0
    assert capsys.readouterr().out.strip() == "-6.5"
    assert srv.commands == ["get /a/b?func_id=1"]


def test_get_error_exits_1(client, capsys):
    srv = Server(lambda c: [{"path": "/a/b", "error": "Unable to resolve"}])
    assert run(client, srv, "get", "/a/b") == 1
    assert "Unable to resolve" in capsys.readouterr().err


def test_get_without_reply_exits_1(client):
    srv = Server(lambda c: [])
    assert run(client, srv, "get", "/a/b") == 1


def test_set_asks_for_an_echo(client, capsys):
    srv = Server(lambda c: [{"path": "/a/b", "data": 0},
                            {"path": "/a/b", "data": 1, "parameters": {"func_id": 1}}])
    assert run(client, srv, "set", "/a/b", "true") == 0
    assert srv.commands == ["set /a/b?func_id=1 true"]
    assert json.loads(capsys.readouterr().out)["data"] == 1


def test_set_error_exits_1(client):
    srv = Server(lambda c: [{"path": "/a/b", "error": "nope"}])
    assert run(client, srv, "set", "/a/b", "3") == 1


@pytest.mark.parametrize("command", [("get", "/a/b"), ("set", "/a/b", "3")])
def test_pushes_and_wrong_tags_cannot_confirm_requests(client, command):
    srv = Server(lambda c: [{"path": "/a/b", "data": 3, "parameters": params}
                            for params in [None, {}, {"func_id": 2}, {"func_id": True}]])
    assert run(client, srv, *command) == 1


@pytest.mark.parametrize("command", [("get", "/a/b"), ("set", "/a/b", "true")])
@pytest.mark.parametrize("params", [{}, {"func_id": 1}])
def test_rejection_wins_over_same_path_pushes(client, capsys, command, params):
    srv = Server(lambda c: [{"path": "/a/b", "data": False},
                            {"path": "/a/b", "parameters": params, "error": "refused"}])
    assert run(client, srv, *command) == 1
    result = capsys.readouterr()
    assert json.loads(result.out or result.err)["error"] == "refused"


@pytest.mark.parametrize("command", [("get", "/a/b"), ("set", "/a/b", "true")])
def test_error_for_another_tag_is_ignored(client, command):
    srv = Server(lambda c: [{"path": "/a/b", "parameters": {"func_id": 2}, "error": "other"},
                            {"path": "/a/b", "parameters": {"func_id": 1}, "data": True}])
    assert run(client, srv, *command) == 0


@pytest.mark.parametrize("verb", ["get", "set"])
def test_busy_connection_obeys_total_deadline(client, monkeypatch, verb):
    class Busy:
        received = 0

        def sendall(self, data):
            assert data.startswith(verb.encode() + b" ")

        def settimeout(self, seconds):
            assert 0 < seconds <= .3

        def recv(self, size):
            self.received += 1
            assert self.received < 30
            return b'{"path":"/a/b","data":1}\0'

    conn = object.__new__(client.Conn)
    conn.sock, conn.buf = Busy(), b""
    ticks = iter(i / 100 for i in range(50))
    monkeypatch.setattr(client, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    args = SimpleNamespace(verb=verb, path="/a/b", value="1", timeout=.3)
    assert client.cmd_request(conn, args) == 1
    assert conn.sock.received > 0


def test_watch_subscribes_to_every_path_and_prints_pushes(client, capsys):
    srv = Server(lambda c: [{"path": c.split()[1], "data": 0}])
    assert run(client, srv, "watch", "--for", "0.4", "/x", "/y") == 0
    assert srv.commands == ["subscribe /x", "subscribe /y"]
    out = capsys.readouterr().out
    assert '"path":"/x"' in out and '"path":"/y"' in out


def test_connection_refused_exits_2(client, capsys):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    assert client.main(["--host", "127.0.0.1", "--port", str(port), "get", "/a"]) == 2
    assert "cannot connect" in capsys.readouterr().err


@pytest.mark.parametrize("command", [("get", "/a"), ("set", "/a", "1"), ("watch", "/a"), ("panel",)])
def test_default_and_alternate_ports(client, monkeypatch, command):
    seen = []

    def connect(host, port, timeout):
        seen.append(port)
        raise OSError("offline")

    monkeypatch.setattr(client, "Conn", connect)
    monkeypatch.delenv("OA_DAEMON_PORT", raising=False)
    assert client.main(command) == 2
    monkeypatch.setenv("OA_DAEMON_PORT", "4710")
    assert client.main(command) == 2
    assert client.main(("--port", "4810", *command)) == 2
    assert seen == [4711, 4710, 4810]


@pytest.mark.parametrize("verb", ["get", "set"])
def test_query_parameters_and_custom_tags(client, verb):
    srv = Server(lambda c: [{"path": "/a", "data": None, "parameters": {"func_id": 45}}])
    command = [verb, "/a?message_id=3&func_id=45"]
    if verb == "set":
        command.append("false")
    assert run(client, srv, *command) == 0
    assert srv.commands == [" ".join(command)]


def dispatch(client, monkeypatch, daemon, *args, helper=False, after_send=None):
    """Loop the CLI through the daemon parser, _dispatch_cmd and text encoder."""
    from test_plugin_lifecycle import Writer
    from ua_mixer_daemon import MixerClient

    writer = Writer()
    peer = MixerClient(None, writer, ubjson=helper)
    sock = MagicMock()
    if after_send is not None:
        from protocol import encode_response_bytes

        daemon.state.register_callback(
            peer.id, lambda path, value: peer.send(encode_response_bytes(path, value)))

    def send(frame):
        assert frame.endswith(b"\0")
        command = frame[:-1].decode()
        daemon._dispatch(peer, command)
        if after_send is not None:
            after_send(command)

    sock.sendall.side_effect = send
    sock.recv.side_effect = lambda size: writer.frames.pop(0) if writer.frames else b""
    monkeypatch.setattr(client.socket, "create_connection", lambda *a, **kw: sock)
    return client.main(args)


def test_dispatch_mixer(client, monkeypatch, capsys, tree):
    from ua_mixer_daemon import MixerDaemon

    daemon = MixerDaemon(tree, None)
    path = "/devices/0/inputs/0/Pan/value"
    assert dispatch(client, monkeypatch, daemon, "set", path, "0.5") == 0
    assert json.loads(capsys.readouterr().out)["parameters"]["func_id"] == 1
    for target, expected in ((path, 0.5), ("ping", True), ("networkID", daemon.network_id),
                             ("/sleep", False)):
        assert dispatch(client, monkeypatch, daemon, "get", target) == 0
        assert json.loads(capsys.readouterr().out) == expected
    assert dispatch(client, monkeypatch, daemon, "set", "/sleep", "true") == 0
    assert json.loads(capsys.readouterr().out)["path"] == "/Sleep"
    name = "/devices/0/DeviceName/value"
    original = tree.get_value(name)
    for args in (("get", "/missing"), ("set", "/missing", "1"), ("set", name, '""')):
        assert dispatch(client, monkeypatch, daemon, *args) == 1
        result = capsys.readouterr()
        assert "error" in json.loads(result.out or result.err)
    assert tree.get_value(name) == original

    daemon._native_busy = True
    assert dispatch(client, monkeypatch, daemon, "set", path, "0.4") == 1
    assert daemon._native_waiting and "SET outcome unknown" in capsys.readouterr().err


def test_dispatch_helper(client, monkeypatch, capsys, tree):
    from test_helper_tree_set import helper
    from ua_mixer_daemon import MixerDaemon

    daemon = MixerDaemon(tree, None, helper_tree=helper())
    path = "/status/timeout_ms"
    for target in (path, path + "/value"):
        assert dispatch(client, monkeypatch, daemon, "set", target, "11", helper=True) == 0
        assert json.loads(capsys.readouterr().out)["path"] == target
        assert dispatch(client, monkeypatch, daemon, "get", "/status?flatvalue=1", helper=True) == 0
        assert json.loads(capsys.readouterr().out)["properties"]["timeout_ms"] == 11
    assert dispatch(client, monkeypatch, daemon, "get", "/missing", helper=True) == 1
    assert "Unable to resolve path for get" in capsys.readouterr().err


def test_dispatch_remote_get(client, monkeypatch, capsys):
    from test_plugin_remote_dispatch import RemoteDispatch

    fixture, *_, daemon, _peer, _writer = RemoteDispatch().model()
    target = fixture.slot + "/VendorSpecific/value?ints=1,2"
    assert dispatch(client, monkeypatch, daemon, "get", target) == 0
    assert json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("model,inputs,monitor", [
    ("x4", 4, 18), ("x8p", 8, 22), ("twin-mkii", 2, 4), ("twin-x-gen-2", 2, 4),
    ("twin-x-usb", 2, 4), ("solo-usb", 2, 1)])
def test_panel_stock_map(client, monkeypatch, capsys, tmp_path, model, inputs, monitor):
    from state_tree import StateTree
    from test_generated_device_maps import load_generator
    from ua_mixer_daemon import MixerDaemon

    state = StateTree()
    path = ENGINE_DIR / "device_maps" / f"device_map_apollo_{model}.json"
    if model not in ("x4", "x8p"):
        gen = load_generator()
        path = tmp_path / "map.json"
        path.write_text(gen.dump(gen.generate_for("apollo-" + model)))
    state.load_device_map(path)
    daemon = MixerDaemon(state, None)
    assert dispatch(client, monkeypatch, daemon, "panel", "--meters", "--json") == 0
    event = json.loads(capsys.readouterr().out)
    assert event["source"] == "daemon-cache" and event["hardware_observed"] is None
    values = event["snapshot"]
    assert {path for path in values if path.endswith("/Gain/value")} == {
        f"/devices/0/inputs/{i}/preamps/0/Gain/value" for i in range(inputs)}
    base = f"/devices/0/outputs/{monitor}"
    assert f"{base}/CRMonitorLevel/value" in values
    assert f"{base}/meters/1/MeterLevel/value" in values
    assert f"{base}/meters/2/MeterLevel/value" not in values


def panel_reply(*indices):
    pre = {"properties": {"Gain": {"value": None}}}
    row = {"children": {"preamps": {"children": {"3": pre}}}}
    tree = {"children": {"inputs": {"children": {"6": row}}}}
    return {"path": "/devices", "parameters": {"func_id": 1},
            "data": {"children": dict.fromkeys(indices, tree)}}


def test_panel_unknown(client, capsys):
    srv = Server(lambda c: [panel_reply("4")])
    assert run(client, srv, "panel") == 0
    out = capsys.readouterr().out
    assert "hardware observation unknown" in out
    assert "/devices/4/inputs/6/preamps/3 Gain=?" in out


@pytest.mark.parametrize("options", [[], ["--device", "7"]])
def test_panel_requires_unique_device(client, options):
    srv = Server(lambda c: [panel_reply("0", "4")])
    assert run(client, srv, "panel", *options) == 1
    assert len(srv.commands) == 1


def test_panel_watch_scoped_changes_and_eof(client, capsys):
    gain = "/devices/4/inputs/6/preamps/3/Gain/value"

    def reply(text):
        if text.startswith("get "):
            return [panel_reply("0", "4")]
        return [{"path": gain.replace("/devices/4", "/devices/0"), "data": 25},
                {"path": gain, "data": float("nan")}, {"path": gain, "data": 0}, None]

    srv = Server(reply)
    assert run(client, srv, "panel", "--device", "4", "--json", "--watch") == 1
    assert srv.commands[1:] == [f"subscribe {gain}"]
    result = capsys.readouterr()
    snapshot, update = map(json.loads, result.out.splitlines())
    assert snapshot["snapshot"] == {gain: None}
    assert update["changes"] == {gain: 0}
    assert "disconnected" in result.err


@pytest.mark.parametrize("target", ["", "/a b", "/a?func_id=1&func_id=2", "/a?func_id=bad"])
def test_invalid_set_rejected_before_connection(client, monkeypatch, target):
    monkeypatch.setattr(client, "Conn", lambda *args: pytest.fail("unexpected connection"))
    with pytest.raises(SystemExit) as exc:
        client.main(["set", target, "false"])
    assert exc.value.code == 2


def test_bad_panel_data_is_not_a_snapshot(client, capsys):
    srv = Server(lambda c: [{"path": "/devices", "parameters": {"func_id": 1}, "data": None}])
    assert run(client, srv, "panel", "--json") == 1
    assert not capsys.readouterr().out


def test_panel_omits_meters_by_default(client):
    tree = {"children": {"outputs": {"children": {"8": {
        "properties": {"CRMonitorLevel": {"value": -20}},
        "children": {"meters": {"children": {"0": {"properties": {
            "MeterLevel": {"value": float("-inf")}}}}}},
    }}}}}
    level = "/devices/5/outputs/8/CRMonitorLevel/value"
    meter = "/devices/5/outputs/8/meters/0/MeterLevel/value"
    assert client.panel_values(tree, "/devices/5", False) == {level: -20}
    assert client.panel_values(tree, "/devices/5", True) == {level: -20, meter: None}


def test_panel_watch_resets_snapshot_timeout(client, monkeypatch):
    sock = MagicMock()
    sock.recv.side_effect = [json.dumps(panel_reply("0")).encode() + b"\0", b""]
    monkeypatch.setattr(client.socket, "create_connection", lambda *a, **kw: sock)
    assert client.main(["--timeout", "2", "panel", "--watch"]) == 1
    calls = sock.method_calls
    subscribe = next(i for i, call in enumerate(calls)
                     if call[0] == "sendall" and call.args[0].startswith(b"subscribe "))
    assert calls[subscribe - 1][0] == "settimeout" and calls[subscribe - 1].args == (2,)


@pytest.fixture
def observer(tmp_path):
    from panel_readback import decode
    from test_panel_readback import TEXT
    from ua_mixer_daemon import PanelObserver

    source = SimpleNamespace(model="apollo-twin-mkii")
    source.sample = decode(TEXT.replace("80004000", "f0000000"))[1:]
    source.poll = lambda: source.sample
    daemon = PanelObserver(source, 0, tmp_path)
    assert daemon.refresh_panel()
    return daemon


def test_observer_panel_reports_only_fresh_marked_values(client, monkeypatch, capsys, observer):
    def progress(command):
        if command == "subscribe /MeterPulse/value":
            observer.refresh_panel()

    # A default in the map and an unmarked meter must stay out of the report.
    monitor = "/devices/0/outputs/4"
    observer.state.get_prop_dict(monitor + "/meters/2/MeterLevel").update(value=-14.0)
    hiz = "/devices/0/inputs/0/preamps/0/HiZ"
    observer.state.get_prop_dict(hiz).update(value=True, panel_readback=False)
    assert dispatch(client, monkeypatch, observer, "panel", "--meters", "--json",
                    after_send=progress) == 0
    event = json.loads(capsys.readouterr().out)
    assert event["source"] == "panel-readback" and event["hardware_observed"] is True
    values = event["snapshot"]
    assert values["/TalkbackOn/value"] is False
    assert values["/devices/0/AltMonSelection/value"] == 0
    assert values["/devices/0/DirectMonitor/value"] == "off"
    assert values["/devices/0/FrontPanelFocus/value"] == "input2"
    assert values["/devices/0/inputs/1/SelectedOnFront/value"] is True
    assert values["/devices/0/inputs/1/DirectMonitor/value"] == "off"
    assert values["/devices/0/inputs/1/IOType/value"] == "Line"
    assert values["/devices/0/inputs/0/preamps/0/48V/value"] is True
    assert values["/devices/0/inputs/0/meters/0/MeterLevel/value"] is None
    assert values[monitor + "/CRMonitorLevel/value"] == -96.0
    assert values[monitor + "/MixToMono/value"] is True
    assert values[monitor + "/meters/0/MeterLevel/value"] < 0
    assert values["/devices/0/outputs/5/CRMonitorLevel/value"] == -74.0
    assert values["/devices/0/outputs/5/SelectedOnFront/value"] is False
    assert monitor + "/meters/2/MeterLevel/value" not in values
    assert hiz + "/value" not in values
    assert not any(path.endswith("/Name/value") for path in values)


@pytest.mark.parametrize("stale", ["no progress", "offline", "missing marker", "bad marker",
                                   "bad readback marker", "restarted"])
def test_observer_panel_rejects_unconfirmed_readback(client, monkeypatch, capsys, observer, stale):
    def progress(command):
        if command != "subscribe /MeterPulse/value":
            return
        if stale == "no progress":
            return
        observer.refresh_panel()
        if stale == "offline":
            observer._publish("/devices/0/DeviceOnline", False)
        elif stale == "missing marker":
            observer.state.get_prop_dict("/devices/0/PanelReadOnly").pop("value")
        elif stale == "bad marker":
            observer.state.get_prop_dict("/devices/0/PanelReadOnly")["value"] = "true"
        elif stale == "bad readback marker":
            observer.state.get_prop_dict("/devices/0/DirectMonitor")["panel_readback"] = 1
        else:
            observer._publish("/MeterPulse", 0)

    assert dispatch(client, monkeypatch, observer, "panel", "--json", after_send=progress) == 1
    output = capsys.readouterr()
    assert not output.out
    assert "panel readback" in output.err


@pytest.mark.parametrize("name,value", [("PanelReadOnly", 1), ("DeviceOnline", 1),
                                        ("DeviceOnline", False)])
def test_observer_panel_rejects_bad_device_status_before_subscribing(
        client, monkeypatch, capsys, observer, name, value):
    observer.state.get_prop_dict("/devices/0/" + name)["value"] = value
    commands = []
    assert dispatch(client, monkeypatch, observer, "panel", "--json",
                    after_send=commands.append) == 1
    assert len(commands) == 1 and commands[0].startswith("get /devices?")
    output = capsys.readouterr()
    assert not output.out
    assert "invalid panel map" in output.err


def test_observer_panel_watch_rechecks_markers_and_omits_meters_by_default(
        client, monkeypatch, capsys, observer):
    route = "/devices/0/DirectMonitor"
    hp = "/devices/0/outputs/5/CRMonitorLevel"
    updates = 0

    def progress(command):
        nonlocal updates
        if command == "subscribe /MeterPulse/value":
            observer.refresh_panel()
        elif command.startswith("get /?"):
            updates += 1
            if updates == 1:
                observer.source.sample[0]["hp1_level_raw"] = 60
                observer.refresh_panel()
                observer.state.get_prop_dict(route).update(value="on", panel_readback=False)

    assert dispatch(client, monkeypatch, observer, "panel", "--watch", "--json",
                    after_send=progress) == 1
    result = capsys.readouterr()
    snapshot, update = map(json.loads, result.out.splitlines())
    assert snapshot["snapshot"][route + "/value"] == "off"
    assert "/meters/" not in result.out
    assert update["changes"] == {route + "/value": None, hp + "/value": -66.0}
    assert "heartbeat stopped or daemon disconnected" in result.err


def test_observer_panel_edit_is_refused(client, monkeypatch, capsys, observer):
    path = "/devices/0/outputs/5/CRMonitorLevel/value"
    assert dispatch(client, monkeypatch, observer, "set", path, "-4") == 1
    assert "read-only" in capsys.readouterr().out
    assert observer.state.get_value(path) == -74.0


@pytest.mark.parametrize("extra", [
    ["--watch", "--mute-on", "/x"], ["--device", "1", "--mute-on", "/x"],
    ["--mute-on", "relative"], ["--mute", "/x"], ["--mute-off", "/x"],
])
def test_mute_on_explicit_only(client, monkeypatch, extra):
    monkeypatch.setattr(client, "Conn", lambda *args: pytest.fail("unexpected connection"))
    with pytest.raises(SystemExit):
        client.main(["panel", *extra])
    with pytest.raises(SystemExit):
        client.main(["--host", "localhost", "panel", "--mute-on", "/x"])


@pytest.fixture
def mute_offer(observer, tmp_path):
    if not os.getuid():
        pytest.skip("local mute requires an unprivileged user")
    grant = dict(type="string", value="a" * 32 + " mute", panel_control=True,
                 panel_mute_only=True, panel_backend="twin-mkii-v1", readonly=True)
    observer.state.add_runtime_property("/devices/0/PanelControls", grant)
    observer.state.get_prop_dict("/devices/0/PanelControls").update(grant)
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(tmp_path / "owner.sock"))
        listener.listen()
        yield listener, observer.state.get_prop_dict("/devices/0/PanelControls")


@pytest.mark.parametrize("reply,actual,outcome", [
    (b"applied ", True, "confirmed"), (b"applied ", False, "unknown"),
    (b"applied ", 1, "unknown"), (b"declined ", False, "declined"),
    (b"", True, "unknown"), (b"wrong token", True, "unknown"),
    (b"extra bytes", True, "unknown"), (b"applied ", None, "unknown"),
])
def test_mute_on_requires_exact_receipt_and_fresh_readback(
        client, monkeypatch, capsys, observer, mute_offer, reply, actual, outcome):
    listener, grant = mute_offer
    lines = []
    commands = []

    def owner():
        with listener.accept()[0] as peer:
            with peer.makefile("rb") as stream:
                lines.append(stream.read())
            grant["value"] = ""
            if actual is not None:
                observer.source.sample[0]["monitor_mute"] = actual
                observer.refresh_panel()
            if reply == b"wrong token":
                peer.sendall(b"applied " + lines[0].replace(b"a", b"b"))
            elif reply == b"extra bytes":
                peer.sendall(b"applied " + lines[0] + b"\n")
            elif reply:
                peer.sendall(reply + lines[0])

    def progress(command):
        commands.append(command)
        if command == "subscribe /MeterPulse/value":
            observer.refresh_panel()

    worker = threading.Thread(target=owner, daemon=True)
    worker.start()
    code = dispatch(client, monkeypatch, observer, "--host", "127.0.0.1", "panel",
                    "--mute-on", listener.getsockname(), "--json", after_send=progress)
    worker.join(1)
    assert lines == [b"a" * 32 + b" mute 1\n"]
    assert all(c.startswith(("get /?", "subscribe ")) for c in commands)
    record = json.loads(capsys.readouterr().out)
    assert record["result"] == outcome and code == int(outcome != "confirmed")
    if reply == b"applied " and type(actual) is bool:
        assert record["snapshot"] == {"/devices/0/outputs/4/Mute/value": actual}
        assert commands[-1].endswith("&func_id=2")
    else:
        assert record["snapshot"] == {}


@pytest.mark.parametrize("override", [
    "public", "root peer", "other peer", "wrong device", "cached mute", "already muted",
    {"type": "bool"}, {"panel_control": 1}, {"panel_backend": "other"}, {"panel_mute_only": 1},
    {"readonly": 1}, {"value": "A" * 32 + " mute"}, {"value": ""},
    {"value": "a" * 32 + " mute\n"}, {"value": "a" * 32 + " mute level"},
])
def test_mute_on_rejects_bad_offer(client, monkeypatch, capsys, observer, mute_offer, override, tmp_path):
    listener, grant = mute_offer
    if override == "public":
        tmp_path.chmod(0o750)
    elif override in ("root peer", "other peer"):
        uid = 0 if override == "root peer" else os.getuid() + 1
        monkeypatch.setattr(client, "struct", SimpleNamespace(unpack=lambda *args: (1, uid, 1)))
    elif override == "wrong device":
        observer.state.get_prop_dict("/devices/0/DeviceTypeID")["value"] = "Apollo x4"
    elif override == "cached mute":
        observer.state.get_prop_dict("/devices/0/outputs/4/Mute")["panel_readback"] = False
    elif override == "already muted":
        observer.source.sample[0]["monitor_mute"] = True
    else:
        grant.update(override)

    def progress(command):
        if command == "subscribe /MeterPulse/value":
            observer.refresh_panel()

    assert dispatch(client, monkeypatch, observer, "panel", "--mute-on", listener.getsockname(),
                    "--json", after_send=progress) == 1
    assert json.loads(capsys.readouterr().out)["result"] == "unavailable"
    listener.setblocking(False)
    if override in ("root peer", "other peer"):
        with listener.accept()[0] as peer:
            assert peer.recv(1) == b""
    else:
        with pytest.raises(BlockingIOError):
            listener.accept()


@pytest.fixture
def native_plugin():
    from test_plugin_native import model, SLOT, FIELD, Coupled
    from ua_mixer_daemon import MixerDaemon

    state, helper, _, provider, _, tx = model(provider_class=Coupled)
    daemon = MixerDaemon(state, None, helper_tree=helper, plugin_transactions=tx)
    daemon._publish_license("/devices/0/DeviceOnline", True, "bool")
    assert tx.load(SLOT, provider.name).committed
    return daemon, SLOT + "/" + FIELD, state.get_value(SLOT + "/PluginLoadId")


def test_guarded_plugin_readback(client, native_plugin, monkeypatch, capsys):
    daemon, path, load = native_plugin
    assert dispatch(client, monkeypatch, daemon, "get", "--plugin", path) == 0
    before = json.loads(capsys.readouterr().out)
    assert before["PluginLoadId"] == load
    assert before["NormalizedValue"] == .5
    assert before["Name"] == "Synthetic" and before["EffectName"] == "synthetic"
    sent = []
    assert dispatch(client, monkeypatch, daemon, "set", "--if-plugin", load, path,
                    "0.701", after_send=sent.append) == 0
    assert len(sent) == 3 and sent[0] != sent[2]
    assert sent[1] == f"set {path}?if_plugin={load}&func_id=1 0.701"
    assert json.loads(capsys.readouterr().out) == dict(before, NormalizedValue=.7, StringValue="70")


@pytest.mark.parametrize("reason", ["offline", "disabled", "empty", "older", "mismatch", "missing"])
def test_manual_guard_requires_live_snapshot(client, native_plugin, capsys, reason):
    daemon, path, load = native_plugin
    slot = path.split("/parameters")[0]
    state = daemon.state
    if reason == "offline":
        daemon._publish_license("/devices/0/DeviceOnline", False, "bool")
    elif reason == "disabled":
        daemon._publish_license("/NativePluginHosting", False, "bool")
    elif reason == "empty":
        state.get_prop_dict(slot + "/Power")["value"] = False
    elif reason == "older":
        state.get_prop_dict(slot + "/PluginLoadId").clear()
    elif reason == "mismatch":
        load = "0" * 32
    else:
        path = path.replace("/parameters/0", "/parameters/100")
    srv = Server(lambda cmd: [{"path": "/", "parameters": {"func_id": 8},
                               "data": state.get("/", recursive=True)}])
    assert run(client, srv, "set", f"{path}/value?if_plugin={load}&func_id=7", "0.4") == 1
    assert len(srv.commands) == 1 and srv.commands[0].startswith("get /?")
    assert not capsys.readouterr().out


@pytest.mark.parametrize("reason", ["openapollo.stale_plugin", "openapollo.superseded",
                                     "reloaded", "untagged"])
def test_failed_guard_never_retries_or_prints_echo(client, native_plugin, capsys, reason):
    daemon, path, load = native_plugin
    path += "/value"
    target = f"{path}?if_plugin={load}&func_id=7"

    def reply(cmd):
        if cmd.startswith("set "):
            params = {"func_id": 7, "if_plugin": load}
            if reason.startswith("openapollo."):
                return [{"path": path, "parameters": params, "error": reason}]
            if reason == "untagged":
                return [{"path": path, "data": .4}, None]
            daemon.state.get_prop_dict(path.split("/parameters")[0] + "/PluginLoadId")["value"] = "0" * 32
            return [{"path": path, "parameters": params, "data": .4}]
        tag = int(cmd.split("func_id=")[1])
        return [{"path": "/", "parameters": {"func_id": tag}, "data": daemon.state.get("/", recursive=True)}]

    srv = Server(reply)
    assert run(client, srv, "set", target, "0.4") == 1
    result = capsys.readouterr()
    assert not result.out and result.err
    if reason.startswith("openapollo."):
        assert reason in result.err
    assert [cmd for cmd in srv.commands if cmd.startswith("set ")] == [f"set {target} 0.4"]
    assert len(srv.commands) == (3 if reason == "reloaded" else 2)


@pytest.mark.parametrize("suffix,value", [
    ("?if_plugin=", "0"), ("?if_plugin=wrong", "0"),
    ("?if_plugin={id}&if_plugin={id}", "0"), ("?if_plugin={id}", "nan"),
    ("?if_plugin={id}", "1.1"), ("/Power?if_plugin={id}", "0"),
])
def test_bad_guard_rejected_before_connection(client, monkeypatch, suffix, value):
    monkeypatch.setattr(client, "Conn", lambda *_: pytest.fail("unexpected connection"))
    path = "/devices/0/inputs/2/effects/0/parameters/0/NormalizedValue"
    with pytest.raises(SystemExit) as exc:
        client.main(["set", path + suffix.format(id="a" * 32), value])
    assert exc.value.code == 2


def test_guard_option_and_query_cannot_be_combined(client, monkeypatch):
    monkeypatch.setattr(client, "Conn", lambda *_: pytest.fail("unexpected connection"))
    path = "/devices/0/inputs/2/effects/0/parameters/0/NormalizedValue"
    load = "a" * 32
    with pytest.raises(SystemExit) as exc:
        client.main(["set", "--if-plugin", load, f"{path}?if_plugin={load}", "0.5"])
    assert exc.value.code == 2


@pytest.mark.parametrize("options", [[], ["--plugin"]])
def test_plugin_get_never_silently_ignores_a_guard(client, monkeypatch, options):
    monkeypatch.setattr(client, "Conn", lambda *_: pytest.fail("unexpected connection"))
    path = "/devices/0/inputs/2/effects/0/parameters/0/NormalizedValue"
    with pytest.raises(SystemExit) as exc:
        client.main(["get", *options, f"{path}?if_plugin={'a' * 32}"])
    assert exc.value.code == 2
