"""One private NUL session to a synthetic panel observer."""
import json
import os
import socket
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from urllib.parse import parse_qsl

import pytest

from test_oa_daemon_client import Server, client, observer


NONCE = "a" * 32
PATH = "/devices/0/outputs/4/Mute/value"
START = 123_000_000_000
PARAMS = dict(if_panel=NONCE, expected="false", until_ns="125000000000", func_id=2)


@pytest.fixture
def local(tmp_path_factory, monkeypatch):
    if not os.getuid() or not hasattr(socket, "SO_PEERCRED"):
        pytest.skip("requires a non-root Linux user")
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: pytest.fail("TCP fallback"))
    monkeypatch.setenv("OA_DAEMON_PORT", "ignored")
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(tmp_path_factory.mktemp("sock") / "engine.sock"))
        os.chmod(listener.getsockname(), 0o600)
        listener.listen()
        listener.settimeout(2)
        yield listener


@pytest.fixture
def session(client, observer, local, monkeypatch):
    state = observer.state
    grant = dict(type="string", value=NONCE + " mute", readonly=True, panel_control=True,
                 panel_backend="engine-v1", panel_mute_only=True)
    state.add_runtime_property("/devices/0/PanelControls", grant)
    state.get_prop_dict("/devices/0/PanelControls").update(grant)
    state.get_prop_dict(PATH).update(panel_action="mute-on", value=False)
    monkeypatch.setattr(client, "output_now_ns", lambda: START)

    def run(*options, receipt=None, on_command=None, after_get=None):
        def reply(command):
            verb, target, *_ = command.split()
            path, _, query = target.partition("?")
            if on_command is not None:
                on_command(verb, path)
            if verb == "subscribe":
                if path == "/MeterPulse/value":
                    return [dict(path=path, data=0), dict(path=path, data=1)]
                return [dict(path=path, data=True)]
            if verb == "get":
                params = dict(parse_qsl(query))
                data = state.get(path, True, params["propfilter"].split(",") if "propfilter" in params else None)
                tag = int(params["func_id"])
                messages = [dict(path=path, parameters=dict(func_id=tag), data=deepcopy(data))]
                if "--watch" in options and path == "/":
                    if tag == 1:
                        observer.source.sample[0]["monitor_mute"] = True
                        observer.refresh_panel()
                        messages.append(dict(path="/MeterPulse/value", data=2))
                    else:
                        messages.append(None)  # EOF after the second snapshot
                if after_get:
                    messages.extend(after_get(tag))
                return messages
            if callable(receipt):
                return receipt()
            return [dict(path=PATH, data=True), receipt]

        server = Server.__new__(Server)
        server.sock, server.commands, server.reply = local.dup(), [], reply  # Server closes its listener.
        argv = ["--engine-socket", local.getsockname(), "panel", "--json", *options]
        with ThreadPoolExecutor(1) as pool:
            worker = pool.submit(server.run)
            code = client.main(argv)
            worker.result(timeout=3)
        return code, server.commands

    return run


def test_engine_passive(session, capsys):
    code, commands = session()
    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["snapshot"][PATH] is False
    assert "desktop" not in report
    assert all(c.startswith(("get ", "subscribe ")) for c in commands)


def test_engine_waits_for_cold_desktop_read_on_passive_get(session, observer, capsys):
    observer.observe_defaults(0)
    prefix = "/openapollo/pipewire/"

    reads = []

    def finish_poll(tag):
        if tag != 1 or reads[-1] != ("get", "/"):
            return []
        observer._publish(prefix + "DefaultSink", "apollo_monitor")
        observer._publish(prefix + "DefaultSource", "")
        observer.refresh_panel()
        return [dict(path="/MeterPulse/value", data=2)]

    code, commands = session(on_command=lambda *args: reads.append(args), after_get=finish_poll)
    assert code == 0
    result = json.loads(capsys.readouterr().out)
    assert result["desktop"][prefix + "DefaultSink/value"] == "apollo_monitor"
    assert len([c for c in commands if c.startswith("get /?")]) == 2
    assert all(c.startswith(("get ", "subscribe ")) for c in commands)


def test_engine_desktop_defaults_follow_pulse(session, observer, capsys):
    sink = "/openapollo/pipewire/DefaultSink/value"
    source = "/openapollo/pipewire/DefaultSource/value"
    observer.observe_defaults(0)
    values = iter(("apollo_monitor", ""))

    def change(verb, path):
        if (verb, path) == ("get", "/"):
            observer._publish(sink.removesuffix("/value"), next(values))
            observer._publish(source.removesuffix("/value"), "")

    code, commands = session("--watch", on_command=change)
    assert code == 1  # EOF
    snapshot, update = map(json.loads, capsys.readouterr().out.splitlines())
    assert snapshot["desktop"] == {sink: "apollo_monitor", source: ""}
    assert update["desktop"] == {sink: ""}
    assert {sink, source}.isdisjoint(snapshot["snapshot"] | update["changes"])
    assert [c for c in commands if c.startswith("subscribe ")] == [
        "subscribe /devices/0/DeviceOnline/value", "subscribe /MeterPulse/value"]
    assert all(c.startswith(("get ", "subscribe ")) for c in commands)


def test_engine_watch_is_passive_until_disconnect(session, capsys):
    code, commands = session("--watch")
    assert code == 1
    snapshot, update = map(json.loads, capsys.readouterr().out.splitlines())
    assert snapshot["snapshot"][PATH] is False and update["changes"][PATH] is True
    assert all(c.startswith(("get ", "subscribe ")) for c in commands)


@pytest.mark.parametrize("reply, result", [
    ({"data": True}, "confirmed"),
    ({"error": "openapollo.panel_declined"}, "declined"),
    ({"error": "openapollo.panel_unknown"}, "unknown"),
    ({"error": "openapollo.panel_declined", "data": True}, "unknown"),
    ({"data": 1}, "unknown"), ({"data": None}, "unknown"), (None, "unknown"),
    ({"data": True, "path": PATH + "/"}, "unknown"),
    ({"data": True, "parameters": dict(PARAMS, func_id=2.0)}, "unknown"),
    ({"data": True, "parameters": dict(PARAMS, extra=0)}, "unknown"),
    ({"data": True, "parameters": dict(PARAMS, expected=False)}, "unknown"),
    ({"data": True, "parameters": dict(PARAMS, until_ns=125000000000)}, "unknown"),
    ({"error": "openapollo.panel_declined", "parameters": dict(PARAMS, if_panel="b" * 32)}, "unknown"),
])
def test_engine_receipt(session, capsys, reply, result):
    receipt = None if reply is None else {"path": PATH, "parameters": PARAMS, **reply}
    code, commands = session("--mute", receipt=receipt)
    assert commands[:2] == ["subscribe /devices/0/DeviceOnline/value", "subscribe /MeterPulse/value"]
    assert commands[2].startswith("get /?recursive=1")
    assert commands[3:] == [f"set {PATH}?if_panel={NONCE}&expected=false&until_ns=125000000000&func_id=2 true"]
    assert code == int(result != "confirmed")
    assert json.loads(capsys.readouterr().out) == dict(device="0", result=result, snapshot={})


