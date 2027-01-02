"""Guarded input insert edits over a scripted mixer connection."""

import json

import pytest

from protocol import parse_command
from test_oa_daemon_client import Server, client, dispatch, run


SLOT = "/devices/0/inputs/2/effects/0"
PATH = SLOT + "/EffectName/value"
TAP = "/devices/0/inputs/2/RecordPreEffects/value"
BEFORE = "a" * 32
AFTER = "b" * 32
LOAD = "c" * 32
NEW_LOAD = "d" * 32
REPLACE = ("set", "--if-chain", BEFORE, "--replace-load", LOAD)
TITLE = 'Stereo "Wide" \\ versión\n2'


def tree_reply(command, *, token=BEFORE, name="", load="", status="", supported=True,
               online=True, readonly=True, instance=None, maximum=4, record_pre=True,
               replacement=None):
    def node(values=None, **children):
        return dict(properties={key: {"value": value} for key, value in (values or {}).items()},
                    children=children)

    slot = node(dict(EffectName=name, EffectInstance=int(bool(name)) if instance is None else instance,
                     Status=status))
    if load:
        slot["properties"]["PluginLoadId"] = dict(type="string", value=load, readonly=True)
    row = node(dict(RecordPreEffects=record_pre), effects=node(**{"0": slot}))
    if token is not None:
        row["properties"]["NativeChainId"] = dict(type="string", value=token, readonly=readonly)
    device = node(dict(DeviceOnline=online), inputs=node(**{"2": row}))
    root = node(dict(NativeChainSupported=supported, NativePluginHosting=True,
                     NativeMaxInserts=maximum), devices=node(**{"0": device}))
    if replacement is not None:
        root["properties"]["NativeReplacementSupported"] = dict(value=replacement)
    return {"path": "/", "parameters": {"func_id": int(command.raw_params["func_id"])},
            "data": root}


@pytest.mark.parametrize("remove", [False, True])
def test_chain_read_and_edit(client, capsys, remove):
    before_name, before_load = (TITLE, LOAD) if remove else ("", "")
    after_name, after_load = ("", "") if remove else (TITLE, LOAD)
    sent = []

    def reply(text):
        command = parse_command(text)
        if command.verb == "set":
            sent.append(command)
            return [{"path": PATH, "data": "push"},
                    {"path": PATH, "parameters": {"func_id": 7, "if_chain": BEFORE},
                     "data": command.value}]
        return [tree_reply(command, token=AFTER, name=after_name, load=after_load) if sent
                else tree_reply(command, name=before_name, load=before_load)]

    srv = Server(reply)
    assert run(client, srv, "get", "--chain", SLOT) == 0
    before = json.loads(capsys.readouterr().out)
    assert before == dict(path=SLOT, NativeChainId=BEFORE, EffectName=before_name,
                          PluginLoadId=before_load, RecordPreEffects=True, Status="")
    srv = Server(reply)
    if remove:
        argv = (f"{PATH}?if_chain={BEFORE}&func_id=7", "")
    else:
        argv = ("--if-chain", BEFORE, f"{SLOT}?func_id=7", TITLE)
    assert run(client, srv, "set", *argv) == 0
    assert len(sent) == 1 and sent[0].value == after_name
    assert srv.commands[0].endswith("&func_id=8")
    assert srv.commands[1] == f"set {PATH}?if_chain={BEFORE}&func_id=7 {json.dumps(after_name)}"
    assert srv.commands[2].endswith("&func_id=9")
    assert json.loads(capsys.readouterr().out) == dict(
        before, NativeChainId=AFTER, EffectName=after_name, PluginLoadId=after_load)


@pytest.mark.parametrize("view,value", [
    (dict(token=None), TITLE), (dict(token=AFTER), TITLE),
    (dict(token=BEFORE.upper()), TITLE), (dict(readonly=1), TITLE),
    (dict(supported=1), TITLE), (dict(online=False), TITLE),
    (dict(record_pre=1), TITLE), (dict(maximum=0), TITLE),
    (dict(status="Loading"), TITLE), (dict(instance=False), TITLE),
    (dict(name="occupied", load=LOAD), TITLE),
    (dict(name="occupied"), ""), ({}, ""),
])
def test_chain_preflight_requires_current_identity(client, capsys, view, value):
    srv = Server(lambda text: [tree_reply(parse_command(text), **view)])
    assert run(client, srv, "set", "--if-chain", BEFORE, SLOT, value) == 1
    assert len(srv.commands) == 1 and srv.commands[0].startswith("get /?")
    output = capsys.readouterr()
    assert not output.out
    assert "inspection failed" in output.err


