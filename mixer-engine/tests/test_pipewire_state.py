"""Settings › PIPEWIRE: /openapollo/pipewire/* from a synthetic pw-dump
(tests/fixtures/pipewire_dump.json) and pw-metadata writes."""

import copy
import json
from pathlib import Path
from unittest.mock import Mock

import pipewire_state as pw
from fake_hw_daemon import FixturePipeWire
from protocol import Command
from state_tree import StateTree
from ua_mixer_daemon import RUNTIME_PROPERTIES, MixerClient, MixerDaemon

DUMP = json.loads((Path(__file__).parent / "fixtures" /
                   "pipewire_dump.json").read_text())

TOP = """\
S   ID  QUANT   RATE    WAIT    BUSY   W/Q   B/Q  ERR FORMAT           NAME
C  101      0      0    ---     ---   ---   ---     0                  alsa_input.pci-test.pro-input-0
S   ID  QUANT   RATE    WAIT    BUSY   W/Q   B/Q  ERR FORMAT           NAME
R  101    512  48000  21.3us   9.6us  0.02  0.01    3   S32LE 22 48000 alsa_input.pci-test.pro-input-0
R  100      0      0   0.0us   0.0us  ???   ???     1   S32LE 24 48000  + alsa_output.pci-test.pro-output-0
R  140      0      0   0.0us   0.0us  ???   ???     7   S16LE 2 44100 alsa_output.pci-other.analog-stereo
"""


def state(objs=None, top=""):
    fake = FixturePipeWire(copy.deepcopy(DUMP) if objs is None else objs)
    calls = []
    fake.log = calls.append
    run = (lambda cmd, env: top if cmd[0] == "pw-top" else fake.run(cmd, env))
    s = pw.PipeWireState(run=run, locate=lambda card: ({}, "pipewire (4242)"))
    return s, calls


def test_fixture_lists_the_apollo_nodes_and_their_streams():
    s, _ = state()
    v = s.poll()
    nodes = json.loads(v["Nodes"])
    # the ALSA nodes first; the other card is not the Apollo's
    assert [n["name"] for n in nodes] == [
        "alsa_output.pci-test.pro-output-0", "alsa_input.pci-test.pro-input-0",
        "apollo_mic_1", "apollo_monitor"]
    assert nodes[0] == {"id": 100, "name": "alsa_output.pci-test.pro-output-0",
                        "description": "Apollo Test Pro", "class": "Audio/Sink",
                        "state": "running", "channels": 24, "rate": 0,
                        "quantum": 0}
    assert (nodes[2]["channels"], nodes[3]["quantum"]) == (1, 256)
    streams = json.loads(v["Streams"])
    # two links of one loopback make one row; the other app is left out
    assert [(x["app"], x["direction"], x["target"], x["pid"]) for x in streams] == [
        ("Test Mic 1", "capture", "Apollo Test Pro", 0),
        ("Test Monitor L/R", "playback", "Apollo Test Pro", 0),
        ("Test Player", "playback", "Test Monitor L/R", 4242)]
    assert (v["Available"], v["Rate"], v["Quantum"], v["MinQuantum"],
            v["MaxQuantum"], v["ForceQuantum"], v["Xruns"], v["Owner"]) == (
        True, 48000, 1024, 32, 2048, 0, 0, "pipewire (4242)")
    assert json.loads(v["AllowedRates"]) == [44100, 48000, 96000]


def desktop():
    objs = copy.deepcopy(DUMP)
    by_id = {o["id"]: o["info"] for o in objs if "info" in o}
    by_id[100]["props"]["api.alsa.pcm.card"] = "0"
    by_id[101]["props"]["alsa.card"] = 0
    defaults = [
        {"subject": 0, "key": "default.audio.sink", "value": {"name": "apollo_monitor"}},
        {"subject": 0, "key": "default.audio.source",
         "value": json.dumps({"name": "apollo_mic_1"})},
    ]
    objs.append({"type": "PipeWire:Interface:Metadata",
                 "props": {"metadata.name": "default"}, "metadata": defaults})
    return objs, by_id, defaults


def test_defaults_require_current_unambiguous_metadata():
    objs, info, defaults = desktop()
    s, calls = state(objs)
    assert s.poll()["DefaultSink"] == ""
    assert s.poll(1)["DefaultSource"] == ""
    defaults.extend([dict(defaults[0], subject=1),
                     dict(defaults[0], key="default.configured.audio.sink")])
    v = s.poll(0)
    assert (v["DefaultSink"], v["DefaultSource"]) == ("apollo_monitor", "apollo_mic_1")
    assert v["Quantum"] == 1024
    defaults.append(defaults[0])
    assert s.poll(0)["DefaultSink"] == ""
    defaults.pop()
    for value in (None, "{", "[]", {"name": 2}, {"name": "apollo_mic_1"},
                  {"name": info[140]["props"]["node.name"]}):
        defaults[0]["value"] = value
        assert s.poll(0)["DefaultSink"] == ""
    defaults.pop(0)
    assert s.poll(0)["DefaultSink"] == ""
    assert not calls