@pytest.mark.parametrize("prop, update", [
    ("PanelControls", {"panel_backend": "twin-mkii-v1"}),
    ("PanelControls", {"type": "bool"}), ("PanelControls", {"readonly": 1}),
    ("PanelControls", {"panel_mute_only": 1}),
    ("PanelControls", {"value": NONCE.upper() + " mute"}),
    ("PanelControls", {"value": NONCE + " mute\n"}),
    ("PanelControls", {"value": NONCE + " mute level"}),
    ("PanelControls", {"panel_control": 1}), ("PanelControls", {"value": ""}),
    ("PanelReadOnly", {"value": False}), ("DeviceOnline", {"value": False}),
    ("outputs/4/DimOn", {"panel_action": "dim"}),
    ("outputs/4/Mute", {"value": 0}), ("outputs/4/Mute", {"value": True}),
    ("outputs/4/Mute", {"panel_action": None}), ("outputs/4/Mute", {"readonly": 1}),
    ("outputs/4/Mute", {"panel_readback": False}), ("outputs/5/IOType", {"value": "Monitor"}),
])
def test_engine_requires_current_offer(session, observer, capsys, prop, update):
    observer.state.get_prop_dict("/devices/0/" + prop).update(update)
    code, commands = session("--mute")
    assert code == 1 and not any(c.startswith("set ") for c in commands)
    assert json.loads(capsys.readouterr().out)["result"] == "unavailable"


@pytest.mark.parametrize("phase", ["connect", "pulse", "snapshot"])
def test_engine_suspend_before_dispatch(client, session, monkeypatch, capsys, phase):
    now = START
    monkeypatch.setattr(client, "output_now_ns", lambda: now)
    connect = client.connect_panel_socket

    def delayed_connect(*args):
        nonlocal now
        channel = connect(*args)
        if phase == "connect":
            now += 500_000_000
        return channel

    def delay(verb, path):
        nonlocal now
        if (phase, verb, path) in {("pulse", "subscribe", "/MeterPulse/value"),
                                   ("snapshot", "get", "/")}:
            now += 500_000_000

    monkeypatch.setattr(client, "connect_panel_socket", delayed_connect)
    code, commands = session("--mute", on_command=delay)
    assert code == 1 and not any(command.startswith("set ") for command in commands)
    assert json.loads(capsys.readouterr().out)["result"] == "unavailable"


@pytest.mark.parametrize("late", [False, True])
def test_engine_wire_time_follows_pulse_and_receipt_counts_setup(client, session, monkeypatch, capsys, late):
    now = START
    monkeypatch.setattr(client, "output_now_ns", lambda: now)

    def advance(verb, path):
        nonlocal now
        if (verb, path) == ("subscribe", "/MeterPulse/value"):
            now += 50_000_000
        if verb == "set" and late:
            now = START + 2_000_000_000

    params = dict(PARAMS, until_ns="125050000000")
    code, commands = session("--mute", on_command=advance,
                             receipt=dict(path=PATH, parameters=params, data=True))
    assert commands[-1] == f"set {PATH}?if_panel={NONCE}&expected=false&until_ns=125050000000&func_id=2 true"
    assert code == int(late)
    assert json.loads(capsys.readouterr().out)["result"] == ("unknown" if late else "confirmed")


@pytest.mark.parametrize("bad", ["peer", "root", "parent", "mode", "missing", "replaced"])
def test_engine_checks_socket_before_sending(client, local, monkeypatch, bad):
    path = local.getsockname()
    if bad in ("root", "peer"):
        uid = 0 if bad == "root" else os.getuid() + 1
        monkeypatch.setattr(client.struct, "unpack", lambda *_: (1, uid, 0))
    elif bad == "replaced":
        connect = socket.socket.connect

        def replace_endpoint(channel, address):
            connect(channel, address)
            os.unlink(address)
            with socket.socket(socket.AF_UNIX) as replacement:
                replacement.bind(address)
                os.chmod(address, 0o600)

        monkeypatch.setattr(socket.socket, "connect", replace_endpoint)
    elif bad == "parent":
        os.chmod(os.path.dirname(path), 0o755)
    elif bad == "mode":
        os.chmod(path, 0o666)
    else:
        os.unlink(path)
    assert client.main(["--engine-socket", path, "panel", "--mute"]) == 2
    if bad in ("peer", "root", "replaced"):
        with local.accept()[0] as peer:
            assert peer.recv(1) == b""


@pytest.mark.parametrize("args", [
    ["panel", "--mute-on", "/x"], ["panel", "--output", "/x", "mute", "on"],
    ["panel", "--mute-o", "/x"], ["panel", "--out", "/x", "mute", "on"],
    ["panel", "--set-output", "level", "-1"],
    ["panel", "--set-gain", "1", "37"],
    ["panel", "--set-preamp", "1", "lowcut", "on"],
    ["panel", "--mute"], ["--engine", "/x", "panel"], ["--engine-socket", "relative", "panel"],
    *[["--engine-socket", "/x", *tail] for tail in [
        ["--engine-socket", "/x", "panel"], ["--host", "localhost", "panel"],
        ["--port", "4711", "panel"], ["panel", "--mute-on", "/x"], ["panel", "--mute", "--mute"],
        ["panel", "--output", "/x", "mute", "on"], ["panel", "--watch", "--mute"],
        ["panel", "--set-output", "mute", "on", "--watch"],
        ["panel", "--set-output", "mute", "on", "--set-output", "mute", "off"],
        ["panel", "--set-output", "dim", "on", "--mute"],
        ["panel", "--set-output", "mute", "on", "--meters"],
        ["panel", "--set-output", "mute", "on", "--device", "0"],
        ["panel", "--set-output", "mono", "1"],
        ["panel", "--set-output", "mute", "true"],
        ["panel", "--set-output", "dim", "OFF"],
        ["panel", "--set-output", "hp", "0.5"],
        ["panel", "--set-output", "hp", "nan"],
        ["panel", "--set-output", "level", "-96.5"],
        ["panel", "--set-output", "hp", "-96.5"],
        ["panel", "--set-output", "level", "-1.25"],
        ["panel", "--set-output", "gain", "on"],
        ["panel", "--set-gain", "1", "37", "--set-gain", "2", "38"],
        ["panel", "--set-gain", "1", "37", "--mute"],
        ["panel", "--set-gain", "1", "37", "--set-output", "dim", "on"],
        ["panel", "--set-gain", "1", "37", "--watch"],
        ["panel", "--set-gain", "01", "37"], ["panel", "--set-gain", "0", "37"],
        ["panel", "--set-gain", "1", "0.0"], ["panel", "--set-gain", "1", "66"],
        ["panel", "--set-gain", "1", "37.5"], ["panel", "--set-gain", "1", "3.7e1"],
        ["panel", "--set-preamp", "1", "lowcut", "on", "--set-preamp", "2", "phase", "off"],
        ["panel", "--set-preamp", "1", "lowcut", "on", "--set-gain", "1", "37"],
        ["panel", "--set-preamp", "1", "lowcut", "on", "--set-output", "mute", "on"],
        ["panel", "--set-preamp", "1", "lowcut", "on", "--mute"],
        ["panel", "--set-preamp", "1", "lowcut", "on", "--watch"],
        ["panel", "--set-preamp", "1", "lowcut", "on", "--meters"],
        ["panel", "--set-preamp", "01", "lowcut", "on"], ["panel", "--set-preamp", "0", "phase", "on"],
        ["panel", "--set-preamp", "1", "LowCut", "on"], ["panel", "--set-preamp", "1", "pad", "1"],
        ["panel", "--set-preamp", "1", "source", "Line"], ["panel", "--set-preamp", "1", "source", "on"],
        ["panel", "--set-preamp", "1", "source", "hiz"], ["panel", "--set-preamp", "1", "48v", "on"],
        ["panel", "--set-preamp", "1", "phase", "1"], ["panel", "--set-preamp", "1", "phase", "OFF"],
        ["panel", "--set-preamp", "2", "link", "on"], ["panel", "--set-preamp", "1", "link", "true"],
        ["panel", "--set-preamp", "1", "phase"], ["panel", "--set-pre", "1", "phase", "on"],
        ["set", PATH + "?if_panel=" + NONCE, "true"], ["get", PATH], ["watch", PATH],
    ]],
])
def test_engine_explicit_only(client, args, monkeypatch):
    monkeypatch.setattr(client, "Conn", lambda *a, **kw: pytest.fail("unexpected connection"))
    with pytest.raises(SystemExit) as exc:
        client.main(args)
    assert exc.value.code == 2


