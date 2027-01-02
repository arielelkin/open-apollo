"""Guarded input insert edits over a scripted mixer connection."""

import json

import pytest

from protocol import parse_command
from test_oa_daemon_client import Server, client, run


SLOT = "/devices/0/inputs/2/effects/0"
PATH = SLOT + "/EffectName/value"
BEFORE = "a" * 32
AFTER = "b" * 32
LOAD = "c" * 32
TITLE = 'Stereo "Wide" \\ versión\n2'


def tree_reply(command, *, token=BEFORE, name="", load="", status="", supported=True,
               online=True, readonly=True, instance=None, maximum=4, record_pre=True):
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


@pytest.mark.parametrize("argv", [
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