def test_defaults_require_exclusive_loopback_links_to_the_selected_card():
    objs, info, _ = desktop()
    s, _ = state(objs)
    for props, key, bad in (
        (info[140]["props"], "node.name", "apollo_monitor"),
        (info[120]["props"], "media.class", "Audio/Source"),
        (info[121]["props"], "node.group", ""),
        (info[130]["props"], "node.group", info[120]["props"]["node.group"]),
        (info[121]["props"], "media.class", "Stream/Input/Audio"),
        (info[201], "input-node-id", 140),
        (info[202], "state", "error"),
        (info[100]["props"], "alsa.driver_name", "snd_usb_audio"),
        (info[100]["props"], "alsa.card", 2),
    ):
        before = props.copy()
        props[key] = bad
        assert s.poll(0)["DefaultSink"] == "", key
        props.clear()
        props.update(before)
    del info[100]["props"]["api.alsa.pcm.card"]
    assert s.poll(0)["DefaultSink"] == ""
    info[100]["props"]["device.id"] = 90
    objs.append({"type": "PipeWire:Interface:Device", "id": 90,
                 "info": {"props": {"alsa.driver_name": "ua_apollo", "api.alsa.card": 0}}})
    assert s.poll(0)["DefaultSink"] == "apollo_monitor"
    info[100]["props"]["alsa.card"] = 2
    assert s.poll(0)["DefaultSink"] == ""
    info[200].update({"output-node-id": 111, "input-node-id": 101})
    assert s.poll(0)["DefaultSource"] == ""


def test_default_direction_and_pcm_must_match_the_endpoint():
    for kind, card, direction in (("DefaultSink", 100, "playback"), ("DefaultSource", 101, "capture")):
        objs, info, _ = desktop()
        s, _ = state(objs)
        pcm = info[card]["props"]
        pcm.update({"api.alsa.pcm.device": "0", "api.alsa.pcm.stream": direction})
        assert s.poll(0)[kind]
        pcm["api.alsa.pcm.device"] = 1
        assert not s.poll(0)[kind]
        pcm["api.alsa.pcm.device"] = 0
        pcm["api.alsa.pcm.stream"] = "capture" if direction == "playback" else "playback"
        assert not s.poll(0)[kind]


def test_pw_top_gives_the_running_quantum_and_xruns():
    rows = pw.parse_top(TOP)
    assert rows[101] == {"quantum": 512, "rate": 48000, "err": 3}
    assert rows[100]["rate"] == 48000       # from FORMAT while RATE is 0
    s, _ = state(top=TOP)
    v = s.poll()
    # the output node follows its driver (the input); the other card's
    # xruns are not counted
    assert (v["Quantum"], v["Xruns"]) == (512, 4)
    assert json.loads(v["Nodes"])[1]["quantum"] == 512


def test_without_pipewire_nothing_is_available():
    s = pw.PipeWireState(run=lambda cmd, env: None,
                         locate=lambda card: ({}, ""))
    v = s.poll()
    assert (v["Available"], v["Nodes"], v["Streams"], v["Quantum"]) == (
        False, "[]", "[]", 0)
    assert s.force("ForceQuantum", 256) is None
    # no socket, no owner: not even pw-dump runs
    s = pw.PipeWireState(run=Mock(), locate=lambda card: (None, ""))
    assert not s.poll()["Available"] and not s.run.called


def test_force_quantum_and_rate_go_through_pw_metadata():
    s, calls = state()
    s.poll()
    assert s.force("ForceQuantum", 256) == {"ForceQuantum": 256, "Quantum": 256}
    assert calls == [{"hw": "pw-metadata", "args": ["clock.force-quantum", "256"]}]
    assert s.poll()["ForceQuantum"] == 256      # the fixture took it
    for bad in (300, 16, 4096, True, "x", 256.5):
        assert s.force("ForceQuantum", bad) is None, bad
    assert s.force("ForceQuantum", "0") == {"ForceQuantum": 0}
    assert s.force("ForceRate", 96000.0) == {"ForceRate": 96000, "Rate": 96000}
    assert s.force("ForceRate", 32000) is None
    assert s.force("Rate", 48000) is None       # read-only
    assert len(calls) == 3


def test_get_setting_parses_pw_metadata():
    out = ("Found \"settings\" metadata 44\n"
           "update: id:0 key:'clock.rate' value:'48000' type:''\n")
    assert pw.get_setting("clock.rate", {}, lambda cmd, env: out) == "48000"
    assert pw.get_setting("clock.rate", {}, lambda cmd, env: None) is None