OUTPUTS = " outputs level mute hp dim mono"
NEXT = "b" * 32
ACTIONS = {
    "level": "/devices/0/outputs/4/CRMonitorLevel/value",
    "mute": PATH,
    "hp": "/devices/0/outputs/5/CRMonitorLevel/value",
    "dim": "/devices/0/outputs/4/DimOn/value",
    "mono": "/devices/0/outputs/4/MixToMono/value",
}


@pytest.fixture
def outputs(session, observer):
    state = observer.state
    grant = state.get_prop_dict("/devices/0/PanelControls")
    del grant["panel_mute_only"]
    grant["value"] = NONCE + OUTPUTS
    for key, path in ACTIONS.items():
        state.get_prop_dict(path)["panel_action"] = key
    return grant


@pytest.mark.parametrize("options", [
    ("--set-output", "mute", "on"), ("--set-gain", "1", "37"), ("--set-preamp", "1", "lowcut", "on"),
])
def test_engine_edit_requires_full_offer(session, capsys, options):
    code, commands = session(*options)
    assert code == 1 and not any(c.startswith("set ") for c in commands)
    assert json.loads(capsys.readouterr().out)["result"] == "unavailable"


@pytest.mark.parametrize("prop, update", [
    ("PanelControls", {"panel_backend": "twin-mkii-outputs-v1"}),
    ("PanelControls", {"panel_mute_only": False}),
    ("PanelControls", {"value": NONCE + OUTPUTS + " gain"}),
    ("outputs/4/Mute", {"type": "int"}),
    ("outputs/5/CRMonitorLevel", {"value": 0.5}),
    ("outputs/4/CRMonitorLevel", {"value": -96.5}),
    ("PanelControls", {"value": NONCE + " outputs level mute hp dim"}),
    ("PanelControls", {"value": ""}),
    ("outputs/4/Mute", {"value": True}),
    ("outputs/4/Mute", {"panel_action": "mute-on"}),
    ("outputs/5/CRMonitorLevel", {"panel_action": "level"}),
    ("outputs/4/CRMonitorLevelTapered", {"panel_action": "level"}),
    ("outputs/4/CRMonitorLevel", {"value": False}),
    ("outputs/4/CRMonitorLevel", {"type": "int"}),
    ("outputs/4/CRMonitorLevel", {"value": -3.25}),
    ("outputs/5/IOType", {"value": "Monitor"}),
    ("outputs/4/DimOn", {"panel_readback": False}),
    ("outputs/4/MixToMono", {"readonly": False}),
])
def test_engine_requires_all_five_actions(session, outputs, observer, capsys, prop, update):
    observer.state.get_prop_dict("/devices/0/" + prop).update(update)
    code, commands = session("--mute")
    assert code == 1 and not any(c.startswith("set ") for c in commands)
    assert json.loads(capsys.readouterr().out)["result"] == "unavailable"


@pytest.mark.parametrize("key,setting,before,target", [
    ("level", "-6.00", -96, -6.0),
    ("level", "-96", -0.0, -96.0),
    ("level", "-0", -96.0, 0.0),
    ("hp", "-83.5", -74.0, -83.5),
    ("mute", "off", True, False),
    ("mute", None, False, True),
    ("mute", "on", False, True),
    ("dim", "off", True, False),
    ("mono", "on", False, True),
    ("dim", "on", False, True),
    ("mono", "off", True, False),
])
def test_engine_measured_output(session, outputs, observer, capsys, key, setting, before, target):
    path = ACTIONS[key]
    args = ("--mute",) if setting is None else ("--set-output", key, setting)
    prop = observer.state.get_prop_dict(path)
    prop["value"] = before
    expected = json.dumps(before if type(before) is bool else (float(before) or 0.0))
    params = dict(PARAMS, expected=expected, next_panel=NEXT)

    def advance():
        tick = observer.state.get_prop_dict("/MeterPulse")
        tick["value"] += 1
        return [dict(path="/MeterPulse/value", data=tick["value"])]

    def applied():
        outputs["value"] = NEXT + OUTPUTS
        prop["value"] = int(target) if type(target) is float and target.is_integer() else target
        return [dict(path=path, parameters=params, data=target), *advance()]

    code, commands = session(*args, receipt=applied, after_get=lambda tag: advance() if tag == 3 else [])
    assert code == 0
    assert commands[3] == (f"set {path}?if_panel={NONCE}&expected={expected}"
                           f"&until_ns=125000000000&func_id=2 {json.dumps(target)}")
    assert [c.split("&func_id=")[-1] for c in commands[4:]] == ["3", "4"]
    assert json.loads(capsys.readouterr().out) == dict(device="0", result="confirmed", snapshot={path: target})


@pytest.mark.parametrize("scenario", [
    "declined", "changed", "unknown", "lost", "withdrawn", "bad type", "missing successor", "replay", "wrong grant",
    "wrong value", "no progress", "offline", "superseded", "other movement", "late",
])
def test_engine_output_never_assumes_success(client, session, outputs, observer, monkeypatch, capsys, scenario):
    now = START
    monkeypatch.setattr(client, "output_now_ns", lambda: now)
    state = observer.state
    tick = state.get_prop_dict("/MeterPulse")

    def pulse():
        tick["value"] += 1
        return dict(path="/MeterPulse/value", data=tick["value"])

    def applied():
        if scenario == "lost":
            return [None]
        if scenario in ("declined", "changed", "unknown"):
            return [dict(path=PATH, parameters=PARAMS, error="openapollo.panel_" + scenario)]
        params = dict(PARAMS, next_panel=NEXT)
        if scenario == "missing successor":
            del params["next_panel"]
        if scenario == "replay":
            params["next_panel"] = NONCE
        receipt = dict(path=PATH, parameters=params, data=1 if scenario == "bad type" else True)
        if scenario in ("bad type", "missing successor", "replay"):
            return [receipt, None]
        outputs["value"] = ("c" * 32 if scenario == "wrong grant" else NEXT) + OUTPUTS
        if scenario == "withdrawn":
            outputs["value"] = ""
        state.get_prop_dict(PATH)["value"] = scenario != "wrong value"
        return [receipt, pulse()]

    def progress(tag):
        nonlocal now
        if tag == 4 and scenario == "late":
            now += 2_000_000_000
        if tag != 3 or scenario in ("wrong grant", "wrong value", "withdrawn"):
            return []
        if scenario == "no progress":
            return [dict(path="/MeterPulse/value", data=tick["value"]), None]
        if scenario == "offline":
            return [dict(path="/devices/0/DeviceOnline/value", data=False)]
        if scenario == "superseded":
            outputs["value"] = "c" * 32 + OUTPUTS
        if scenario == "other movement":
            state.get_prop_dict(ACTIONS["hp"])["value"] = -30.0
        return [pulse()]

    code, commands = session("--set-output", "mute", "on", receipt=applied, after_get=progress)
    assert code == 1 and sum(c.startswith("set ") for c in commands) == 1
    result = scenario if scenario in ("declined", "changed") else "unknown"
    assert json.loads(capsys.readouterr().out) == dict(device="0", result=result, snapshot={})


