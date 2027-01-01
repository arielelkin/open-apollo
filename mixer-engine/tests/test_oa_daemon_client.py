"""tools/oa-daemon-client.py against a scripted NUL-framed server."""

import importlib.util
import json
import socket
import threading
from contextlib import nullcontext
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock

import pytest

from conftest import ENGINE_DIR

TOOL = ENGINE_DIR.parent / "tools" / "oa-daemon-client.py"


@pytest.fixture(scope="module")
def client():
    spec = importlib.util.spec_from_file_location("oa_daemon_client", TOOL)
    mod = importlib.util.module_from_spec(spec)
    with pytest.MonkeyPatch.context() as patch:
        patch.syspath_prepend(str(TOOL.parent))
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
                        conn.sendall(json.dumps(msg).encode() + b"\0")
        self.sock.close()


def run(client, server, *argv):
    return client.main(["--port", str(server.port), "--timeout", "0.3",
                        *argv])


@pytest.mark.parametrize("command", [("get", "/a"), ("set", "/a", "1"), ("watch", "/a")])
def test_default_and_alternate_ports(client, monkeypatch, command):
    seen = []

    def connect(host, port, timeout):
        seen.append(port)
        raise OSError("offline")

    monkeypatch.setattr(client, "Conn", connect)
    monkeypatch.delenv("OA_DAEMON_PORT", raising=False)
    assert client.main(command) == 2
    monkeypatch.setenv("OA_DAEMON_PORT", "4711")
    assert client.main(command) == 2
    assert client.main(("--port", "4810", *command)) == 2
    assert seen == [4710, 4711, 4810]


@pytest.mark.parametrize("operation,reply,success", [
    ("status", "off", True), ("off", "off", True), ("on", "on", True),
    ("status", "unknown", False), ("on", "off", False), ("off", "changing", False)])
def test_direct(client, capsys, operation, reply, success):
    path = "/devices/0/DirectMonitor/value"
    srv = Server(lambda c: [{"path": path, "data": "on"},
                            {"path": path, "data": reply, "parameters": {"func_id": 1}}])
    assert run(client, srv, "direct", operation) == (0 if success else 1)
    assert f"Direct monitoring {reply.upper()} (analog inputs to the monitor mix)" in capsys.readouterr().out
    expected = f"get {path}?func_id=1" if operation == "status" else f"set {path}?func_id=1 {operation}"
    assert srv.commands == [expected]


@pytest.mark.parametrize("operation", ["status", "on", "off"])
def test_monitor_by_input(client, capsys, operation):
    path = "/devices/0/inputs/1/DirectMonitor/value"
    value = "off" if operation == "status" else operation
    server = Server(lambda cmd: [{"path": path, "data": value, "parameters": {"func_id": 1}}])
    assert run(client, server, "direct", "--input", "2", operation) == 0
    assert f"Input 2 monitor {value.upper()}" in capsys.readouterr().out
    expected = f"get {path}?func_id=1" if operation == "status" else f"set {path}?func_id=1 {value}"
    assert server.commands == [expected]


@pytest.mark.parametrize("operation", ["monitor", "mute", "direct"])
def test_missing_input_send_receipt_covers_both_outputs(client, monkeypatch, capsys, operation):
    sock = MagicMock()
    peer = sock.return_value.__enter__.return_value
    peer.getsockopt.return_value = client.struct.pack("3i", 1, 1000, 1000)
    peer.recv.return_value = b""
    monkeypatch.setattr(client.socket, "socket", sock)
    monkeypatch.setattr(client.os, "getuid", lambda: 1000)
    args = SimpleNamespace(verb="input", operation=operation, socket="local", timeout=1)
    assert client.accept_offer(args, "request", None) == 1
    error = capsys.readouterr().err
    assert "Mute MON" in error and "lower HP" in error
    peer.sendall.assert_called_once_with(b"request\n")


def test_direct_row_requires_capability(client):
    tree = {"children": {}, "properties": {"DirectMonitor": {"value": "unknown"},
                                          "AltMonSelection": {"value": 0}}}
    assert not list(client.panel_paths(tree))
    tree["properties"]["DirectMonitorAvailable"] = {"value": True}
    assert list(client.panel_paths(tree)) == [
        ("/devices/0", "Mixer", ["/devices/0/DirectMonitor/value"])]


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


@pytest.mark.parametrize("path", ["", "/a b", "/a?func_id=4"])
def test_invalid_control_path_cannot_be_sent(client, path):
    with pytest.raises(SystemExit) as exc:
        client.main(["set", path, "false"])
    assert exc.value.code == 2


def test_watch_subscribes_to_every_path_and_prints_pushes(client, capsys):
    srv = Server(lambda c: [{"path": c.split()[1], "data": 0}])
    assert run(client, srv, "watch", "--for", "0.4", "/x", "/y") == 0
    assert srv.commands == ["subscribe /x", "subscribe /y"]
    out = capsys.readouterr().out
    assert '"path":"/x"' in out and '"path":"/y"' in out


def test_watch_json_preserves_initial_values_and_changes(client, capsys):
    events = [{"path": "/x", "data": None}, {"path": "/x", "data": False},
              {"path": "/y", "data": {"name": "a\nb"}, "parameters": {"id": 3}}]
    srv = Server(lambda cmd: events[:2] if cmd == "subscribe /x" else events[2:])
    assert run(client, srv, "watch", "--json", "--for", ".3", "/x", "/y?recursive=1") == 0
    assert srv.commands == ["subscribe /x", "subscribe /y?recursive=1"]
    assert [json.loads(line) for line in capsys.readouterr().out.splitlines()] == events


@pytest.mark.parametrize("event", ["bad frame", {"path": "/x", "data": float("nan")},
                                   {"path": "/x", "error": "refused"}])
def test_watch_json_errors(client, capsys, event):
    assert run(client, Server(lambda cmd: [event]), "watch", "--json", "--for", "1", "/x") == 1
    out = capsys.readouterr().out
    if isinstance(event, dict) and "error" in event:
        assert json.loads(out) == event
    else:
        assert not out


def test_watch_json_disconnect(client, capsys):
    class EndAfterPush(Server):
        def run(self):
            with self.sock:
                conn, _ = self.sock.accept()
                with conn:
                    while conn.recv(1) not in (b"", b"\0"):
                        pass
                    conn.sendall(b'{"path":"/x","data":1}\0')

    assert run(client, EndAfterPush(None), "watch", "--json", "--for", "2", "/x") == 1
    output = capsys.readouterr()
    assert json.loads(output.out) == {"path": "/x", "data": 1}
    assert "disconnected" in output.err


@pytest.mark.parametrize("args", [("",), ("relative",), ("/a", "/bad path"),
                                  ("--for", "0", "/x"), ("--for", "-1", "/x"),
                                  ("--for", "nan", "/x"), ("--for", "inf", "/x")])
def test_bad_json_watch_options(client, args, monkeypatch):
    monkeypatch.setattr(client, "Conn", lambda *_: pytest.fail("unexpected connection"))
    with pytest.raises(SystemExit) as exc:
        client.main(["watch", "--json", *args])
    assert exc.value.code == 2


def test_connection_refused_exits_2(client, capsys):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    assert client.main(["--port", str(port), "get", "/a"]) == 2
    assert "cannot connect" in capsys.readouterr().err


def panel_root(tree):
    return {"children": {"devices": {"children": {"0": tree}}}}


def panel_reply(cmd):
    if cmd.startswith("get "):
        monitor = {"properties": {"Name": {"value": "MONITOR"}, "Mute": {},
                                  "CRMonitorLevel": {}}}
        outputs = {"children": {"4": monitor}}
        return [{"path": "/", "data": panel_root({"children": {"outputs": outputs}})}]
    path = cmd.split()[1]
    return [{"path": path, "data": path.endswith("DeviceOnline/value")}]


def test_panel_last_change_is_sent_even_when_meters_stop(client, capsys):
    def reply(cmd):
        result = panel_reply(cmd)
        if cmd.endswith("Mute/value"):
            result.append(dict(result[0], data=True))
        return result

    srv = Server(reply)
    assert run(client, srv, "panel", "--watch", "--json", "--for", ".5") == 0
    updates = [json.loads(row) for row in capsys.readouterr().out.splitlines()]
    assert updates[-1]["/devices/0/outputs/4/Mute/value"] is True


@pytest.mark.parametrize("verb", ["watch", "panel"])
def test_json_watch_reader_failure_ends_subscription_without_reconnecting(client, monkeypatch, capsys, verb):
    emitter = MagicMock(return_value=False)
    monkeypatch.setattr(client.oa_fx, "emit_event", emitter)
    if verb == "panel":
        result = run(client, Server(panel_reply), "panel", "--watch", "--json", "--for", ".3")
    else:
        result = run(client, Server(lambda c: [{"path": "/x", "data": 1}]), "watch", "--json", "/x")
    assert result == 1
    emitter.assert_called_once()
    assert not capsys.readouterr().err


def test_panel_detects_disconnect(client, capsys):
    def reply(cmd):
        result = panel_reply(cmd)
        if cmd.endswith("Mute/value"):
            result.insert(0, {"path": "/devices/0/DeviceOnline/value", "data": False})
        return result

    assert run(client, Server(reply), "panel") == 1
    assert "disconnected" in capsys.readouterr().err


@pytest.mark.parametrize("args", [("--initial-only",), ("--watch", "--for", "nan"),
                                  ("--watch", "--for", "inf")])
def test_bad_panel_watch_options(client, args):
    with pytest.raises(SystemExit) as exc:
        client.main(["panel", *args])
    assert exc.value.code == 2


def test_panel_detects_early_eof(client, capsys):
    class EndAfterSubscription(Server):
        def run(self):
            conn, _ = self.sock.accept()
            with conn, conn.makefile("rb") as stream:
                for _ in range(4):
                    cmd = bytearray()
                    while (ch := stream.read(1)) not in (b"", b"\0"):
                        cmd.extend(ch)
                    for msg in panel_reply(cmd.decode()):
                        conn.sendall(json.dumps(msg).encode() + b"\0")
            self.sock.close()

    assert run(client, EndAfterSubscription(None), "panel", "--watch", "--for", "10") == 1
    assert "disconnected" in capsys.readouterr().err