@pytest.mark.parametrize("reply_kind,get_after,unknown", [
    ("stale", False, False),
    ("indeterminate", False, True),
    ("retire failed", False, True),
    ("untagged refusal", False, True),
    ("disconnected", False, True),
    ("wrong guard", False, True),
    ("unsolicited guard", False, True),
    ("wrong echo", False, True),
    ("contradictory reply", False, True),
    ("unchanged ID", True, True),
    ("wrong name", True, True),
])
def test_chain_set_failure_never_resends(client, capsys, reply_kind, get_after, unknown):
    def reply(text):
        command = parse_command(text)
        if command.verb == "get":
            if command.raw_params["func_id"] == "2":
                return [tree_reply(command)]
            token = BEFORE if reply_kind == "unchanged ID" else AFTER
            name = "other" if reply_kind == "wrong name" else TITLE
            return [tree_reply(command, token=token, name=name, load=LOAD)]
        if reply_kind == "disconnected":
            return [None]
        if reply_kind == "untagged refusal":
            return [{"path": PATH, "error": "refused"}]
        response = dict(path=PATH, parameters=dict(func_id=1, if_chain=BEFORE))
        if reply_kind == "stale":
            response["error"] = "openapollo.stale_chain"
        elif reply_kind == "indeterminate":
            response["error"] = "openapollo.plugin_transaction_indeterminate"
        elif reply_kind == "retire failed":
            response["error"] = "openapollo.cleanup_failed"
        else:
            response["data"] = "wrong" if reply_kind == "wrong echo" else TITLE
            if reply_kind == "wrong guard":
                response["parameters"]["if_chain"] = AFTER
            elif reply_kind == "unsolicited guard":
                response["parameters"]["if_plugin"] = LOAD
            elif reply_kind == "contradictory reply":
                response["error"] = "openapollo.stale_chain"
        return [response]

    srv = Server(reply)
    assert run(client, srv, "set", "--if-chain", BEFORE, SLOT, TITLE) == 1
    assert len(srv.commands) == (3 if get_after else 2)
    assert sum(cmd.startswith("set ") for cmd in srv.commands) == 1
    result = capsys.readouterr()
    assert not result.out
    assert ("outcome unknown" in result.err) is unknown
    if not unknown:
        assert "openapollo.stale_chain" in result.err


def test_replace_synthetic_chain(client, monkeypatch, capsys):
    from test_plugin_chain_guard import ID, LOAD as load_path, edit, fixture

    state, helper, _, _, _, daemon, peer = fixture(maximum=1)
    assert edit(daemon, peer, state.get_value(ID)) is None
    chain, load = state.get_value(ID), state.get_value(load_path)
    sent = []
    assert dispatch(client, monkeypatch, daemon, "set", "--if-chain", chain, "--replace-load",
                    load, f"{SLOT}?func_id=7", "second", after_send=sent.append) == 0
    assert len(sent) == 3 and "NativeReplacementSupported" in sent[0]
    assert sent[1] == f'set {PATH}?if_chain={chain}&if_plugin={load}&func_id=7 "second"'
    result = json.loads(capsys.readouterr().out)
    assert result["NativeChainId"] == state.get_value(ID) != chain
    assert result["PluginLoadId"] == state.get_value(load_path) == helper.get_value(load_path) != load
    assert result["EffectName"] == state.get_value(PATH) == helper.get_value(PATH) == "second"


@pytest.mark.parametrize("override", [
    dict(token=AFTER), dict(load=NEW_LOAD), dict(name="", load=""), dict(name=TITLE),
    dict(replacement=None), dict(replacement=False), dict(replacement=1),
])
def test_replace_requires_current_load_and_capability(client, capsys, override):
    view = dict(name="first", load=LOAD, replacement=True)
    view.update(override)
    srv = Server(lambda text: [tree_reply(parse_command(text), **view)])
    assert run(client, srv, *REPLACE, SLOT, TITLE) == 1
    assert len(srv.commands) == 1 and srv.commands[0].startswith("get /?")
    assert "inspection failed" in capsys.readouterr().err