@pytest.mark.parametrize("event", [
    {"path": "/devices/0/DeviceOnline/value", "data": False},
    {"path": "/MeterPulse/value", "data": 0},
])
def test_engine_disconnect_or_restart_during_request(client, event):
    class Interleaved:
        engine = True
        panel_tick = 1

        def send(self, command):
            pass

        def messages(self, timeout, total):
            yield event
            yield dict(path=PATH, data=True, parameters=PARAMS)

    with pytest.raises(ValueError, match="offline|restarted"):
        client.request(Interleaved(), "set", PATH + "?func_id=2", 1, "true", tagged_errors_only=True)


def test_engine_output_rejects_alias(session, outputs, observer, capsys):
    rows = observer.state.root["children"]["devices"]["children"]["0"]["children"]["outputs"]["children"]
    rows["alias"] = deepcopy(rows["4"])
    code, commands = session("--set-output", "level", "-3")
    assert code == 1 and not any(c.startswith("set ") for c in commands)
    assert json.loads(capsys.readouterr().out)["result"] == "unavailable"


@pytest.mark.parametrize("number", ["-6.00", "-6e0", "-6.00000000000000001"])
def test_engine_level_receipt_requires_canonical_decimal(client, number):
    conn = client.Conn.__new__(client.Conn)
    conn.engine = True
    params = dict(PARAMS, expected="-96.0", next_panel=NEXT)
    receipt = dict(path=ACTIONS["level"], parameters=params, data=-6.0)
    conn.buf = json.dumps(receipt).replace("-6.0", number).encode() + client.NUL
    with pytest.raises(ValueError, match="noncanonical"):
        next(conn.messages(None))


MIXER = " mixer level mute hp dim mono"
GAIN_PATHS = [f"/devices/0/inputs/{i}/preamps/0/Gain/value" for i in (0, 1)]


@pytest.fixture
def gains(outputs, observer):
    outputs["value"] = NONCE + MIXER + " gain1 gain2"
    for i, path in enumerate(GAIN_PATHS, 1):
        observer.state.get_prop_dict(path).update(panel_action=f"gain{i}", value=30 + i)
    return outputs


@pytest.mark.parametrize("options,eligible,path,before,target", [
    (("--set-gain", "1", "37"), " gain1 gain2", GAIN_PATHS[0], 38, 37.0),
    (("--set-gain", "2", "10.00"), " gain2", GAIN_PATHS[1], 0, 10.0),
    (("--set-gain", "4", "65"), " gain1 gain2 gain4", GAIN_PATHS[1].replace("inputs/1", "inputs/3"), 37, 65.0),
    (("--mute",), "", PATH, False, True),
    (("--set-output", "hp", "-13.5"), "", ACTIONS["hp"], -74.0, -13.5),
])
def test_engine_mixer_edits(session, gains, observer, capsys, options, eligible, path, before, target):
    state = observer.state
    offer = MIXER + eligible
    gains["value"] = NONCE + offer
    if "gain4" in eligible:
        rows = state.root["children"]["devices"]["children"]["0"]["children"]["inputs"]["children"]
        rows["3"] = deepcopy(rows["1"])
        state.get_prop_dict(path)["panel_action"] = "gain4"
    prop = state.get_prop_dict(path)
    prop["value"] = before
    if "gain1" not in eligible:
        state.get_prop_dict(GAIN_PATHS[0])["value"] = 0  # Ineligible Mic readback.
    expected = json.dumps(before if type(before) is bool else float(before))
    params = dict(PARAMS, expected=expected, next_panel=NEXT)

    def pulse():
        tick = state.get_prop_dict("/MeterPulse")
        tick["value"] += 1
        return [dict(path="/MeterPulse/value", data=tick["value"])]

    def applied():
        prop["value"] = int(target) if type(target) is float and target.is_integer() else target
        gains["value"] = NEXT + offer
        return [dict(path=path, data=target), dict(path=path, data=target, parameters=params), *pulse()]

    code, commands = session(*options, receipt=applied, after_get=lambda tag: pulse() if tag == 3 else [])
    assert code == 0
    assert commands[3] == (f"set {path}?if_panel={NONCE}&expected={expected}"
                           f"&until_ns=125000000000&func_id=2 {json.dumps(target)}")
    assert [c.split("&func_id=")[-1] for c in commands[4:]] == ["3", "4"]
    assert json.loads(capsys.readouterr().out) == dict(device="0", result="confirmed", snapshot={path: target})


@pytest.mark.parametrize("path,update", [
    ("PanelControls", {"value": NONCE + MIXER}),
    ("PanelControls", {"value": NONCE + MIXER + " gain2"}),
    ("PanelControls", {"value": NONCE + MIXER + " gain2 gain1"}),
    ("PanelControls", {"value": NONCE + MIXER + " gain1 gain1"}),
    ("PanelControls", {"value": NONCE + MIXER + " gain1 gain3"}),
    ("PanelControls", {"value": NONCE + MIXER + " gain01"}),
    ("PanelControls", {"value": NONCE + OUTPUTS + " gain1"}),
    ("PanelControls", {"panel_backend": "twin-mkii-gains-v1"}),
    ("PanelControls", {"panel_mute_only": False}),
    ("PanelControls", {"panel_control": False}),
    (GAIN_PATHS[0], {"value": 0}),   # Zero can only be an offered Line baseline.
    (GAIN_PATHS[0], {"value": 37}),  # Same as the target.
    (GAIN_PATHS[0], {"value": 37.1}),
    (GAIN_PATHS[0], {"type": "int"}),
    (GAIN_PATHS[0], {"readonly": False}),
    (GAIN_PATHS[0], {"panel_readback": False}),
    (GAIN_PATHS[0], {"panel_action": "gain2"}),
    (GAIN_PATHS[1], {"panel_action": None}),
    ("inputs/0/preamps/0/GainTapered", {"panel_action": "gain1"}),
    ("inputs/0/IOType", {"panel_readback": False}),
    ("inputs/0/IOType", {"value": "HiZ"}),
    ("inputs/0/preamps/0/HiZ", {"panel_readback": True, "value": True}),
    ("inputs/0/preamps/0/HiZ", {"panel_readback": True, "value": None}),
])
def test_engine_mixer_requires_current_consent(session, gains, observer, capsys, path, update):
    if not path.startswith("/"):
        path = "/devices/0/" + path
    observer.state.get_prop_dict(path).update(update)
    code, commands = session("--set-gain", "1", "37")
    assert code == 1 and not any(c.startswith("set ") for c in commands)
    assert json.loads(capsys.readouterr().out)["result"] == "unavailable"


@pytest.mark.parametrize("alias", ["00", "alias"])
def test_engine_mixer_rejects_input_alias(session, gains, observer, capsys, alias):
    rows = observer.state.root["children"]["devices"]["children"]["0"]["children"]["inputs"]["children"]
    rows[alias] = deepcopy(rows["0"])
    code, commands = session("--set-gain", "1", "37")
    assert code == 1 and not any(c.startswith("set ") for c in commands)
    assert json.loads(capsys.readouterr().out)["result"] == "unavailable"


def test_engine_mixer_requires_consent_tags_without_eligible_gains(session, gains, observer, capsys):
    gains["value"] = NONCE + MIXER
    del observer.state.get_prop_dict(GAIN_PATHS[1])["panel_action"]
    code, commands = session("--mute")
    assert code == 1 and not any(c.startswith("set ") for c in commands)
    assert json.loads(capsys.readouterr().out)["result"] == "unavailable"