def test_observer_publishes_only_complete_generations(client, capsys, monkeypatch):
    from types import SimpleNamespace
    pulse = "/MeterPulse/value"
    a, b = [f"/devices/0/inputs/{i}/SelectedOnFront/value" for i in range(2)]
    now = [0.]
    monkeypatch.setattr(client, "time", SimpleNamespace(monotonic=lambda: now[0]))

    def prop():
        return {"panel_readback": True}

    def strip():
        return {"properties": {"SelectedOnFront": prop()},
                "children": {"preamps": {"children": {"0": {"properties": {"Gain": prop()}}}}}}

    tree = {"properties": {"PanelReadOnly": {"value": True}},
            "children": {"inputs": {"children": {"0": strip(), "1": strip()}}}}

    class Live:
        eof = False

        def __init__(self, ticks):
            self.events = [(0, "/", panel_root(tree))]
            self.ticks = ticks

        def send(self, command):
            if command.startswith("subscribe "):
                path = command.split()[1]
                data = 1 if path == pulse else (path == a or path.endswith("DeviceOnline/value"))
                self.events.append((0, path, data))

        def messages(self, timeout, total):
            if not self.events and self.ticks:
                self.events, self.ticks = self.ticks, []
            if not self.events:
                now[0] += timeout
                return
            t, path, data = self.events.pop(0)
            now[0] = t
            yield {"path": path, "data": data}

    opts = SimpleNamespace(timeout=3, duration=1, watch=True, observer=True, json=True)
    stream = Live([(.05, pulse, 2), (.3, a, False), (.31, b, True), (.32, pulse, 3),
                   (.9, a, True)])  # partial sample just before the deadline
    assert client.cmd_panel(stream, opts) == 0
    updates = [json.loads(row) for row in capsys.readouterr().out.splitlines()]
    assert [(row[a], row[b]) for row in updates] == [(True, False), (False, True)]
    # A supervisor needs one complete snapshot and continuous fault detection.
    opts.initial_only = True
    for event, error in (([], "heartbeat stopped"), ([(.6, pulse, 1)], "heartbeat restarted"),
                         ([(.7, "/devices/0/DeviceOnline/value", False)], "disconnected")):
        now[0] = 0.
        opts.duration = 4.
        stream = Live([(.05, pulse, 2), (.3, a, False), (.31, b, True), (.32, pulse, 3)] + event)
        assert client.cmd_panel(stream, opts) == 1
        output = capsys.readouterr()
        assert [json.loads(row) for row in output.out.splitlines()] == updates[:1]
        assert error in output.err
    opts.initial_only = False
    for watch in (False, True):
        now[0] = 0.
        opts.watch, opts.duration = watch, None
        # Traffic, including a repeated counter, cannot keep a stalled panel alive.
        stream = Live([(1., pulse, 1), (1.5, b, True)])
        assert client.cmd_panel(stream, opts) == 1
        output = capsys.readouterr()
        assert not output.out and "heartbeat stopped" in output.err


def test_stereo_meter_view(client):
    meter = {"properties": {"MeterLevel": {}, "MeterPeakLevel": {}, "MeterClip": {}}}
    output = {"properties": {"Name": {"value": "MONITOR"}, "Mute": {}, "CRMonitorLevel": {},
                             "SelectedOnFront": {}, "DimOn": {}, "MixToMono": {}},
              "children": {"meters": {"children": {str(i): meter for i in range(16)}}}}
    tree = {"children": {"outputs": {"children": {"4": output}}}}
    _, _, plain = next(client.panel_paths(tree))
    assert sum(p.endswith("/MeterLevel/value") for p in plain) == 16
    assert not any(p.endswith(("/MeterPeakLevel/value", "/MeterClip/value")) for p in plain)
    rows = list(client.panel_paths(tree, meters=True))
    base, _, paths = rows[0]
    assert sum(p.endswith("/MeterLevel/value") for p in paths) == 2
    values = {p: None for p in paths}
    values.update({base + "/CRMonitorLevel/value": -54., base + "/Mute/value": True,
                   base + "/DimOn/value": False,
                   base + "/SelectedOnFront/value": True,
                   base + "/meters/0/MeterLevel/value": -6.,
                   base + "/meters/0/MeterPeakLevel/value": 0.,
                   base + "/meters/0/MeterClip/value": True})
    text = "\n".join(client.meter_lines(rows, values))
    assert "*MONITOR" in text and "-54 dB Mute ON Dim OFF Mono ?" in text
    assert "#" * 27 + "..." in text and "peak   0.0" in text and "CLIP" in text
    assert "Left    -6.0" in text and "Right  unavailable" in text
    values[base + "/meters/0/MeterLevel/value"] = None
    gap = "\n".join(client.meter_lines(rows, values))
    assert "CLIP" not in gap and "peak" not in gap and "#" not in gap


def test_meter_view_shows_one_mono_channel_and_actual_switch_states(client):
    base = "/devices/0/inputs/0"
    values = {base + "/DirectMonitor/value": None, base + "/IOType/value": "Line",
              base + "/preamps/0/48V/value": False, base + "/preamps/0/Phase/value": True,
              base + "/preamps/0/Pad/value": True,
              base + "/preamps/0/LowCut/value": False, base + "/Stereo/value": None,
              base + "/meters/0/MeterLevel/value": -9.}
    rows = [(base, "Analog 1", list(values))]
    text = "\n".join(client.meter_lines(rows, values))
    assert "48V OFF  Pad ON" in text and "Mic Pad" not in text
    text = "\n".join(client.meter_lines(rows, values, stored_mic=True))
    assert "Monitor UNKNOWN Line" in text and "Input   -9.0" in text
    assert "Mic 48V OFF  Mic Pad ON  HPF OFF  Invert ON  Link ?" in text
    assert "Left" not in text and "Right" not in text
    for mode in ("Mic", "Hi-Z"):
        values[base + "/IOType/value"] = mode
        text = "\n".join(client.meter_lines(rows, values, stored_mic=True))
        if mode == "Mic":
            assert "48V OFF  Pad ON" in text and "Mic 48V" not in text
        else:
            assert "Mic 48V OFF  Mic Pad ON" in text


@pytest.mark.parametrize("stored", ["Mic", "Line"])
def test_twin_meter_prefers_the_active_front_jack(client, stored):
    base = "/devices/0/inputs/0"
    values = {base + "/IOType/value": stored, base + "/preamps/0/HiZ/value": True,
              base + "/preamps/0/48V/value": False}
    rows = [(base, "Analog 1", list(values))]
    text = list(client.meter_lines(rows, values, stored_mic=True))
    assert text[1].endswith("Hi-Z") and "Mic 48V OFF" in text[2]
    assert list(client.meter_lines(rows, values))[1].endswith(stored)
    values[base + "/preamps/0/HiZ/value"] = False
    assert list(client.meter_lines(rows, values, stored_mic=True))[1].endswith(stored)
    for unknown in (None, 0, "false"):
        values[base + "/preamps/0/HiZ/value"] = unknown
        text = list(client.meter_lines(rows, values, stored_mic=True))
        assert "Source unavailable" in text[1] and stored not in text[1]
        assert "Mic 48V OFF" in text[2]
    values[base + "/preamps/0/HiZ/value"] = False
    values[base + "/IOType/value"] = None
    assert "Source unavailable" in list(client.meter_lines(rows, values, stored_mic=True))[1]


TOKEN = "a" * 32


def control_map(grant, *, focus="monitor", hp=-96, mon=-96, mute=True, sources=("Line", "Line"),
                linked=(False, False), pad=False, gains=(39., 39.)):
    def fields(**values):
        return {key: {"panel_readback": True, "value": v} for key, v in values.items()}

    inputs = {}
    for i in range(2):
        pre = fields(Gain=gains[i], Pad=pad, LowCut=False, Phase=False, **{"48V": False})
        if i == 0:
            pre.update(fields(HiZ=False))
        inputs[str(i)] = {
            "properties": fields(IOType=sources[i], Stereo=linked[i], DirectMonitor="off"),
            "children": {"preamps": {"children": {"0": {"properties": pre}}}},
        }
    outputs = {"4": {"properties": fields(CRMonitorLevel=mon, Mute=mute, DimOn=False, MixToMono=False)},
               "8": {"properties": fields(CRMonitorLevel=hp)}}
    props = fields(FrontPanelFocus=focus, DirectMonitor="off", AltMonSelection=0,
                   PanelReadOnly=True, DeviceOnline=True)
    props["DeviceTypeID"] = {"value": "Apollo Twin MkII"}
    props["PanelControls"] = {"panel_control": True, "value": f"{TOKEN} {grant}"}
    return {"properties": props, "children": {"inputs": {"children": inputs},
                                              "outputs": {"children": outputs}}}


def control_command(client, monkeypatch, tree, command, result=None):
    """Run the CLI with both the observer and the private socket replaced."""
    requests, writes = [], []

    def replies(timeout, total):
        path = requests[-1].split()[1].split("?")[0]
        yield {"path": path, "parameters": {"func_id": len(requests)},
               "data": tree if len(requests) == 1 else result}

    conn = SimpleNamespace(sock=nullcontext(), send=requests.append, messages=replies)
    monkeypatch.setattr(client, "Conn", lambda *_: conn)
    monkeypatch.setattr(client, "accept_offer", lambda args, line, confirmation: writes.append(line) or 0)
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/unused")
    status = client.main(["--host", "127.0.0.1", *command.split()])
    return status, writes, requests