@pytest.mark.parametrize("fault", [
    "missing load echo", "wrong load echo", "wrong chain echo", "wrong title echo",
    "same chain", "same load", "missing load", "wrong title",
])
def test_replace_rejects_bad_echo_or_readback(client, capsys, fault):
    def reply(text):
        command = parse_command(text)
        if command.verb == "set":
            params = dict(func_id=1, if_chain=BEFORE, if_plugin=LOAD)
            if fault == "missing load echo":
                del params["if_plugin"]
            elif fault == "wrong load echo":
                params["if_plugin"] = NEW_LOAD
            elif fault == "wrong chain echo":
                params["if_chain"] = AFTER
            return [dict(path=PATH, parameters=params,
                         data="other" if fault == "wrong title echo" else TITLE)]
        if command.raw_params["func_id"] == "2":
            return [tree_reply(command, name="first", load=LOAD, replacement=True)]
        return [tree_reply(command, replacement=True, token=BEFORE if fault == "same chain" else AFTER,
                           load={"same load": LOAD, "missing load": ""}.get(fault, NEW_LOAD),
                           name="other" if fault == "wrong title" else TITLE)]

    srv = Server(reply)
    assert run(client, srv, *REPLACE, SLOT, TITLE) == 1
    assert len(srv.commands) == (2 if fault.endswith("echo") else 3)
    assert sum(cmd.startswith("set ") for cmd in srv.commands) == 1
    result = capsys.readouterr()
    assert not result.out and "outcome unknown" in result.err


@pytest.mark.parametrize("argv", [
    ("set", "--if-chain", BEFORE, TAP, "True"),
    ("set", "--if-chain", BEFORE, TAP, "0"),
    ("set", "--if-chain", BEFORE, TAP, '"false"'),
    ("set", "--if-chain", BEFORE, TAP.removesuffix("/value"), "true"),
    ("set", "--if-chain", BEFORE, TAP.replace("/2/", "/02/"), "false"),
    ("set", "--if-chain", BEFORE, TAP.replace("devices/0", "devices/1"), "false"),
    ("set", f"{TAP}?if_chain={BEFORE}", "true"),
    ("set", f"{TAP}?if-chain={BEFORE}", "true"),
    (*REPLACE, TAP, "false"),
    ("set", "--replace-load", LOAD, SLOT, TITLE),
    ("set", f"{PATH}?replace_load={LOAD}", TITLE),
    ("set", f"{PATH}?replace-load={LOAD}", TITLE),
    ("set", "--if-chain", BEFORE, "--replace-load", LOAD.upper(), SLOT, TITLE),
    ("set", "--if-chain", BEFORE, "--if-plugin", LOAD, SLOT, TITLE),
    ("set", f"{PATH}?if_chain={BEFORE}&if_plugin={LOAD}", TITLE),
    (*REPLACE, SLOT, ""),
    (*REPLACE, "--replace-load", LOAD, SLOT, TITLE),
    (*REPLACE, f"{SLOT}?if_plugin={LOAD}", TITLE),
    (*REPLACE, f"{SLOT}?if_chain={BEFORE}", TITLE),
    (*REPLACE, f"{SLOT}/parameters/0/NormalizedValue", "0.5"),
    ("get", f"{PATH}?if_chain={BEFORE}"),
    ("get", "--plugin", "--chain", SLOT),
    ("set", "--if-chain", BEFORE, f"{PATH}?if_chain={BEFORE}", ""),
    ("set", "--if-chain", BEFORE, f"{PATH}?if_plugin={BEFORE}", ""),
    ("set", "--if-chain", BEFORE, f"{SLOT}/Power/value", TITLE),
    ("set", "--if-chain", BEFORE, SLOT.replace("/devices/0/", "/devices/1/"), TITLE),
    ("set", "--if-chain", BEFORE, SLOT.replace("/effects/0", "/preamps/0/effects/0"), TITLE),
    ("set", "--if-chain", BEFORE.upper(), SLOT, TITLE),
    ("set", f"{PATH}?if_chain", TITLE),
    ("set", f"{PATH}?IF_CHAIN={BEFORE}", TITLE),
    ("set", f"{PATH}?if_chains={BEFORE}", TITLE),
])
def test_invalid_chain_command_fails_before_connecting(client, monkeypatch, argv):
    monkeypatch.setattr(client, "Conn", lambda *_: pytest.fail("unexpected connection"))
    with pytest.raises(SystemExit) as exc:
        client.main(argv)
    assert exc.value.code == 2