@pytest.mark.parametrize("markers", ["missing Gain", "missing both tags", "IOType only", "GainTapered only"])
def test_engine_mixer_requires_complete_ineligible_gain_metadata(session, gains, observer, capsys, markers):
    state = observer.state
    gains["value"] = NONCE + MIXER + " gain1"
    if markers == "missing Gain":
        rows = state.root["children"]["devices"]["children"]["0"]["children"]["inputs"]["children"]
        del rows["1"]["children"]["preamps"]["children"]["0"]["properties"]["Gain"]
    else:
        prop = state.get_prop_dict(GAIN_PATHS[1])
        del prop["panel_readback"]
        del prop["panel_action"]
        if markers == "IOType only":
            state.get_prop_dict("/devices/0/inputs/1/preamps/0/GainTapered")["panel_readback"] = False
        if markers == "GainTapered only":
            state.get_prop_dict("/devices/0/inputs/1/IOType")["panel_readback"] = False
    code, commands = session("--set-gain", "1", "37", receipt=lambda: [None])
    assert code == 1 and not any(c.startswith("set ") for c in commands)
    assert json.loads(capsys.readouterr().out)["result"] == "unavailable"


@pytest.mark.parametrize("db", [None, 66, 31.5])
def test_engine_mixer_requires_measured_ineligible_gain(session, gains, observer, capsys, db):
    gains["value"] = NONCE + MIXER + " gain1"
    observer.state.get_prop_dict(GAIN_PATHS[1])["value"] = db
    code, commands = session("--set-gain", "1", "37", receipt=lambda: [None])
    assert code == 1 and not any(c.startswith("set ") for c in commands)
    assert json.loads(capsys.readouterr().out)["result"] == "unavailable"


def test_engine_mixer_tags_require_mixer_profile(session, gains, capsys):
    gains["value"] = NONCE + OUTPUTS
    code, commands = session("--mute")
    assert code == 1 and not any(c.startswith("set ") for c in commands)
    assert json.loads(capsys.readouterr().out)["result"] == "unavailable"


@pytest.mark.parametrize("number", ["37.00", "37e0", "37.00000000000000001"])
def test_engine_gain_receipt_requires_canonical_decimal(client, number):
    conn = client.Conn.__new__(client.Conn)
    conn.engine = True
    params = dict(PARAMS, expected="31.0", next_panel=NEXT)
    receipt = dict(path=GAIN_PATHS[0], parameters=params, data=37.0)
    conn.buf = json.dumps(receipt).replace("37.0", number).encode() + client.NUL
    with pytest.raises(ValueError, match="noncanonical"):
        next(conn.messages(None))


@pytest.mark.parametrize("failure,result", [
    ("stale", "declined"), ("integer receipt", "unknown"), ("lost eligibility", "unknown"),
    ("changed source", "unknown"), ("ineligible movement", "unknown"), ("no newer pulse", "unknown"),
])
def test_engine_needs_current_gain_after_set(session, gains, observer, capsys, failure, result):
    state = observer.state
    path = GAIN_PATHS[0]
    params = dict(PARAMS, expected="31.0")
    if failure == "ineligible movement":
        gains["value"] = NONCE + MIXER + " gain1"

    def applied():
        if failure == "stale":
            return [dict(path=path, parameters=params, error="openapollo.panel_declined")]
        value = 37 if failure == "integer receipt" else 37.0
        state.get_prop_dict(path)["value"] = 37
        state.get_prop_dict("/MeterPulse")["value"] = 2
        offered = {"lost eligibility": " gain2", "ineligible movement": " gain1"}
        gains["value"] = NEXT + MIXER + offered.get(failure, " gain1 gain2")
        return [dict(path=path, data=value, parameters=dict(params, next_panel=NEXT)),
                dict(path="/MeterPulse/value", data=2)]

    def after_get(tag):
        if tag != 3:
            return []
        if failure == "lost eligibility":
            # The first reread is already a different grant. The client
            # must stop there, before the next heartbeat or another GET.
            return []
        if failure == "no newer pulse":
            return [dict(path="/MeterPulse/value", data=2), None]
        if failure == "changed source":
            state.get_prop_dict("/devices/0/inputs/0/IOType")["value"] = "Line"
        if failure == "ineligible movement":
            state.get_prop_dict(GAIN_PATHS[1])["value"] = 33
        state.get_prop_dict("/MeterPulse")["value"] = 3
        return [dict(path="/MeterPulse/value", data=3)]

    code, commands = session("--set-gain", "1", "37", receipt=applied, after_get=after_get)
    assert code == 1 and sum(c.startswith("set ") for c in commands) == 1
    if failure in ("lost eligibility", "ineligible movement"):
        expected = ["1", "3"] if failure == "lost eligibility" else ["1", "3", "4"]
        assert [c.split("func_id=")[-1] for c in commands if c.startswith("get ")] == expected
    assert json.loads(capsys.readouterr().out) == dict(device="0", result=result, snapshot={})


PREAMP_1 = "/devices/0/inputs/0/preamps/0"
PREAMP_2 = "/devices/0/inputs/1/preamps/0"
LOWCUT = PREAMP_1 + "/LowCut/value"
PHASE = PREAMP_2 + "/Phase/value"
PREAMP_KEYS = " gain1 lowcut1 phase1 gain2 lowcut2 phase2"
PREAMP_OFFER = MIXER + PREAMP_KEYS


@pytest.fixture
def preamps(gains, observer):
    gains["value"] = NONCE + PREAMP_OFFER
    for channel, preamp in enumerate((PREAMP_1, PREAMP_2), 1):
        for prop, action in (("LowCut", "lowcut"), ("Phase", "phase")):
            observer.state.get_prop_dict(f"{preamp}/{prop}").update(
                panel_action=f"{action}{channel}", panel_readback=True, readonly=True, value=False)
    return gains


SOURCE_1 = "/devices/0/inputs/0/IOType/value"
SOURCE_2 = "/devices/0/inputs/1/IOType/value"
PAD_1 = PREAMP_1 + "/Pad/value"
PAD_2 = PREAMP_2 + "/Pad/value"


@pytest.fixture
def relays(preamps, observer):
    for channel, (source, pad) in enumerate(((SOURCE_1, PAD_1), (SOURCE_2, PAD_2)), 1):
        observer.state.get_prop_dict(source).update(panel_action=f"source{channel}", value="Mic")
        observer.state.get_prop_dict(pad).update(panel_action=f"pad{channel}", value=True)
    return preamps