@pytest.mark.parametrize("case,result,reads,writes", [
    ("matched", "confirmed", 2, 1),
    ("supervised", "confirmed", 1, 1),
    ("wrong_tag", "unknown", 2, 1),
    ("wrong_value", "unknown", 2, 1),
    ("read_error", "unknown", 2, 1),
    ("lost_receipt", "unknown", 1, 1),
    ("superseded", "changed", 1, 1),
    ("closed_stderr", "changed", 1, 1),
    ("owner_declined", "declined", 1, 1),
    ("unoffered", "declined", 1, 0),
    ("offline", "unavailable", 1, 0),
])
def test_monitor_json_result(client, monkeypatch, capsys, case, result, reads, writes):
    tree = control_map("desktop3 mute" if case != "unoffered" else "desktop3 mono")
    offer = f"{TOKEN} mute 0"
    if case == "offline":
        tree["properties"]["DeviceOnline"]["value"] = False
    elif case == "supervised":
        offer = f"{TOKEN} 0 1 0 0"
        props = tree["properties"]
        props["PanelMonitorOffer"] = props.pop("PanelControls")
        props["PanelMonitorOffer"]["value"] = offer
    requests = []

    def replies(*_):
        if len(requests) == 1:
            yield dict(path="/devices/0", parameters=dict(func_id=1), data=tree)
        else:
            if case == "read_error":
                raise OSError("observer disconnected")
            yield dict(path="/devices/0/outputs/4/Mute/value",
                       parameters=dict(func_id=1 if case == "wrong_tag" else 2),
                       data=case == "wrong_value")

    conn = SimpleNamespace(sock=nullcontext(), send=requests.append, messages=replies)
    monkeypatch.setattr(client, "Conn", lambda *_: conn)
    monkeypatch.setattr(client.os, "getuid", lambda: 1000)
    sock = MagicMock()
    peer = sock.return_value.__enter__.return_value
    peer.getsockopt.return_value = client.struct.pack("3i", 1, 1000, 1000)
    receipt = {"supervised": "verified", "superseded": "changed", "closed_stderr": "changed",
               "owner_declined": "declined"}.get(case, "applied")
    peer.recv.side_effect = [b""] if case == "lost_receipt" else [f"{receipt} {offer}\n".encode(), b""]
    monkeypatch.setattr(client.socket, "socket", sock)
    if case == "closed_stderr":
        stream = MagicMock()
        stream.write.side_effect = BrokenPipeError()
        monkeypatch.setattr(client.sys, "stderr", stream)
    assert client.main("monitor --json --socket /unused mute off".split()) == (result != "confirmed")
    out, err = capsys.readouterr()
    assert json.loads(out) == dict(result=result, control="monitor", operation="mute", requested="off")
    assert bool(err) == (result != "confirmed" and case != "closed_stderr")
    if result in ("unknown", "changed") and case != "closed_stderr":
        assert "Do not retry" in err
    assert len(requests) == reads
    if writes:
        peer.sendall.assert_called_once_with(f"{offer}\n".encode())
    else:
        sock.assert_not_called()


def test_monitor_text_connection_failure_after_dispatch(client, monkeypatch, capsys):
    requests = []

    def replies(*_):
        if len(requests) == 1:
            yield dict(path="/devices/0", parameters=dict(func_id=1), data=control_map("desktop3 mute"))
        else:
            raise OSError("observer disconnected")

    conn = SimpleNamespace(sock=nullcontext(), send=requests.append, messages=replies)
    monkeypatch.setattr(client, "Conn", lambda *_: conn)
    accept_offer = MagicMock(return_value=0)
    monkeypatch.setattr(client, "accept_offer", accept_offer)
    assert client.main("monitor --socket /unused mute off".split()) == 1
    accept_offer.assert_called_once_with(ANY, f"{TOKEN} mute 0", None)
    out, err = capsys.readouterr()
    assert not out
    assert "observer disconnected" in err
    assert "Check the hardware. Do not retry." in err


@pytest.mark.parametrize("fresh", [True, False])
def test_input_json_result_requires_fresh_readback(client, monkeypatch, capsys, fresh):
    tree = control_map("desktop3 gain1")
    after = deepcopy(tree)
    first_input_and_monitor_fields(after)["Gain"]["value"] = 40
    if fresh:
        after["properties"]["PanelControls"]["value"] = "b" * 32 + " desktop3 gain1"
    result = "confirmed" if fresh else "unknown"
    status, writes, reads = control_command(client, monkeypatch, tree, "input --json 1 gain 40", after)
    assert (status, writes, len(reads)) == (int(not fresh), [f"{TOKEN} gain1 40"], 2)
    out, err = capsys.readouterr()
    assert json.loads(out) == dict(result=result, control="input", input=1, operation="gain", requested=40)
    assert bool(err) == (not fresh)


def test_input_json_connection_failure(client, monkeypatch, capsys):
    monkeypatch.setattr(client, "Conn", MagicMock(side_effect=OSError("offline")))
    assert client.main("input --json --socket /unused 2 phase on".split()) == 2
    out, err = capsys.readouterr()
    assert json.loads(out) == dict(result="unavailable", control="input", input=2, operation="phase", requested="on")
    assert "cannot connect" in err


def test_cli_discovers_only_desktop_socket_basenames(client, monkeypatch):
    tree = control_map("mute")
    prop = tree["properties"]["PanelControls"]
    for bad in ("/tmp/m-123456789abc.sock", "../m-123456789abc.sock", "monitor.sock", None, True):
        prop["panel_socket"] = bad
        assert control_command(client, monkeypatch, tree, "monitor mute off", False)[:2] == (1, [])
    prop["panel_socket"] = "m-123456789abc.sock"
    conn = SimpleNamespace(sock=nullcontext(), send=lambda req: None)
    monkeypatch.setattr(client, "Conn", lambda *_: conn)
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/test")
    paths = []
    monkeypatch.setattr(client, "accept_offer", lambda args, *rest: paths.append(args.socket) or 1)
    conn.messages = lambda *_: iter([dict(path="/devices/0", parameters=dict(func_id=1), data=tree)])
    for flags in ([], ["--socket", "/other/monitor.sock"]):
        assert client.main(["monitor", *flags, "mute", "off"]) == 1
    del prop["panel_socket"]
    assert client.main(["monitor", "mute", "off"]) == 1
    assert paths == ["/run/user/test/open-apollo/m-123456789abc.sock", "/other/monitor.sock",
                     "/run/user/test/open-apollo/monitor.sock"]


def first_input_and_monitor_fields(tree):
    first = tree["children"]["inputs"]["children"]["0"]
    preamp = first["children"]["preamps"]["children"]["0"]["properties"]
    monitor = tree["children"]["outputs"]["children"]["4"]["properties"]
    return {**preamp, **monitor, **first["properties"]}


@pytest.mark.parametrize("names", [
    "desktop3", "mute desktop3", "desktop3 desktop3 mute", "desktop3 hp hpmax148",
    "desktop3 gain1 line1max39 line2max39", "desktop3 hp hp", "desktop3 micline1 micline1",
    "desktop3 micline3", "desktop3 micline2 hpmax12", "desktop3 micline1 line1max39 line2max39",
    "desktop3 micpad2", "desktop3 link link", "desktop3 link micgain1", "desktop3 level ", "desktop3 mono unknown",
    "desktop3 gain1 hpf1 micpad1", "desktop3 hpf1 phase1 micpad1",
    "desktop3 gain1 phase1 micpad1", "desktop3 gain1 hpf1 phase1 micpad2",
    "micgain1", "hp micgain2", "gain1 line1max39 line2max39 micgain2",
    "desktop3 micgain", "desktop3 micgain3", "desktop3 micgain01", "desktop3 micgain2 micgain2",
    "desktop3 micgain1 gain1", "desktop3 hpf2 micgain2", "desktop3 micgain1 phase1",
    "desktop3 micgain2 micpad2", "desktop3 micgain1 gain1 hpf1 phase1 micpad1",
    "desktop3 micgain1 hpf1 phase1 micpad1 micline2", "desktop3 micgain1 micpad1 micline1",
    "desktop3 micgain1 hpf1 phase1 micpad1 micgain2", "desktop3 micgain1 hpf1 phase1 micpad1 micline1 link",
    "desktop3 micgain1 hpf1 phase1 micpad1 gain2 hpf2 phase2 micpad2",
    "phantom1", "hp phantom2", "desktop3 phantom1", "desktop3 parked_pair phantom3",
    "desktop3 parked_pair phantom1 phantom1", "desktop3 parked_pair phantom2 link",
    "desktop3 parked_pair phantom1 gain1", "desktop3 parked_pair phantom2 hpf2 phase2",
    "desktop3 parked_pair phantom1 micpad1", "desktop3 parked_pair 48v1",
    "desktop3 parked_pair", "desktop3 parked_pair parked_pair level", "parked_pair level",
    "desktop3 parked_pair gain1 hpf1 phase1 micpad1", "desktop3 parked_pair micgain1 phase1 micpad1",
    "hp hp", "hp link link", "hp micpad1 micpad1", "hp pad1", "hp micline3", "hp unknown",
    "hpmax1", "mute hpmax1", "hp hpmax", "hp hpmax0", "hp hpmax01", "hp hpmax149", "hp hpmax1.0",
    "hp hpmax-1", "hp hpmax+1", "hp hpmax１", "hp hpmax1 hpmax2", "hp hpmax1 hpmax1", "hp  hpmax1",
    "gain1 line1max39", "hpf2 line2max39", "line1max39 line2max39",
    "mute direct2 line1max39 line2max39", "gain1 line1max39 line1max39 line2max39",
    "gain2 line1max39 line2max39 line2max40", "gain2 gain2 line1max39 line2max39",
])
def test_invalid_grants_reject_every_operation(client, names):
    assert client.twin.grants(f"{TOKEN} {names}") == ("", [], 0, {})


def test_desktop3_uses_only_advertised_operations(client, monkeypatch):
    grant = "desktop3 level hp mute dim mono direct2 gain2 hpf2 phase2"
    tree = control_map(grant, focus="input1", hp=-1, mon=-2.5, sources=("Mic", "Line"),
                       gains=(65, 0))
    fields = first_input_and_monitor_fields(tree)
    for field in ("48V", "HiZ", "DimOn", "MixToMono"):
        fields[field]["value"] = True
    labels = client.twin.local_controls(f"{TOKEN} {grant}")
    assert "desktop3" not in labels and "lower only" not in labels and "up to" not in labels
    assert "input 2 gain" in labels
    for command, reply, wire in (
            ("monitor level 0", 0., "level 192"), ("monitor hp 0", 0., "hp 192"),
            ("monitor mute off", False, "mute 0"), ("monitor dim off", False, "dim 0"),
            ("monitor mono off", False, "mono 0"), ("input 2 direct on", "on", "direct2 1")):
        assert control_command(client, monkeypatch, tree, command, reply)[:2] == (0, [f"{TOKEN} {wire}"])
    assert control_command(client, monkeypatch, tree, "input 1 direct on")[:2] == (1, [])