class Writer:
    def __init__(self):
        self.frames = []

    def get_extra_info(self, name):
        return ("127.0.0.1", 4710)

    def write(self, data):
        self.frames.append(data)


def daemon(available=True, objs=None, card=None):
    tree = StateTree()
    for path in [*pw.PROPERTIES, "/BufferSize"]:
        tree.add_runtime_property(path, copy.deepcopy(RUNTIME_PROPERTIES[path]))
    tree._schedule_save = Mock()
    d = MixerDaemon(tree, None)
    s, calls = state(objs) if available else (
        pw.PipeWireState(run=lambda c, e: None, locate=lambda c: ({}, "")), [])
    d.pipewire = s
    d._publish_pipewire(s.poll(card))
    client = MixerClient(None, Writer())
    return d, client, calls


def test_daemon_publishes_the_poll_and_buffer_size():
    d, _, _ = daemon()
    v = d.state.get_value
    assert v("/openapollo/pipewire/Available/value") is True
    assert v("/BufferSize/value") == 1024
    assert "/openapollo/pipewire/Nodes/value" not in d.state._dirty
    assert d.state.is_readonly("/openapollo/pipewire/Nodes/value")


def test_daemon_updates_and_clears_readonly_defaults_without_writes():
    objs, info, defaults = desktop()
    d, client, calls = daemon(objs=objs, card=0)
    sink = "/openapollo/pipewire/DefaultSink/value"
    source = "/openapollo/pipewire/DefaultSource/value"
    d.state._schedule_save.reset_mock()
    for path, name in ((sink, "apollo_monitor"), (source, "apollo_mic_1")):
        assert d.state.is_readonly(path)
        d._handle_set(client, Command("set", path, "other"))
        assert d.state.get_value(path) == name
    d.state._schedule_save.assert_not_called()
    info[120]["props"]["node.name"] = "apollo_other"
    defaults[0]["value"] = {"name": "apollo_other"}
    defaults.pop()
    d._publish_pipewire(d.pipewire.poll(0))
    assert d.state.get_value(sink) == "apollo_other"
    assert d.state.get_value(source) == ""
    d.pipewire.run = Mock(return_value=None)
    d._publish_pipewire(d.pipewire.poll(0))
    assert d.state.get_value(sink) == ""
    assert not calls and not d.state._dirty


def test_daemon_set_force_quantum_and_buffer_size():
    d, client, calls = daemon()
    d._handle_set(client, Command("set", "/openapollo/pipewire/ForceQuantum/value", 256,
                                  raw_params={"func_id": "3"}))
    assert d.state.get_value("/openapollo/pipewire/ForceQuantum/value") == 256
    assert d.state.get_value("/BufferSize/value") == 256
    # Settings › HARDWARE › BUFFER SIZE forces the quantum
    d._handle_set(client, Command("set", "/BufferSize/value", 512))
    assert calls[-1]["args"] == ["clock.force-quantum", "512"]
    assert d.state.get_value("/openapollo/pipewire/ForceQuantum/value") == 512
    # refused: the value stays, the client gets the engine's error
    d._handle_set(client, Command("set", "/openapollo/pipewire/ForceQuantum/value", 300,
                                  raw_params={"func_id": "4"}))
    assert d.state.get_value("/openapollo/pipewire/ForceQuantum/value") == 512
    assert b"Unable to set value." in client.writer.frames[-1]
    assert len(calls) == 2


def test_daemon_buffer_size_without_pipewire_is_only_stored():
    d, client, _ = daemon(available=False)
    assert d.state.get_value("/openapollo/pipewire/Available/value") is False
    d._handle_set(client, Command("set", "/BufferSize/value", 512))
    assert d.state.get_value("/BufferSize/value") == 512
    d._handle_set(client, Command("set", "/openapollo/pipewire/ForceQuantum/value", 256,
                                  raw_params={"func_id": "5"}))
    assert d.state.get_value("/openapollo/pipewire/ForceQuantum/value") == 0


def test_daemon_polls_only_while_subscribed():
    import asyncio
    d, _, _ = daemon()
    d.pipewire.poll = Mock(return_value={"Xruns": 9})

    async def tick():
        d._poll_pipewire()
        if d._pw_task:
            await d._pw_task
    asyncio.run(tick())
    assert not d.pipewire.poll.called
    d.state.subscribe("c1", "/openapollo/pipewire/Xruns/value")
    asyncio.run(tick())
    assert d.state.get_value("/openapollo/pipewire/Xruns/value") == 9
    asyncio.run(tick())                 # not again within 2 s
    assert d.pipewire.poll.call_count == 1