@pytest.mark.parametrize("options,path,before,target,initial,following", [
    (("--set-preamp", "1", "lowcut", "on"), LOWCUT, False, True, PREAMP_KEYS, PREAMP_KEYS),
    (("--set-preamp", "1", "lowcut", "on"), LOWCUT, False, True, " lowcut1 link1", " lowcut1"),
    (("--set-gain", "2", "31"), GAIN_PATHS[1], 32.0, 31.0, " gain2", " link1 gain2"),
    (("--set-preamp", "2", "phase", "off"), PHASE, True, False,
     " gain1 lowcut1 phase1 phase2", " gain1 lowcut1 phase1 phase2"),
    (("--set-preamp", "2", "phase", "on"), PHASE, False, True, " phase2", " phase2"),
    (("--set-preamp", "1", "source", "line"), SOURCE_1, "Mic", "Line",
     " phase1 source1 pad1 gain2 pad2", " phase1 source1 gain2 pad2"),
    (("--set-preamp", "2", "source", "mic"), SOURCE_2, "Line", "Mic",
     " source1 pad1 source2", " source1 pad1 source2 pad2"),
    (("--set-preamp", "1", "source", "mic"), SOURCE_1, "Line", "Mic", " source1", " source1"),
    (("--set-preamp", "2", "source", "line"), SOURCE_2, "Mic", "Line", " source2", " source2"),
    (("--set-preamp", "1", "pad", "off"), PAD_1, True, False, " pad1", " pad1"),
    (("--set-preamp", "2", "pad", "on"), PAD_2, False, True, " gain1 source2 pad2", " gain1 source2 pad2"),
    (("--set-gain", "2", "48"), GAIN_PATHS[1], 47.0, 48.0, " source1 pad1 gain2 source2", " gain2"),
    (("--set-output", "level", "-96"), ACTIONS["level"], -95.5, -96.0, " gain1", " gain1 source1 pad1 source2"),
])
def test_engine_guarded_preamp(session, relays, observer, capsys, options, path, before, target, initial, following):
    state = observer.state
    prop = state.get_prop_dict(path)
    prop["value"] = before
    relays["value"] = NONCE + MIXER + initial
    if "link1" in initial + following:
        mark_pair(state)
    if options[0] == "--set-gain":
        state.get_prop_dict(SOURCE_2)["value"] = "Line"
    if initial == " phase2":
        state.get_prop_dict(PREAMP_2 + "/LowCut").pop("panel_action")
        state.get_prop_dict(PREAMP_1 + "/HiZ").update(panel_readback=True, value=None)
    params = dict(PARAMS, expected=before if isinstance(before, str) else json.dumps(before), next_panel=NEXT)

    def pulse(tick):
        state.get_prop_dict("/MeterPulse")["value"] = tick
        return [dict(path="/MeterPulse/value", data=tick)]

    def applied():
        prop["value"] = target
        relays["value"] = NEXT + MIXER + following
        return [dict(path=path, data=target, parameters=params), *pulse(2)]

    code, commands = session(*options, receipt=applied,
                             after_get=lambda tag: pulse(3) if tag == 3 else [])
    assert code == 0
    assert commands[3] == (f"set {path}?if_panel={NONCE}&expected={params['expected']}"
                           f"&until_ns=125000000000&func_id=2 {json.dumps(target)}")
    assert [c.split("&func_id=")[-1] for c in commands[4:]] == ["3", "4"]
    assert json.loads(capsys.readouterr().out) == dict(device="0", result="confirmed", snapshot={path: target})


@pytest.mark.parametrize("path,update", [
    ("/devices/0/PanelControls", {"value": NONCE + MIXER + " gain1 phase1 lowcut1"}),
    ("/devices/0/PanelControls", {"value": NONCE + MIXER + " phase2 lowcut1"}),
    ("/devices/0/PanelControls", {"value": NONCE + MIXER + " gain1 lowcut01"}),
    ("/devices/0/PanelControls", {"value": NONCE + MIXER + " lowcut1 lowcut1"}),
    ("/devices/0/PanelControls", {"value": NONCE + MIXER + " lowcut1 phase3"}),
    ("/devices/0/PanelControls", {"value": NONCE + MIXER + " gain1 phase1"}),
    ("/devices/0/PanelControls", {"value": NONCE + OUTPUTS + " lowcut1"}),
    (LOWCUT, {"panel_action": "lowcut2"}),
    (LOWCUT, {"panel_action": None}),
    (LOWCUT, {"type": "float"}),
    (LOWCUT, {"value": 0}),
    (LOWCUT, {"value": True}),
    (LOWCUT, {"readonly": False}),
    (LOWCUT, {"panel_readback": False}),
    (PREAMP_1 + "/Pad", {"panel_action": "lowcut1"}),
    ("/devices/0/inputs/0/Stereo", {"panel_action": "lowcut1"}),
    ("/devices/0/inputs/0/Solo", {"panel_action": "lowcut1"}),
    ("/MeterPulse", {"panel_action": "lowcut1"}),
    (PREAMP_1 + "/HiZ", {"panel_readback": True, "value": True}),
    (PREAMP_1 + "/HiZ", {"panel_readback": True, "value": None}),
    (PREAMP_1 + "/HiZ", {"panel_readback": True, "value": 0}),
])
def test_engine_preamp_switch_rejects_bad_metadata_or_consent(session, preamps, observer, capsys, path, update):
    observer.state.get_prop_dict(path).update(update)
    code, commands = session("--set-preamp", "1", "lowcut", "on")
    assert code == 1 and not any(command.startswith("set ") for command in commands)
    assert json.loads(capsys.readouterr().out)["result"] == "unavailable"


def test_switch_alone_cannot_offer_a_zero_mic_reading(session, preamps, observer, capsys):
    preamps["value"] = NONCE + MIXER + " lowcut1"
    observer.state.get_prop_dict("/devices/0/inputs/0/IOType")["value"] = "Mic"
    observer.state.get_prop_dict(PREAMP_1 + "/Gain")["value"] = 0
    code, commands = session("--set-preamp", "1", "lowcut", "on")
    assert code == 1 and not any(command.startswith("set ") for command in commands)
    assert json.loads(capsys.readouterr().out)["result"] == "unavailable"


@pytest.mark.parametrize("path,update", [
    ("/devices/0/PanelControls", {"value": NEXT + MIXER + " lowcut1"}),
    ("/devices/0/inputs/0/IOType", {"value": "Line"}),
    (PREAMP_1 + "/HiZ", {"panel_readback": True, "value": True}),
    (PREAMP_1 + "/HiZ", {"panel_readback": True, "value": None}),
    (PREAMP_1 + "/HiZ", {"panel_readback": False}),
    (PREAMP_2 + "/HiZ", {"panel_readback": True, "value": True}),
    (PHASE, {"value": True}),
    (PHASE, {"panel_action": None}),
    (PHASE, {"value": None}),
    (PHASE, {"panel_readback": False}),
])
def test_engine_preamp_switch_requires_stable_confirmation(session, preamps, observer, capsys, path, update):
    state = observer.state
    state.get_prop_dict(PREAMP_1 + "/HiZ").update(panel_readback=True, value=False)
    state.add_runtime_property(PREAMP_2 + "/HiZ", dict(type="bool", readonly=True, panel_readback=True, value=False))
    # Withhold the second lane but keep validating its static switch metadata and readings.
    offer = MIXER + " gain1 lowcut1 phase1"
    preamps["value"] = NONCE + offer

    def applied():
        state.get_prop_dict(LOWCUT)["value"] = True
        preamps["value"] = NEXT + offer
        state.get_prop_dict("/MeterPulse")["value"] = 2
        return [dict(path=LOWCUT, data=True, parameters=dict(PARAMS, next_panel=NEXT)),
                dict(path="/MeterPulse/value", data=2)]

    def after_get(tag):
        if tag != 3:
            return []
        state.get_prop_dict(path).update(update)
        state.get_prop_dict("/MeterPulse")["value"] = 3
        return [dict(path="/MeterPulse/value", data=3)]

    code, commands = session("--set-preamp", "1", "lowcut", "on", receipt=applied, after_get=after_get)
    assert code == 1 and sum(command.startswith("set ") for command in commands) == 1
    assert json.loads(capsys.readouterr().out) == dict(device="0", result="unknown", snapshot={})


@pytest.mark.parametrize("suffix,path,update", [
    (" source1", SOURCE_1, {"value": "Line"}),  # Already there.
    (" source1", SOURCE_1, {"value": "mic"}),
    (" source1", SOURCE_1, {"panel_action": "source2"}),
    (" source1", SOURCE_1, {"panel_readback": False}),
    (" source1", PAD_1, {"value": 1}),
    (" source1", PAD_2, {"panel_action": "pad1"}),
    (" source1", PHASE, {"panel_action": "source1"}),
    (" source1 pad2", SOURCE_2, {"value": "Line"}),
    (" source1 source1", SOURCE_1, {}),
    (" pad1 source1", SOURCE_1, {}),
    (" source2", SOURCE_1, {}),
])
def test_engine_source_requires_consent(session, relays, observer, capsys, suffix, path, update):
    relays["value"] = NONCE + MIXER + suffix
    observer.state.get_prop_dict(path).update(update)
    code, commands = session("--set-preamp", "1", "source", "line")
    assert code == 1 and not any(command.startswith("set ") for command in commands)
    assert json.loads(capsys.readouterr().out)["result"] == "unavailable"