@pytest.mark.parametrize("mic", [False, True])
def test_desktop3_preamp_requires_matching_source_and_fresh_grant(client, monkeypatch, mic):
    line = "desktop3 gain2 hpf2 phase2"
    group = line + " micpad2"
    grant = group if mic else line
    tree = control_map(grant, focus="input1", hp=-1, mon=0, mute=False, sources=("Mic", "Mic" if mic else "Line"),
                       gains=(0, 10 if mic else 0))
    fields = first_input_and_monitor_fields(tree)
    for field in ("48V", "HiZ", "DimOn", "MixToMono"):
        fields[field]["value"] = True
    assert ("input 2 pad" in client.twin.local_controls(f"{TOKEN} {grant}")) is mic
    after = deepcopy(tree)
    first_input_and_monitor_fields(after)["IOType"]["value"] = "Line"
    prop = after["properties"]["PanelControls"]
    prop["value"] = "b" * 32 + " " + grant
    second = after["children"]["inputs"]["children"]["1"]
    pre = second["children"]["preamps"]["children"]["0"]["properties"]
    for op, wire, field, target in (("gain 65", "gain2 65", "Gain", 65.),
                                     ("hpf on", "hpf2 1", "LowCut", True),
                                     ("phase on", "phase2 1", "Phase", True),
                                     ("pad on", "micpad2 1", "Pad", True)):
        cmd = f"input 2 {op}"
        if field == "Pad" and not mic:
            assert control_command(client, monkeypatch, tree, cmd)[:2] == (1, [])
            continue
        old = pre[field]["value"]
        pre[field]["value"] = target
        status, writes, reads = control_command(client, monkeypatch, tree, cmd, after)
        pre[field]["value"] = old
        assert (status, writes) == (0, [f"{TOKEN} {wire}"])
        assert len(reads) == 2 and "PanelControls" in reads[1] and "IOType" in reads[1]

    def unconfirmed():
        status, writes, reads = control_command(client, monkeypatch, tree, "input 2 gain 65", after)
        assert (status, writes, len(reads)) == (1, [f"{TOKEN} gain2 65"], 2)

    unconfirmed()  # Wrong target
    pre["Gain"]["value"] = 65.
    outputs = after["children"]["outputs"]["children"]
    outputs["16"] = outputs.pop("8")
    unconfirmed()  # New output layout in the same response
    outputs["8"] = outputs.pop("16")
    prop["value"] = f"{TOKEN} {grant}"
    unconfirmed()  # Stale token
    prop["value"] = "b" * 32 + " " + (line if mic else group)
    second["properties"]["IOType"]["value"] = "Line" if mic else "Mic"
    unconfirmed()  # Valid new grant for the wrong source


@pytest.mark.parametrize("field,bad", [
    ("IOType", "Line"), ("HiZ", True), ("Stereo", True), ("48V", True), ("48V", 0),
    ("Gain", 0), ("Gain", 65.5), ("Gain", True), ("Pad", 0), ("Pad", None),
])
def test_desktop3_mic_guards_before_and_after(client, monkeypatch, field, bad):
    grant = "desktop3 gain1 hpf1 phase1 micpad1"
    tree = control_map(grant, sources=("Mic", "Mic"), gains=(65, 0))
    after = deepcopy(tree)
    after["properties"]["PanelControls"]["value"] = "b" * 32 + " " + grant
    first_input_and_monitor_fields(after)["Pad"]["value"] = True
    cmd = "input 1 pad on"
    for snapshot in (after, tree):
        prop = first_input_and_monitor_fields(snapshot)[field]
        if bad is None:
            del prop["panel_readback"]
        else:
            prop["value"] = bad
        status, writes, _ = control_command(client, monkeypatch, tree, cmd, after)
        assert status == 1 and writes == ([f"{TOKEN} micpad1 1"] if snapshot is after else [])


@pytest.mark.parametrize("changes", [
    dict(sources=("Mic", "Line")), dict(linked=(True, False)), dict(linked=(False, True)),
    dict(gains=(66, 39)), dict(gains=(10.5, 65)), dict(gains=(True, 39)),
])
def test_desktop3_rejects_incompatible_line_readback(client, monkeypatch, changes):
    tree = control_map("desktop3 gain1 hpf1", **changes)
    for command in ("input 1 gain 65", "input 1 hpf on"):
        assert control_command(client, monkeypatch, tree, command)[:2] == (1, [])


def test_desktop3_gain_never_expands_bench_grants(client, monkeypatch):
    tree = control_map("gain1", gains=(47, 39))
    assert control_command(client, monkeypatch, tree, "input 1 gain 48")[:2] == (1, [])
    tree = control_map("desktop3 gain1", gains=(47, 39))
    first_input_and_monitor_fields(tree)["HiZ"]["value"] = True
    assert control_command(client, monkeypatch, tree, "input 1 gain 48")[:2] == (1, [])


@pytest.mark.parametrize("focus", ["monitor", "headphone", "input1", "input2"])
def test_desktop3_gain_only_uses_dedicated_grant(client, monkeypatch, focus):
    grant = "desktop3 micgain1 gain2 hpf2 phase2"
    tree = control_map(grant, focus=focus, hp=0, mon=0, mute=False, sources=("Mic", "Line"))
    assert client.twin.local_controls(f"{TOKEN} {grant}").startswith("Local controls input 1 gain, input 2 gain")
    for op in ("pad on", "hpf on", "phase on", "source line", "gain 39"):
        assert control_command(client, monkeypatch, tree, f"input 1 {op}")[:2] == (1, [])
    after = deepcopy(tree)
    first_input_and_monitor_fields(after)["Gain"]["value"] = 65.
    prop = after["properties"]["PanelControls"]
    for fresh, keys, expected in (("b" * 32, grant, 0), (TOKEN, grant, 1),
                                  ("b" * 32, "desktop3 gain1 hpf1 phase1 micpad1", 1),
                                  ("b" * 32, "desktop3 micgain1 gain1", 1)):
        prop["value"] = f"{fresh} {keys}"
        status, writes, reads = control_command(client, monkeypatch, tree, "input 1 gain 65", after)
        assert (status, writes, len(reads)) == (expected, [f"{TOKEN} micgain1 65"], 2)


@pytest.mark.parametrize("field,bad", [
    ("IOType", "Line"), ("HiZ", True), ("Stereo", True), ("48V", True), ("48V", 0),
    ("Gain", 0), ("Gain", 65.5), ("Gain", True),
])
def test_desktop3_gain_only_checks_source_before_and_after(client, monkeypatch, field, bad):
    grant = "desktop3 micgain1 micgain2"
    tree = control_map(grant, sources=("Mic", "Mic"))
    after = deepcopy(tree)
    after["properties"]["PanelControls"]["value"] = "b" * 32 + " " + grant
    first_input_and_monitor_fields(after)["Gain"]["value"] = 10.
    for snapshot in (after, tree):
        first_input_and_monitor_fields(snapshot)[field]["value"] = bad
        status, writes, _ = control_command(client, monkeypatch, tree, "input 1 gain 10", after)
        assert status == 1 and writes == ([f"{TOKEN} micgain1 10"] if snapshot is after else [])


@pytest.mark.parametrize("changes", [
    dict(focus="headphone"), dict(focus="input3"), dict(hp=-95.5), dict(mon=-95.5), dict(mute=False),
    dict(linked=(True, True)), dict(linked=(True, False)), dict(sources=("Line", "Mic")),
    dict(sources=("Mic", "Line")), dict(gains=(0, 39)), dict(gains=(39, 48)),
])
def test_desktop3_source_checks_parked_pair(client, monkeypatch, changes):
    tree = control_map("desktop3 micline1 micline2", **changes)
    for cmd in ("input 1 source mic", "input 2 source mic"):
        status, writes, reads = control_command(client, monkeypatch, tree, cmd)
        # Reject the first sample, before even requesting a second snapshot.
        assert (status, writes, len(reads)) == (1, [], 1)


@pytest.mark.parametrize("field", ["48V", "HiZ", "DimOn", "MixToMono", "DirectMonitor"])
def test_desktop3_source_refuses_active_panel_fields(client, monkeypatch, field):
    tree = control_map("desktop3 micline1 micline2")
    second = tree["children"]["inputs"]["children"]["1"]
    if field == "48V":
        second["children"]["preamps"]["children"]["0"]["properties"][field]["value"] = True
    elif field == "DirectMonitor":
        second["properties"][field]["value"] = "on"
    else:
        first_input_and_monitor_fields(tree)[field]["value"] = True
    for cmd in ("input 1 source mic", "input 2 source mic"):
        status, writes, reads = control_command(client, monkeypatch, tree, cmd)
        assert (status, writes, len(reads)) == (1, [], 1)