def test_record_tap_synthetic_sparse_chain(client, monkeypatch, capsys):
    from test_plugin_chain_guard import ID, edit, fixture, slot

    state, _, _, _, _, daemon, peer = fixture()
    for i in (1, 3):
        assert edit(daemon, peer, state.get_value(ID), path=slot(i) + "/EffectName/value") is None
    assert dispatch(client, monkeypatch, daemon, "get", "--chain", SLOT) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["NativeRecordTapSupported"] is True
    assert result["RecordPreEffects"] is True
    loads = {str(i): state.get_value(slot(i) + "/PluginLoadId") for i in (1, 3)}
    for pre in (False, True):
        chain = result["NativeChainId"]
        sent = []
        assert dispatch(client, monkeypatch, daemon, "set", "--if-chain", chain, TAP,
                        json.dumps(pre), after_send=sent.append) == 0
        assert len(sent) == 3 and "NativeRecordTapSupported" in sent[0]
        assert sent[1] == f"set {TAP}?if_chain={chain}&func_id=1 {json.dumps(pre)}"
        result = json.loads(capsys.readouterr().out)
        assert result["NativeChainId"] == state.get_value(ID) != chain
        assert result["RecordPreEffects"] is state.get_value(TAP) is pre
        assert {k: result["slots"][k]["PluginLoadId"] for k in loads} == loads


def test_raw_tap_set_reports_daemon_refusal(client, monkeypatch, capsys):
    from test_plugin_chain_guard import fixture

    state, _, _, _, _, daemon, _ = fixture()
    assert dispatch(client, monkeypatch, daemon, "set", TAP, "0") == 1
    assert json.loads(capsys.readouterr().out)["error"] == "openapollo.invalid_plugin_value"
    assert state.get_value(TAP) is True


def tap_reply(command, *, capability=True, active=True, **view):
    response = tree_reply(command, maximum=1, **(dict(name=TITLE, load=LOAD) | view))
    root = response["data"]
    if capability is not None:
        root["properties"]["NativeRecordTapSupported"] = dict(type="bool", value=capability)
    root["properties"]["SampleRate"] = dict(value=48000)
    device = root["children"]["devices"]["children"]["0"]
    props = device["children"]["inputs"]["children"]["2"]["properties"]
    props.update(Active=dict(value=active), Stereo=dict(value=False))
    props["RecordPreEffects"]["type"] = "bool"
    return response


@pytest.mark.parametrize("view", [
    dict(capability=None), dict(capability=1), dict(capability=False), dict(active=False),
    dict(token=AFTER), dict(record_pre=False), dict(record_pre=1), dict(status="Loading"),
    dict(name="", load=""), dict(load=""),
])
def test_record_tap_preflight(client, capsys, view):
    srv = Server(lambda text: [tap_reply(parse_command(text), **view)])
    assert run(client, srv, "set", "--if-chain", BEFORE, TAP, "false") == 1
    assert len(srv.commands) == 1 and srv.commands[0].startswith("get /?")
    assert "inspection failed" in capsys.readouterr().err


@pytest.mark.parametrize("echo,after", [
    (0, {}), ("false", {}), (True, {}), (False, dict(token=BEFORE)),
    (False, dict(record_pre=True)), (False, dict(record_pre=0)), (False, dict(name="different")),
    (False, dict(instance=2)), (False, dict(load=NEW_LOAD)), (False, dict(capability=False)),
])
def test_record_tap_rejects_bad_confirmation(client, capsys, echo, after):
    def reply(text):
        command = parse_command(text)
        if command.verb == "set":
            return [dict(path=TAP, parameters=dict(func_id=1, if_chain=BEFORE), data=echo)]
        if command.raw_params["func_id"] == "2":
            return [tap_reply(command)]
        return [tap_reply(command, **(dict(token=AFTER, record_pre=False) | after))]

    srv = Server(reply)
    assert run(client, srv, "set", "--if-chain", BEFORE, TAP, "false") == 1
    assert len(srv.commands) == (3 if echo is False else 2)
    assert sum(cmd.startswith("set ") for cmd in srv.commands) == 1
    output = capsys.readouterr()
    assert not output.out and "outcome unknown" in output.err