@pytest.mark.parametrize("data,path,update", [
    (True, SOURCE_1, {}),
    ("line", SOURCE_1, {}),
    ("Line", SOURCE_1, {"value": "Mic"}),
    ("Line", SOURCE_2, {"value": "Line"}),
    ("Line", PAD_1, {"value": False}),
    ("Line", PAD_2, {"value": False}),
    ("Line", PAD_2, {"panel_action": None}),
    ("Line", "/devices/0/PanelControls", {"value": NEXT + MIXER + " source1 source2 pad2"}),
    ("Line", "/devices/0/PanelControls", {"value": NEXT + MIXER + " source1"}),
])
def test_engine_source_needs_exact_successor(session, relays, observer, capsys, data, path, update):
    state = observer.state
    relays["value"] = NONCE + MIXER + " source1 pad1 source2"

    def applied():
        state.get_prop_dict(SOURCE_1)["value"] = "Line"
        relays["value"] = NEXT + MIXER + " source1 source2"
        state.get_prop_dict(path).update(update)
        params = dict(PARAMS, expected="Mic", next_panel=NEXT)
        replies = [dict(path=SOURCE_1, data=data, parameters=params)]
        if data == "Line":
            state.get_prop_dict("/MeterPulse")["value"] = 2
            replies.append(dict(path="/MeterPulse/value", data=2))
        return replies

    code, commands = session("--set-preamp", "1", "source", "line", receipt=applied)
    assert len(commands) == (5 if data == "Line" else 4)
    captured = capsys.readouterr()
    assert "heartbeat stopped" not in captured.err
    assert code == 1 and sum(command.startswith("set ") for command in commands) == 1
    assert json.loads(captured.out) == dict(device="0", result="unknown", snapshot={})


STEREO = [f"/devices/0/inputs/{i}/Stereo/value" for i in (0, 1)]
UNLINKED = " gain1 lowcut1 phase1 source1 link1 gain2 lowcut2 phase2 source2"


def mark_pair(state):
    for path in STEREO:
        state.get_prop_dict(path).update(value=False, panel_readback=True, readonly=True, type="bool")
    state.get_prop_dict(STEREO[0])["panel_action"] = "link1"
    for path in (SOURCE_1, SOURCE_2):
        state.get_prop_dict(path)["value"] = "Line"


@pytest.fixture
def pair(relays, observer):
    mark_pair(observer.state)
    relays["value"] = NONCE + MIXER + UNLINKED
    return relays


@pytest.mark.parametrize("path,update", [
    (STEREO[0], {"panel_action": "link2"}),
    (STEREO[1], {"panel_action": "link1"}),
    (STEREO[1], {"value": True}),
    (STEREO[1], {"value": 0}),
    (STEREO[1], {"readonly": False}),
    (STEREO[0], {"type": "string"}),
    (STEREO[1], {"panel_readback": False}),
    (GAIN_PATHS[1], {"panel_readback": False}),
    ("/devices/0/PanelControls", {"value": NONCE + MIXER + PREAMP_KEYS}),
    ("/devices/0/PanelControls", {"value": NONCE + MIXER + " gain2 link1"}),
    ("/devices/0/PanelControls", {"value": NONCE + MIXER + " link1 link1"}),
])
def test_link_requires_pair(session, pair, observer, capsys, path, update):
    observer.state.get_prop_dict(path).update(update)
    code, commands = session("--set-preamp", "1", "link", "on")
    assert code == 1 and not any(c.startswith("set ") for c in commands)
    assert json.loads(capsys.readouterr().out)["result"] == "unavailable"


@pytest.mark.parametrize("case", ["on", "off", "split", "lost", "gain", "peer", "independent", "changed"])
def test_link_confirmation(session, pair, observer, capsys, case):
    state = observer.state
    target = case != "off"
    if not target:
        for path in STEREO:
            state.get_prop_dict(path)["value"] = True
        pair["value"] = NONCE + MIXER + " link1"
    params = dict(PARAMS, expected=json.dumps(not target))

    def pulse(tick):
        state.get_prop_dict("/MeterPulse")["value"] = tick
        return [dict(path="/MeterPulse/value", data=tick)]

    def applied():
        if case == "changed":
            return [dict(path=STEREO[0], parameters=params, error="openapollo.panel_changed")]
        pair["value"] = NEXT + MIXER + (" link1" if target else UNLINKED)
        for path in STEREO:
            state.get_prop_dict(path)["value"] = target
        if case == "split":
            state.get_prop_dict(STEREO[1])["value"] = False
        elif case == "lost":
            pair["value"] = NEXT + MIXER
        elif case == "gain":
            state.get_prop_dict(GAIN_PATHS[1])["value"] += 1
        elif case == "independent":
            pair["value"] += " gain2"
        return [dict(path=STEREO[0], data=target, parameters=dict(params, next_panel=NEXT)), *pulse(2)]

    def after_get(tag):
        if tag == 3 and case in ("on", "off", "peer"):
            if case == "peer":
                state.get_prop_dict(STEREO[1])["panel_readback"] = False
            return pulse(3)
        return []

    code, commands = session("--set-preamp", "1", "link", "on" if target else "off",
                             receipt=applied, after_get=after_get)
    assert [c for c in commands if c.startswith("set ")] == [
        f"set {STEREO[0]}?if_panel={NONCE}&expected={params['expected']}"
        f"&until_ns=125000000000&func_id=2 {json.dumps(target)}"]
    result = "confirmed" if case in ("on", "off") else "changed" if case == "changed" else "unknown"
    assert code == int(result != "confirmed")
    snapshot = dict.fromkeys(STEREO, target) if not code else {}
    assert json.loads(capsys.readouterr().out) == dict(device="0", result=result, snapshot=snapshot)


MONITOR = "/devices/0/inputs/0/InputMonitoring/value"
INPUT_MUTE = "/devices/0/inputs/0/MonitorMute/value"
DIRECT = "/devices/0/inputs/0/DirectMonitor/value"
SENDS = " gain1 lowcut1 phase1 monitor1 imute1 gain2 lowcut2 phase2 monitor2 imute2"
IDLE = SENDS.replace(" monitor1", " source1 link1 monitor1").replace(" monitor2", " source2 monitor2")


@pytest.fixture
def sends(pair, observer):
    state = observer.state
    for i in range(2):
        for name, key in (("InputMonitoring", "monitor"), ("MonitorMute", "imute")):
            path = f"/devices/0/inputs/{i}/{name}"
            state.add_runtime_property(path, dict(type="bool", readonly=True, value=False))
            state.get_prop_dict(path).update(panel_session=True, panel_action=f"{key}{i + 1}")
    pair["value"] = NONCE + MIXER + IDLE
    return pair


def test_engine_monitoring_passive(session, sends, observer, capsys):
    sends["value"] = ""

    def change(tag):
        if tag == 1 and observer.state.get_prop_dict(PATH)["value"] is True:
            observer.state.get_prop_dict(INPUT_MUTE)["value"] = True
        return []

    code, commands = session("--watch", after_get=change)
    assert code == 1  # EOF
    snapshot, update = map(json.loads, capsys.readouterr().out.splitlines())
    assert snapshot["snapshot"][DIRECT] == "off"
    assert MONITOR not in snapshot["snapshot"] and INPUT_MUTE not in snapshot["snapshot"]
    assert snapshot["session"][MONITOR] is snapshot["session"][INPUT_MUTE] is False
    assert update["session"] == {INPUT_MUTE: True}
    assert all(c.startswith(("get ", "subscribe ")) for c in commands)