@pytest.mark.parametrize("channel,value", [(1, "on"), (2, "off")])
@pytest.mark.parametrize("case,result", [
    ("valid", "confirmed"), ("line_peer", "confirmed"),
    ("no_grant", "declined"), ("same", "declined"), ("talk", "declined"),
    ("stale", "declined"), ("numeric", "declined"), ("line", "declined"),
    ("linked", "declined"), ("send", "declined"), ("gain", "declined"),
    ("missing_backend", "declined"), ("missing_backend_before", "declined"),
    ("wrong_backend", "unavailable"), ("declined_receipt", "declined"),
    ("lost", "unknown"), ("wrong_receipt", "unknown"), ("changed", "unknown"),
    ("peer_changed", "unknown"), ("wrong_after", "unknown"), ("numeric_after", "unknown"),
    ("stale_after", "unknown"), ("talk_after", "unknown"), ("no_grant_after", "unknown"),
    ("missing_backend_after", "unknown"), ("wrong_backend_after", "unknown"),
    ("lost_send", "unknown"), ("interrupted_recv", "unknown"),
    ("observer_error_after", "unknown"), ("interrupted_after", "unknown"),
])
def test_phantom_requires_one_grant_receipt_and_readback(client, monkeypatch, capsys, channel, value, case, result):
    target = value == "on"
    key = f"phantom{channel}"
    profile = "desktop3 parked_pair "
    other = f"phantom{3-channel}" if case != "line_peer" else "level"
    powered = profile + other + " " + key
    unpowered = powered + f" micgain{channel} hpf{channel} phase{channel}"
    tree = control_map(unpowered if target else powered, focus="headphone", hp=0,
                       sources=("Mic", "Mic"), gains=(10, 65))
    prop = tree["properties"]["PanelControls"]
    prop["panel_backend"] = "twin-mkii-v1"
    assert f"input {channel} 48v" in client.twin.local_controls(prop["value"])

    def strip(device, n):
        row = device["children"]["inputs"]["children"][str(n - 1)]
        return {**row["properties"], **row["children"]["preamps"]["children"]["0"]["properties"]}

    current = strip(tree, channel)
    peer = strip(tree, 3-channel)
    current["48V"]["value"] = not target
    peer["48V"]["value"] = case != "line_peer"
    if case == "line_peer":
        peer["IOType"]["value"] = "Line"
    if case == "no_grant":
        prop["value"] = f"{TOKEN} {profile}{other}"
    elif case == "missing_backend":
        del prop["panel_backend"]
    elif case == "wrong_backend":
        prop["panel_backend"] = "twin-mkii-v2"
    elif case == "same":
        current["48V"]["value"] = target
    elif case == "numeric":
        current["48V"]["value"] = int(not target)
    elif case == "line":
        current["IOType"]["value"] = "Line"
    elif case == "linked":
        current["Stereo"]["value"] = peer["Stereo"]["value"] = True
    elif case == "send":
        peer["DirectMonitor"]["value"] = "on"
    elif case == "gain":
        peer["Gain"]["value"] = 66

    before, after = deepcopy(tree), deepcopy(tree)
    if case == "stale":
        before["properties"]["PanelControls"]["value"] = "c" * 32 + " " + powered
    elif case == "missing_backend_before":
        del before["properties"]["PanelControls"]["panel_backend"]
    new_keys = powered if target else unpowered
    if case == "no_grant_after":
        new_keys = profile + other
    token = TOKEN if case == "stale_after" else "b" * 32
    updated = after["properties"]["PanelControls"]
    updated["value"] = f"{token} {new_keys}"
    if case == "missing_backend_after":
        del updated["panel_backend"]
    elif case == "wrong_backend_after":
        updated["panel_backend"] = "twin-mkii-v2"
    strip(after, channel)["48V"]["value"] = {"wrong_after": not target, "numeric_after": int(target)}.get(case, target)
    if case == "peer_changed":
        strip(after, 3-channel)["48V"]["value"] = False
    requests = []

    def replies(*_):
        tag = len(requests)
        if tag == 1:
            yield dict(path="/devices/0", parameters=dict(func_id=tag), data=tree)
        else:
            assert tag in (2, 3) and "TalkbackOn" in requests[-1] and "48V" in requests[-1]
            if tag == 3 and case == "observer_error_after":
                raise OSError("readback connection lost")
            if tag == 3 and case == "interrupted_after":
                raise KeyboardInterrupt
            talk = case == ("talk" if tag == 2 else "talk_after")
            data = {"properties": {"TalkbackOn": {"panel_readback": True, "value": talk}},
                    "children": {"devices": {"children": {"0": before if tag == 2 else after}}}}
            yield dict(path="/", parameters=dict(func_id=tag), data=data)

    conn = SimpleNamespace(sock=nullcontext(), send=requests.append, messages=replies)
    monkeypatch.setattr(client, "Conn", lambda *_: conn)
    monkeypatch.setattr(client.os, "getuid", lambda: 1000)
    sock = MagicMock()
    owner = sock.return_value.__enter__.return_value
    owner.getsockopt.return_value = client.struct.pack("3i", 1, 1000, 1000)
    command = f"{TOKEN} {key} {int(target)}\n"
    receipt = {"changed": "changed", "declined_receipt": "declined"}.get(case, "applied")
    reply = command.replace(key, f"phantom{3-channel}") if case == "wrong_receipt" else command
    owner.recv.side_effect = [b""] if case == "lost" else [f"{receipt} {reply}".encode(), b""]
    if case == "lost_send":
        owner.sendall.side_effect = OSError("command connection lost")
    if case == "interrupted_recv":
        owner.recv.side_effect = KeyboardInterrupt()
    monkeypatch.setattr(client.socket, "socket", sock)
    assert client.main(f"input --json --socket /unused {channel} 48v {value}".split()) == (result != "confirmed")
    out, err = capsys.readouterr()
    assert json.loads(out) == dict(result=result, control="input", input=channel, operation="48v", requested=value)
    if result in ("declined", "unavailable") and value == "off":
        assert "48V may still be on. Check the physical Apollo front panel." in err
    if result in ("unavailable", "declined") and case != "declined_receipt":
        sock.assert_not_called()
    else:
        owner.sendall.assert_called_once_with(command.encode())
    if result == "unknown":
        assert f"Input {channel} 48V may be on" in err
        assert "Check the physical Apollo front panel" in err
        assert "Do not retry" in err
    elif case == "declined_receipt":
        assert len(requests) == 2
        assert "48V change declined before dispatch" in err
        assert "may be on" not in err
    elif case == "stale":
        assert "No change sent (panel or relay grant changed)" in err
    elif result == "confirmed":
        assert not err


@pytest.mark.parametrize("case", [
    "valid", "stale", "talk", "alt", "phantom", "missing", "collateral",
    "stale_after", "talk_after", "wrong_after", "wrong_tag", "missing_after", "wrong_socket", "wrong_key",
    "stale_focus", "changed_focus", "unread_focus", "headphone_focus", "invalid_focus", "missing_grant",
    "valid_hp", "changed_hp", "invalid_hp", "invalid_hp_after", "changed_pair_focus",
])
@pytest.mark.parametrize("op", ["source", "pad", "pad_with_insert"])
@pytest.mark.parametrize("focus", ["monitor", "input1", "input2"])
def test_desktop3_cli_relay_checks_both_snapshots(client, monkeypatch, case, op, focus):
    pad = op != "source"
    keys = "micline1"
    if pad:
        keys = ("micline1 " if op == "pad" else "") + "micgain1 hpf1 phase1 micpad1"
        op = "pad"
    pair = case in ("valid_hp", "changed_hp", "invalid_hp", "invalid_hp_after", "changed_pair_focus")
    profile = "desktop3 parked_pair " if pair else "desktop3 "
    hp = {"valid_hp": 0, "changed_hp": -14.5, "invalid_hp": -14.25}.get(case, -96)
    tree = control_map(profile + keys, focus=focus, pad=True, gains=(10, 47),
                       hp=hp, sources=("Mic" if pad else "Line", "Line"))
    grant = tree["properties"]["PanelControls"]["value"]
    assert client.twin.grants(grant) == (TOKEN, keys.split(), 0, {})
    assert f"input 1 {op}" in client.twin.local_controls(grant)

    def root(device, talk):
        return {"properties": {"TalkbackOn": {"panel_readback": True, "value": talk}},
                "children": {"devices": {"children": {"0": device}}}}

    before = deepcopy(tree)
    after = deepcopy(tree)
    after["properties"]["PanelControls"]["value"] = "b" * 32 + " " + profile + keys
    fields = first_input_and_monitor_fields(after)
    fields["IOType"]["value"] = "Mic"
    if pad:
        fields["Pad"]["value"] = False
    if case == "stale":
        before["properties"]["PanelControls"]["value"] = "b" * 32 + " desktop3 micline1"
    elif case == "alt":
        tree["properties"]["AltMonSelection"]["value"] = 1
    elif case == "phantom":
        first_input_and_monitor_fields(tree)["48V"]["value"] = True
    elif case == "missing":
        del first_input_and_monitor_fields(tree)["HiZ"]["panel_readback"]
    elif case == "collateral":
        if pad:
            fields["LowCut"]["value"] = True
        else:
            fields["Pad"]["value"] = False
    elif case == "stale_after":
        after["properties"]["PanelControls"]["value"] = grant
    elif case == "wrong_after":
        first_input_and_monitor_fields(after)["IOType"]["value"] = "Line"
    elif case == "missing_after":
        del first_input_and_monitor_fields(after)["Gain"]["panel_readback"]
    elif case == "wrong_socket":
        after["properties"]["PanelControls"]["panel_socket"] = "m-123456789abc.sock"
    elif case == "wrong_key":
        after["properties"]["PanelControls"]["value"] = "b" * 32 + " desktop3 micline2"
    elif case in ("stale_focus", "changed_focus", "changed_pair_focus"):
        snapshot = before if case == "stale_focus" else after
        snapshot["properties"]["FrontPanelFocus"]["value"] = "input2" if focus != "input2" else "input1"
    elif case == "unread_focus":
        del after["properties"]["FrontPanelFocus"]["panel_readback"]
    elif case == "changed_hp":
        after["children"]["outputs"]["children"]["8"]["properties"]["CRMonitorLevel"]["value"] = -14
    elif case == "invalid_hp_after":
        after["children"]["outputs"]["children"]["8"]["properties"]["CRMonitorLevel"]["value"] = 1
    elif case in ("headphone_focus", "invalid_focus"):
        new_focus = "headphone" if case == "headphone_focus" else "input3"
        for snapshot in (tree, before):
            snapshot["properties"]["FrontPanelFocus"]["value"] = new_focus
    elif case == "missing_grant":
        tree["properties"]["PanelControls"]["value"] = f"{TOKEN} desktop3 micgain1 hpf1 phase1"
    requests, writes = [], []

    def replies(*_):
        tag = len(requests)
        if tag == 1:
            yield {"path": "/devices/0", "parameters": {"func_id": 1}, "data": tree}
        else:
            assert "TalkbackOn" in requests[-1] and "AltMonSelection" in requests[-1]
            data = root(before, case == "talk") if tag == 2 else root(after, case == "talk_after")
            yield {"path": "/", "parameters": {"func_id": 2 if case == "wrong_tag" else tag}, "data": data}

    def accept(args, line, confirmation):
        assert not args.allow_changed and confirmation is None
        writes.append(line)
        return 0

    conn = SimpleNamespace(sock=nullcontext(), send=requests.append, messages=replies)
    monkeypatch.setattr(client, "Conn", lambda *_: conn)
    monkeypatch.setattr(client, "accept_offer", accept)
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/unused")
    status = client.main(["--host", "127.0.0.1", "input", "1", op, "off" if pad else "mic"])
    assert status == (0 if case in ("valid", "valid_hp", "changed_hp", "changed_pair_focus") else 1)
    if case in ("stale", "talk", "alt", "phantom", "missing", "stale_focus",
                "headphone_focus", "invalid_focus", "missing_grant", "invalid_hp"):
        assert not writes
    else:
        wire = "micpad1" if pad else "micline1"
        assert writes == [f"{TOKEN} {wire} 0"]