@pytest.mark.parametrize("path,update", [
    (MONITOR, {"panel_readback": True}), (INPUT_MUTE, {"panel_session": 1}),
    (INPUT_MUTE, {"panel_session": False}), (INPUT_MUTE, {"readonly": 1}),
    (MONITOR, {"type": "string"}), (INPUT_MUTE, {"value": 0}),
    (MONITOR, {"panel_action": "monitor2"}), (DIRECT, {"panel_session": True}),
    (DIRECT, {"value": "unknown"}), (DIRECT, {"value": "on"}),
    (DIRECT, {"panel_readback": False}), (DIRECT, {"readonly": False}),
    ("/devices/0/PanelControls", {"value": NONCE + MIXER + IDLE.replace(" imute1", "")}),
    ("/devices/0/PanelControls", {"value": NONCE + MIXER + IDLE.replace(" phase1", "")}),
    ("/devices/0/PanelControls", {"value": NONCE + MIXER + IDLE.replace("monitor1 imute1", "imute1 monitor1")}),
])
def test_engine_monitoring_rejects_bad_offer(session, sends, observer, capsys, path, update):
    observer.state.get_prop_dict(path).update(update)
    code, commands = session("--set-preamp", "1", "monitoring", "on")
    assert code == 1 and not any(c.startswith("set ") for c in commands)
    assert json.loads(capsys.readouterr().out)["result"] == "unavailable"


def remove_peer_session(observer, sends):
    device = observer.state.root["children"]["devices"]["children"]["0"]
    props = device["children"]["inputs"]["children"]["1"]["properties"]
    del props["InputMonitoring"], props["MonitorMute"]
    sends["value"] = sends["value"].replace(" monitor2 imute2", "")


@pytest.mark.parametrize("case", ["on", "unknown", "alias", "child", "marker"])
def test_engine_monitoring_mixed_routes(session, sends, observer, capsys, case):
    remove_peer_session(observer, sends)
    device = observer.state.root["children"]["devices"]["children"]["0"]
    if case == "alias":
        device["properties"]["inputs/0/DirectMonitor"] = dict(type="string", readonly=True,
                                                              panel_readback=True, value="on")
    elif case == "child":
        device["children"]["inputs/0"] = {}
    elif case == "marker":
        device["properties"]["Other"] = dict(panel_readback=1)
    else:
        observer.state.get_prop_dict("/devices/0/inputs/1/DirectMonitor")["value"] = case
    code, commands = session("--set-preamp", "1", "monitoring", "on")
    assert code == 1 and not any(c.startswith("set ") for c in commands)
    assert json.loads(capsys.readouterr().out)["result"] == "unavailable"


@pytest.mark.parametrize("field", ["monitoring", "mute"])
def test_legacy_has_no_monitoring_action(session, pair, capsys, field):
    code, commands = session("--set-preamp", "1", field, "on")
    assert code == 1 and not any(c.startswith("set ") for c in commands)
    assert json.loads(capsys.readouterr().out)["result"] == "unavailable"


@pytest.mark.parametrize("case", [
    "enable", "disable", "mute", "unmute", "silent", "muted", "wrong", "peer", "lost", "relay", "late",
    "silent-link", "muted-source", "mixed-peer",
])
def test_engine_monitoring_confirmation(session, sends, observer, capsys, case):
    state = observer.state
    if case == "mixed-peer":
        remove_peer_session(observer, sends)
    mute = case in ("mute", "unmute", "silent", "silent-link")
    path = INPUT_MUTE if mute else MONITOR
    target = case not in ("disable", "unmute")
    if case in ("disable", "mute", "unmute"):
        state.get_prop_dict(MONITOR)["value"] = True
    if case in ("disable", "mute"):
        state.get_prop_dict(DIRECT)["value"] = "on"
        sends["value"] = NONCE + MIXER + SENDS
    if case in ("muted", "unmute", "muted-source"):
        state.get_prop_dict(INPUT_MUTE)["value"] = True
    direct = "off" if case in ("disable", "mute", "silent", "muted", "silent-link", "muted-source") else "on"
    params = dict(PARAMS, expected=json.dumps(not target), next_panel=NEXT)

    def pulse(tick):
        state.get_prop_dict("/MeterPulse")["value"] = tick
        return [dict(path="/MeterPulse/value", data=tick)]

    def applied():
        state.get_prop_dict(path)["value"] = target
        state.get_prop_dict(DIRECT)["value"] = direct
        sends["value"] = NEXT + MIXER + (IDLE if direct == "off" or case == "relay" else SENDS)
        if case == "wrong":
            state.get_prop_dict(DIRECT)["value"] = "off"
        elif case == "peer":
            state.get_prop_dict("/devices/0/inputs/1/MonitorMute")["value"] = True
        elif case == "silent-link":
            sends["value"] = sends["value"].replace(" link1", "")
        elif case == "muted-source":
            sends["value"] = sends["value"].replace(" source2", "")
        elif case == "mixed-peer":
            state.get_prop_dict("/devices/0/inputs/1/DirectMonitor")["value"] = "on"
            sends["value"] = sends["value"].replace(" monitor2 imute2", "")
        elif case == "lost":
            sends["value"] = sends["value"].replace(" monitor2 imute2", "")
        return [dict(path=path, data=target, parameters=params), *pulse(2)]

    success = case in ("enable", "disable", "mute", "unmute", "silent", "muted")

    def after_get(tag):
        if tag == 3 and (success or case == "late"):
            if case == "late":
                state.get_prop_dict(DIRECT)["value"] = "unknown"
            return pulse(3)
        return []

    code, commands = session("--set-preamp", "1", "mute" if mute else "monitoring", "on" if target else "off",
                             receipt=applied, after_get=after_get)
    assert [c for c in commands if c.startswith("set ")] == [
        f"set {path}?if_panel={NONCE}&expected={params['expected']}&until_ns=125000000000&func_id=2 {json.dumps(target)}"]
    result = "confirmed" if success else "unknown"
    assert code == int(result != "confirmed")
    snapshot = {path: target, DIRECT: direct} if not code else {}
    captured = capsys.readouterr()
    assert "heartbeat stopped" not in captured.err
    assert json.loads(captured.out) == dict(device="0", result=result, snapshot=snapshot)


def test_engine_monitoring_link_roundtrip(session, sends, observer, capsys):
    state = observer.state
    for path in (MONITOR, INPUT_MUTE):
        state.get_prop_dict(path)["value"] = True

    def pulse():
        prop = state.get_prop_dict("/MeterPulse")
        prop["value"] += 1
        return [dict(path="/MeterPulse/value", data=prop["value"])]

    def applied():
        for path in STEREO:
            state.get_prop_dict(path)["value"] = linked
        sends["value"] = successor + MIXER + (" link1" if linked else IDLE)
        params = dict(PARAMS, if_panel=nonce, expected=json.dumps(not linked), next_panel=successor)
        return [dict(path=STEREO[0], data=linked, parameters=params), *pulse()]

    for linked, nonce, successor in ((True, NONCE, NEXT), (False, NEXT, "c" * 32)):
        code, commands = session("--set-preamp", "1", "link", "on" if linked else "off",
                                 receipt=applied, after_get=lambda tag: pulse() if tag == 3 else [])
        assert code == 0 and sum(c.startswith("set ") for c in commands) == 1
        assert json.loads(capsys.readouterr().out)["snapshot"] == dict.fromkeys(STEREO, linked)