@pytest.mark.parametrize("extra", [
    "line0max39", "line3max39", "line1max9", "line1max09", "line1max48", "line1max039",
    "line1max+39", "line1max39.0", "line1max３９", "line1max39\n", "line1max39 ",
    "line1max39 hp", "line1max39 hp hpmax13", "line1max39 dim", "line1max39 mono",
    "line1max39 micline1", "line1max39 micpad2", "line1max39 link",
])
def test_invalid_line_grant_blocks_other_controls(client, monkeypatch, extra):
    tree = control_map(f"mute gain1 line2max39 {extra}")
    assert control_command(client, monkeypatch, tree, "monitor mute off")[:2] == (1, [])


@pytest.mark.parametrize("mon", [-21.5, -18, 0])
def test_high_monitor_rejects_stale_grants(client, monkeypatch, mon):
    tree = control_map("level mute dim mono hp", mon=mon, hp=-74)
    for command in ("mute off", "level -21.5", "level 0", "dim on", "mono on", "hp -80"):
        assert control_command(client, monkeypatch, tree, f"monitor {command}")[:2] == (1, [])


@pytest.mark.parametrize("mon", [-96.5, -18.25, 0.5, False, None])
def test_invalid_monitor_readback_rejects_writes(client, monkeypatch, mon):
    tree = control_map("level mute", mon=mon, mute=False)
    for command in ("monitor mute on", "monitor level -96"):
        assert control_command(client, monkeypatch, tree, command)[:2] == (1, [])


def test_line_controls_show_commands_and_limits(client):
    text = client.twin.local_controls(f"{TOKEN} gain1 phase2 hpf1 line2max47 gain2 line1max10")
    assert text == ("Local controls input 1 gain (up to 10 dB), input 2 phase, "
                    "input 1 hpf, input 2 gain (up to 47 dB)")


@pytest.mark.parametrize("focus", ["monitor", "headphone", "input1", "input2"])
def test_combined_desktop_commands(client, monkeypatch, focus):
    grant = "mute direct1 direct2 hp hpmax12 gain1 line1max39 gain2 line2max39 hpf1 hpf2 phase1 phase2"
    tree = control_map(grant, focus=focus)
    for command, reply, wire in (
            ("monitor mute off", False, "mute 0"), ("monitor hp -90", -90., "hp 12"),
            ("input 2 direct on", "on", "direct2 1"), ("input 1 gain 38", 38., "gain1 38"),
            ("input 2 phase on", True, "phase2 1"), ("input 1 hpf on", True, "hpf1 1")):
        assert control_command(client, monkeypatch, tree, command, reply)[:2] == (0, [f"{TOKEN} {wire}"])
    tree = control_map(grant, focus=focus, hp=-95.5)
    for command in ("input 1 gain 38", "monitor hp -90", "input 2 direct on"):
        assert control_command(client, monkeypatch, tree, command)[:2] == (1, [])


@pytest.mark.parametrize("op,value,channel,reply,field", [
    ("gain", "38", 1, 38., "Gain"), ("gain", "40", 2, 40., "Gain"),
    ("hpf", "on", 1, True, "LowCut"), ("phase", "on", 2, True, "Phase"),
])
def test_line_command_and_bench_compatibility(client, monkeypatch, op, value, channel, reply, field):
    key = f"{op}{channel}"
    command = f"input {channel} {op} {value}"
    for grant, hp in ((f"level mute direct1 direct2 line2max40 {key} line1max39", -96),
                      (f"hp dim mono {key}", -74)):
        tree = control_map(grant, hp=hp)
        status, writes, requests = control_command(client, monkeypatch, tree, command, reply)
        assert status == 0 and writes == [f"{TOKEN} {key} {int(reply)}"]
        assert requests[1] == f"get /devices/0/inputs/{channel-1}/preamps/0/{field}/value?func_id=2"
        assert control_command(client, monkeypatch, tree, command, 1)[0] == 1


@pytest.mark.parametrize("command,changes", [
    ("input 1 gain 40", {}), ("input 2 gain 41", dict(gains=(39, 40))),
    ("input 2 gain 37", {}), ("input 1 phase on", {}), ("input 1 hpf off", {}),
    ("input 1 hpf on", dict(gains=(39, 41))), ("input 2 phase on", dict(gains=(40, 39))),
    ("input 1 hpf on", dict(gains=(39, 0))), ("input 1 hpf on", dict(gains=(38.5, 39))),
    ("input 1 hpf on", dict(focus="unset")), ("input 1 gain 38", dict(mon=-95.5)),
    ("input 2 phase on", dict(mute=False)), ("input 1 hpf on", dict(hp=-95.5)),
    ("input 1 gain 38", dict(linked=(True, True))), ("input 2 phase on", dict(linked=(False, True))),
    ("input 1 hpf on", dict(sources=("Line", "Mic"))),
])
def test_line_requires_granted_step_and_both_inputs_ready(client, monkeypatch, command, changes):
    tree = control_map("gain1 gain2 hpf1 phase2 line1max39 line2max40", **changes)
    assert control_command(client, monkeypatch, tree, command)[:2] == (1, [])


@pytest.mark.parametrize("field,value", [
    ("HiZ", True), ("48V", True), ("DirectMonitor", "on"), ("DimOn", True),
    ("MixToMono", True), ("Phase", None), ("LowCut", 0), ("Gain", True),
])
def test_line_switch_checks_physical_route(client, monkeypatch, field, value):
    tree = control_map("phase2 line1max39 line2max39")
    first_input_and_monitor_fields(tree)[field]["value"] = value
    assert control_command(client, monkeypatch, tree, "input 2 phase on")[:2] == (1, [])


def test_panel_displays_cli_controls_and_physical_link(client):
    tree = control_map("hp hpmax148 micline1 micpad2 link", linked=(True, False))
    rows = list(client.panel_paths(tree))
    values = {}
    for base, _, paths in rows:
        for path in paths:
            if path.endswith("/PanelControls/value"):
                values[path] = tree["properties"]["PanelControls"]["value"]
            elif path.startswith("/devices/0/"):
                values[path] = client.twin.readback(tree, path.removesuffix("/value"))
            else:
                values[path] = False
    text = "\n".join(client.meter_lines(rows, values, stored_mic=True))
    assert "hp (up to -22 dB), input 1 source, input 2 pad, input 1 link" in text
    assert "Link ON" in text and "Link OFF" in text and "Mic Pad OFF" in text
    assert "hpmax" not in text and TOKEN not in text
    narrow = list(client.meter_lines(rows[:1], values, stored_mic=True, width=40))
    assert "input 1 link" in " ".join(" ".join(narrow).split())
    assert all(len(line) <= 40 for line in narrow if line.startswith("  Local") or line.startswith("    "))


@pytest.mark.parametrize("op,value", [
    ("source", "on"), ("source", "hiz"), ("pad", "mic"), ("link", "both"), ("48v", "toggle"),
    ("48v", "1"), ("48v", "true"), ("48V", "on"), ("phantom", "on"),
    ("gain", "9"), ("gain", "66"), ("gain", "38.5"), ("phase", "1"), ("hpf", "true"),
])
def test_invalid_input_rejected_before_connection(client, monkeypatch, op, value):
    monkeypatch.setattr(client, "Conn", lambda *_: pytest.fail("unexpected connection"))
    with pytest.raises(SystemExit) as exc:
        client.main(["--host", "127.0.0.1", "input", "--socket", "/unused", "1", op, value])
    assert exc.value.code == 2


@pytest.mark.parametrize("channel,op,value,old,target,reply,key,field", [
    (1, "source", "mic", "Line", 0, "Mic", "micline1", "IOType"),
    (2, "source", "line", "Mic", 1, "Line", "micline2", "IOType"),
    (2, "pad", "on", "Mic", 1, True, "micpad2", "preamps/0/Pad"),
    (1, "pad", "off", "Mic", 0, False, "micpad1", "preamps/0/Pad"),
    (1, "gain", "38", "Mic", 38, 38., "gain1", "preamps/0/Gain"),
    (2, "gain", "40", "Mic", 40, 40., "gain2", "preamps/0/Gain"),
])
def test_attended_input_command(client, monkeypatch, channel, op, value, old, target, reply, key, field):
    sources = ["Line", "Line"]
    sources[channel - 1] = old
    grant = f"micline{channel} micpad{channel} {key}" if op == "gain" else key
    tree = control_map(grant, sources=sources, pad=value == "off")
    command = f"input {channel} {op} {value}"
    status, writes, requests = control_command(client, monkeypatch, tree, command, reply)
    assert status == 0 and writes == [f"{TOKEN} {key} {target}"]
    assert {"IOType", "Stereo", "48V", "Pad", "HiZ"} <= set(requests[0].split("propfilter=")[1].split(","))
    assert requests[1] == f"get /devices/0/inputs/{channel-1}/{field}/value?func_id=2"
    wrong = 1 if op == "pad" else old
    assert control_command(client, monkeypatch, tree, command, wrong)[0] == 1


@pytest.mark.parametrize("grant", [
    "gain1", "micline1 gain1", "micpad1 gain1", "micline2 micpad2 gain1",
    "micline1 micpad1 gain1 gain2", "gain1 line1max39 line2max39",
])
def test_mic_gain_requires_matching_bench_grant(client, monkeypatch, grant):
    tree = control_map(grant, sources=("Mic", "Line"))
    assert control_command(client, monkeypatch, tree, "input 1 gain 38")[:2] == (1, [])


@pytest.mark.parametrize("changes", [
    dict(hp=-95.5), dict(mon=-95.5), dict(mute=False), dict(focus="input1"),
    dict(sources=("Mic", "Mic")), dict(sources=("Line", "Line")), dict(gains=(39, 0)),
    dict(gains=(48, 39)), dict(linked=(True, True)), dict(linked=(False, True)),
])
def test_mic_gain_rejects_bad_route(client, monkeypatch, changes):
    tree = control_map("micline1 micpad1 gain1", **{"sources": ("Mic", "Line"), **changes})
    assert control_command(client, monkeypatch, tree, "input 1 gain 38")[:2] == (1, [])


@pytest.mark.parametrize("op,field", [("hpf", "LowCut"), ("phase", "Phase")])
def test_desktop3_mic_switches_without_pad(client, monkeypatch, op, field):
    tree = control_map("desktop3 phase1 micgain1 hpf1", sources=("Mic", "Line"),
                       gains=(65, 0), mon=0, hp=-1, mute=False, focus="input2")
    after = deepcopy(tree)
    after["properties"]["PanelControls"]["value"] = "b" * 32 + " desktop3 micgain1 hpf1 phase1"
    first_input_and_monitor_fields(after)[field]["value"] = True
    command = f"input 1 {op} on"
    wire = [f"{TOKEN} {op}1 1"]
    assert control_command(client, monkeypatch, tree, command, after)[:2] == (0, wire)
    for denied in ["pad on", "source line"]:
        assert control_command(client, monkeypatch, tree, f"input 1 {denied}")[:2] == (1, [])
    after["properties"]["PanelControls"]["value"] = "b" * 32 + " desktop3 hpf1 phase1"
    assert control_command(client, monkeypatch, tree, command, after)[:2] == (1, wire)
    tree["properties"]["PanelControls"]["value"] = f"{TOKEN} desktop3 hpf1 phase1"
    assert control_command(client, monkeypatch, tree, command)[:2] == (1, [])


@pytest.mark.parametrize("old", [False, True])
@pytest.mark.parametrize("channel", [1, 2])
def test_desktop3_link_confirms_matched_pair_with_fresh_grant(client, monkeypatch, old, channel):
    options = dict(focus="headphone", mon=0, hp=-1, mute=False, gains=(65, 65), pad=True)
    tree = control_map("desktop3 link", linked=(old, old), **options)
    after = control_map("desktop3 link", linked=(not old, not old), **options)
    command = f"input {channel} link {'off' if old else 'on'}"
    wire = [f"{TOKEN} link {int(not old)}"]
    assert control_command(client, monkeypatch, tree, command, after)[:2] == (1, wire)
    after["properties"]["PanelControls"]["value"] = "b" * 32 + " desktop3 link"
    assert control_command(client, monkeypatch, tree, command, after)[:2] == (0, wire)
    for field, value in [("Stereo", old), ("HiZ", True), ("48V", True), ("Gain", 64),
                         ("Pad", False), ("Phase", True), ("LowCut", True), ("IOType", "Mic")]:
        for before in [True, False]:
            bad = deepcopy(tree if before else after)
            prop = first_input_and_monitor_fields(bad)[field]
            prop["value"] = not prop["value"] if field == "Stereo" else value
            result = control_command(client, monkeypatch, bad if before else tree, command, after if before else bad)
            moved = old and not before and field in ("Gain", "Pad", "Phase", "LowCut")
            assert result[:2] == (0 if moved else 1, [] if before else wire)


@pytest.mark.parametrize("old,gains,grant,status", [
    (True, (39, 38), "gain1 gain2", 0),
    (True, (38, 38), "link", 0),
    (False, (38, 38), "link", 0),
    (False, (38, 38), "gain1 gain2", 1),
    (False, (39, 38), "link", 1),
])
def test_desktop3_link_after_physical_gain_turn(client, monkeypatch, old, gains, grant, status):
    tree = control_map("desktop3 link", linked=(old, old))
    after = control_map("desktop3 " + grant, linked=(not old, not old), gains=gains)
    command = f"input 1 link {'off' if old else 'on'}"
    wire = [f"{TOKEN} link {int(not old)}"]
    prop = after["properties"]["PanelControls"]
    assert control_command(client, monkeypatch, tree, command, after)[:2] == (1, wire)
    prop["value"] = "b" * 32 + " desktop3 " + grant
    assert control_command(client, monkeypatch, tree, command, after)[:2] == (status, wire)
    prop["panel_socket"] = "m-123456789abc.sock"
    assert control_command(client, monkeypatch, tree, command, after)[:2] == (1, wire)


@pytest.mark.parametrize("gain", [0, 9, 63.5, 66, True])
def test_desktop3_link_rejects_equal_invalid_gains(client, monkeypatch, gain):
    tree = control_map("desktop3 link", gains=(gain, gain))
    assert control_command(client, monkeypatch, tree, "input 2 link on")[:2] == (1, [])


@pytest.mark.parametrize("channel,old", [(1, False), (2, True)])
def test_link_needs_both_bits_from_one_reply(client, monkeypatch, channel, old):
    tree = control_map("link", linked=(old, old))
    command = f"input {channel} link {'off' if old else 'on'}"
    for right in (old, not old):
        result = control_map("link", linked=(not old, right))
        status, writes, requests = control_command(client, monkeypatch, tree, command, result)
        assert status == int(right == old)
        assert writes == [f"{TOKEN} link {int(not old)}"]
        assert requests[1] == "get /devices/0?recursive=1&func_id=2&propfilter=Stereo"


@pytest.mark.parametrize("focus,mon,mute,hp,grant,db", [
    ("headphone", -96, True, -74, "hp", -96),
    ("headphone", -96, True, -74, "hp hpmax45", -73.5),
    ("headphone", -96, True, -28, "hp hpmax148", -22),
    ("headphone", -95.5, False, -74, "hp", -80),
    ("headphone", -28, False, -74, "hp hpmax45", -73.5),
    ("monitor", -96, True, -96, "hp hpmax12", -90),
    ("monitor", -28, False, -74, "hp", -80),
    ("monitor", -28.5, False, -74, "hp", -80),
    ("input1", -96, True, -74, "hp", -80),
    ("input2", -95.5, False, -74, "hp hpmax45", -73.5),
])
def test_independent_hp_command(client, monkeypatch, focus, mon, mute, hp, grant, db):
    tree = control_map(grant, focus=focus, mon=mon, mute=mute, hp=hp)
    status, writes, requests = control_command(client, monkeypatch, tree, f"monitor hp {db}", db)
    assert status == 0 and writes == [f"{TOKEN} hp {int(192 + 2 * db)}"]
    assert requests[1] == "get /devices/0/outputs/8/CRMonitorLevel/value?func_id=2"


def test_parked_pair_reports_active_send_instead_of_asking_to_lower_hp(client, monkeypatch, capsys):
    tree = control_map("desktop3 parked_pair level hp micgain1 hpf1 phase1 gain2 hpf2 phase2",
                       sources=("Mic", "Line"), hp=-14.5, focus="headphone")
    tree["children"]["inputs"]["children"]["1"]["properties"]["DirectMonitor"]["value"] = "on"
    status, writes, reads = control_command(client, monkeypatch, tree, "input 1 pad on")
    assert status == 1 and not writes and len(reads) == 1
    error = capsys.readouterr().err
    assert "turn off monitoring on input 2" in error and "HP" not in error


@pytest.mark.parametrize("command,settings,detail", [
    ("input 1 source line", dict(hp=-14.5, focus="headphone"), "from -14.5 dB to -96 dB. Then select MON"),
    ("input 1 pad on", dict(hp=-14.5, focus="input2"), "from -14.5 dB to -96 dB"),
    ("input 1 pad on", dict(gains=(48, 44)), "input 1 gain must be 10 to 47 dB"),
    ("input 2 source mic", {}, "input 1 is on MIC. Select LINE there first"),
    ("input 1 link on", dict(hp=-14.5), "input 1 is on MIC. Select LINE there first"),
    ("input 2 link on", dict(sources=("Line", "Line")), "matching gain"),
])
def test_unoffered_desktop_control_explains_live_prerequisite_without_sending(
        client, monkeypatch, capsys, command, settings, detail):
    pair = dict(sources=("Mic", "Line"), gains=(33, 44))
    grant = "desktop3 mute hp micgain1 hpf1 phase1 gain2 hpf2 phase2"
    if "sources" in settings:
        grant = grant.replace("micgain1", "gain1")
    tree = control_map(grant, **(pair | settings))
    status, writes, reads = control_command(client, monkeypatch, tree, command)
    assert status == 1 and not writes and len(reads) == 1
    assert detail in capsys.readouterr().err


@pytest.mark.parametrize("command,grant,settings,detail", [
    ("input 1 gain 38", "level mute", dict(mon=-28, mute=False), "MON muted at minimum"),
    ("input 1 hpf on", "mute hp", dict(hp=-70), "headphones at minimum"),
    ("input 2 phase on", "mute direct1 direct2", {}, "unavailable"),
    ("input 1 source mic", "mute direct1 direct2", {}, "unavailable"),
    ("monitor hp -90", "mute direct1 direct2", {}, "physical HP knob"),
])
def test_missing_desktop_grant_never_implies_bench_focus(
        client, monkeypatch, capsys, command, grant, settings, detail):
    tree = control_map(grant, focus="input2", **settings)
    assert control_command(client, monkeypatch, tree, command)[:2] == (1, [])
    message = capsys.readouterr().err
    assert detail in message and "MON selected" not in message


@pytest.mark.parametrize("operation", [
    "gain 38", "hpf on", "phase on", "pad on", "source line", "link on",
])
def test_unavailable_desktop_input_does_not_suggest_changing_source_or_outputs(
        client, monkeypatch, capsys, operation):
    tree = control_map("desktop3 mute hp gain2 hpf2 phase2", focus="headphone",
                       sources=("Mic", "Line"), mon=-32, mute=False, hp=-20)
    status, writes, reads = control_command(client, monkeypatch, tree, "input 1 " + operation)
    assert status == 1 and not writes and len(reads) == 1
    error = capsys.readouterr().err
    assert "unavailable" in error and "front panel" in error
    assert "LINE" not in error and "MON" not in error and "minimum" not in error


@pytest.mark.parametrize("command,grant,changes", [
    ("input 1 source mic", "micline1", dict(hp=-95.5)),
    ("input 2 pad on", "micpad2", dict(hp=-74, sources=("Line", "Mic"))),
    ("input 1 link on", "link", dict(hp=-95)),
    ("input 1 source mic", "micline2", {}),
    ("input 1 source mic", "micline1", dict(focus="headphone")),
    ("input 1 source mic", "micline1", dict(sources=("Line", "Mic"))),
    ("input 2 source mic", "micline2", dict(linked=(True, True))),
    ("input 2 pad on", "micpad2", {}),
    ("input 1 link on", "link", dict(linked=(True, False))),
    ("input 1 link on", "link", dict(sources=("Mic", "Line"))),
    ("input 2 link off", "link", {}),
    ("input 1 source mic", "micline1", dict(mon=-28, mute=False)),
    ("monitor hp -74", "hp hpmax45", {}),
    ("monitor hp -73.5", "hp", dict(focus="headphone")),
    ("monitor hp -73", "hp hpmax45", dict(focus="headphone")),
    ("monitor hp -67.5", "hp hpmax148", dict(focus="headphone")),
    ("monitor hp -80", "hp", dict(focus="headphone", mon=-28)),
    ("monitor hp -80", "hp", dict(focus="headphone", mon=-27.5, mute=False)),
    ("monitor hp -80", "hp", dict(focus="headphone", mon=-28.25, mute=False)),
    ("monitor hp -80", "hp", dict(focus="headphone", mon=-96, mute=False)),
    ("monitor hp -80", "hp", dict(focus="input3")),
    ("monitor hp -80", "hp", dict(mon=-27.5, mute=False)),
    ("input 1 direct on", "direct1 mute", dict(hp=-95.5)),
    ("input 1 direct on", "direct1 mute", dict(mute=False)),
    ("input 1 direct on", "direct1 mute", dict(mon=-95.5)),
    ("monitor hp -80", "hp", dict(sources=("Mic", "Line"))),
])
def test_unavailable_panel_command_never_sent(client, monkeypatch, command, grant, changes):
    if command.startswith("monitor hp "):
        changes = dict(changes, hp=-74)
    tree = control_map(grant, **changes)
    assert control_command(client, monkeypatch, tree, command)[:2] == (1, [])


@pytest.mark.parametrize("linked", [True, False])
@pytest.mark.parametrize("key,value", [
    ("Gain", 40), ("Gain", 0), ("48V", True), ("HiZ", True), ("Pad", True), ("LowCut", True),
    ("Phase", True), ("DirectMonitor", "on"), ("MixToMono", True), ("DimOn", True),
])
def test_link_rejects_mismatched_or_unsafe_inputs(client, monkeypatch, key, value, linked):
    tree = control_map("link", linked=(linked, linked))
    first_input_and_monitor_fields(tree)[key]["value"] = value
    command = "input 2 link off" if linked else "input 2 link on"
    assert control_command(client, monkeypatch, tree, command)[:2] == (1, [])


def test_sparse_panel_discovery_uses_reported_fields_and_lanes(client):
    def reported(*names):
        return {key: {"panel_readback": True} for key in names}

    def row(properties, lane):
        meter = {"properties": reported("MeterLevel", "MeterClip")}
        return {"properties": properties, "children": {"meters": {"children": {lane: meter}}}}

    inp = row({"Stereo": {"value": True}}, "1")
    inp["children"]["preamps"] = {"children": {"0": {"properties": {
        **reported("Phase"), "Gain": {"value": 10}}}}}
    out = row(reported("Mute"), "3")
    tree = {"properties": {"PanelReadOnly": {"value": True}, "DeviceTypeID": {"value": "Fixture"}},
            "children": {"inputs": {"children": {"7": inp}}, "outputs": {"children": {"21": out}}}}
    rows = list(client.panel_paths(tree, meters=True, root={"TalkbackOn": {"value": False}}))
    a, b = "/devices/0/inputs/7", "/devices/0/outputs/21"
    assert rows == [
        (a, "", [a + "/preamps/0/Phase/value", a + "/meters/1/MeterLevel/value",
                 a + "/meters/1/MeterClip/value"]),
        (b, "", [b + "/Mute/value", b + "/meters/3/MeterLevel/value", b + "/meters/3/MeterClip/value"]),
    ]


@pytest.mark.parametrize("supervised", [False, True])
@pytest.mark.parametrize("model,backend,valid", [
    ("Apollo Twin MkII", {}, True),
    ("Apollo Twin MkII", {"panel_backend": "twin-mkii-v1"}, True),
    ("Apollo Twin MkII", {"panel_backend": None}, False),
    ("Apollo Twin MkII", {"panel_backend": "twin-mkii-v2"}, False),
    ("Apollo x4", {}, False),
    ("Apollo x4", {"panel_backend": "twin-mkii-v1"}, False),
    (None, {}, False),
    (None, {"panel_backend": "twin-mkii-v1"}, False),
])
def test_local_protocol_requires_matching_model_and_backend(
        client, monkeypatch, supervised, model, backend, valid):
    tree = control_map("mute")
    # A spare map entry without physical readback must not count as another MON.
    tree["children"]["outputs"]["children"]["22"] = {"properties": {
        "IOType": {"value": "Monitor"}, "CRMonitorLevel": {"value": -96}, "Mute": {"value": True}}}
    props = tree["properties"]
    props["DeviceName"] = {"value": "Apollo Twin MkII"}  # user-editable
    if model is None:
        del props["DeviceTypeID"]
    else:
        props["DeviceTypeID"]["value"] = model
    props["PanelControls"].update(backend)
    if supervised:
        props["PanelMonitorOffer"] = props.pop("PanelControls")
        props["PanelMonitorOffer"]["value"] = f"{TOKEN} 136 1 136 0"
    status, writes, requests = control_command(client, monkeypatch, tree, "monitor mute off", False)
    assert "DeviceTypeID" in requests[0]
    assert status == (0 if valid else 1)
    assert len(writes) == int(valid)
    paths = [p for _, _, group in client.panel_paths(tree) for p in group]
    assert ("/devices/0/PanelControls/value" in paths) is (valid and not supervised)


def test_twin_output_requires_an_unambiguous_matching_role(client, monkeypatch):
    tree = control_map("mute")
    outputs = tree["children"]["outputs"]["children"]
    outputs["4"]["properties"]["IOType"] = {"value": "Headphone"}
    assert control_command(client, monkeypatch, tree, "monitor mute off", False)[:2] == (1, [])
    outputs["4"]["properties"]["IOType"] = {"value": "Monitor"}
    outputs["23"] = outputs["4"]
    assert control_command(client, monkeypatch, tree, "monitor mute off", False)[:2] == (1, [])


@pytest.mark.parametrize("supervised", [False, True])
@pytest.mark.parametrize("conflict", ["second HP", "extra HP jack", "wrong HP role", "second MON", "map only"])
def test_twin_controls_share_one_physical_output_pair(client, monkeypatch, supervised, conflict):
    tree = control_map("desktop3 mute")
    props = tree["properties"]
    if supervised:
        props["PanelMonitorOffer"] = props.pop("PanelControls")
        props["PanelMonitorOffer"]["value"] = f"{TOKEN} 136 1 136 0"
    outputs = tree["children"]["outputs"]["children"]
    if conflict == "second HP":
        outputs["08"] = outputs["8"]
    elif conflict == "extra HP jack":
        outputs["10"] = {"properties": {"IOType": {"value": "Headphone"}}}
    elif conflict == "wrong HP role":
        outputs["8"]["properties"]["IOType"] = {"value": "Cue"}
    elif conflict == "second MON":
        outputs["18"] = outputs["4"]
    else:
        del outputs["8"]["properties"]["CRMonitorLevel"]["panel_readback"]
    assert control_command(client, monkeypatch, tree, "monitor mute off", False)[:2] == (1, [])
    paths = [p for _, _, group in client.panel_paths(tree) for p in group]
    assert "/devices/0/PanelControls/value" not in paths
    assert "/devices/0/outputs/4/CRMonitorLevel/value" in paths


@pytest.mark.parametrize("closed_stderr", [False, True])
def test_fx_unknown_after_lost_reply_never_resends(client, monkeypatch, tmp_path, capsys, closed_stderr):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    (tmp_path / "open-apollo").mkdir(mode=0o700)
    monkeypatch.setattr(client, "Conn", MagicMock(side_effect=AssertionError))
    sock = MagicMock()
    monkeypatch.setattr(client.socket, "socket", sock)
    peer = sock.return_value.__enter__.return_value
    uid = client.os.geteuid()
    if not uid:
        pytest.skip("desktop account only")
    peer.getsockopt.return_value = client.struct.pack("3i", 1, uid, uid)
    revision = "f" * 24
    peer.recv.side_effect = [json.dumps(dict(result="status", revision=revision)).encode(), b""]
    peer.send.side_effect = len
    if closed_stderr:
        stream = MagicMock()
        stream.write.side_effect = BrokenPipeError()
        monkeypatch.setattr(client.sys, "stderr", stream)
    assert client.main(["fx", "--json", "clear", "2", "1176-rec"]) == 1
    peer.send.assert_called_once_with(f"{revision} clear 2 1176-rec".encode())
    out, err = capsys.readouterr()
    assert json.loads(out) == {"result": "unknown"}
    assert ("Do not retry" in err) != closed_stderr


@pytest.mark.parametrize("command", ["fx load 1 1176", "fx clear 2", "fx load 0 neve88-mon",
                                     "fx set 1 1176-mon", "fx set 1 1176-mon output",
                                     "fx set 1 1176-mon output -1", "fx --expect invalid clear 1 1176-mon",
                                     "--host example.org fx status", "--port 4710 fx status"])
def test_fx_bad_args_before_connection(client, monkeypatch, command):
    monkeypatch.setattr(client.socket, "socket", MagicMock(side_effect=AssertionError))
    monkeypatch.setattr(client, "Conn", MagicMock(side_effect=AssertionError))
    with pytest.raises(SystemExit) as exc:
        client.main(command.split())
    assert exc.value.code == 2
