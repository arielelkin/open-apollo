"""Settings › PIPEWIRE: /openapollo/pipewire/* from a synthetic pw-dump
(tests/fixtures/pipewire_dump.json) and pw-metadata writes."""

import copy
import json
from pathlib import Path
from unittest.mock import Mock, patch

import metering
import pipewire_state as pw
from fake_hw_daemon import FixturePipeWire
from protocol import Command
from state_tree import StateTree
from ua_mixer_daemon import RUNTIME_PROPERTIES, MixerClient, MixerDaemon

DUMP = json.loads((Path(__file__).parent / "fixtures" /
                   "pipewire_dump.json").read_text())
# PipeWire 1.0.x can report removals around a one-shot dump. ID 101
# already belongs to the Apollo capture node in the snapshot.
REMOVALS = '[{"id":101,"info":null}]\n[{"id":31,"props":null}]\n[{"id":42}]\n'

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


def test_default_checks_both_loopback_widths_even_without_port_objects():
    objs, info, _ = desktop()
    s, _ = state(objs)
    assert s.poll(0)["DefaultSink"] == "apollo_monitor"
    objs.remove(next(o for o in objs if o.get("id") == 202))
    info[201]["state"] = "paused"
    for node, direction in ((121, "output"), (120, "input")):
        v = s.poll(0)
        assert v["DefaultSink"] == ""
        assert v["DefaultSource"] == "apollo_mic_1" and v["Quantum"] == 1024
        info[node]["n-" + direction + "-ports"] = 1
    info[121]["props"]["audio.position"] = "[ AUX0 AUX1 ]"
    assert s.poll(0)["DefaultSink"] == ""
    info[121]["props"]["audio.position"] = "[ AUX0 ]"
    info[120]["props"]["audio.channels"] = "2"
    assert s.poll(0)["DefaultSink"] == ""


def test_route_needs_independent_width_and_enough_pcm_channels():
    objs, info, _ = desktop()
    s, _ = state(objs)
    for obj, key in ((info[100], "n-input-ports"), (info[100]["props"], "audio.channels")):
        with patch.dict(obj, {key: 1}):
            assert s.poll(0)["DefaultSink"] == ""
    del info[120]["n-input-ports"], info[121]["n-output-ports"]
    with patch.dict(info[120]["props"], {"audio.position": "[ FL FR ]"}):
        assert s.poll(0)["DefaultSink"] == "apollo_monitor"
    objs.remove(next(o for o in objs if o.get("id") == 202))
    assert s.poll(0)["DefaultSink"] == ""


def test_unrelated_malformed_ports_leave_settings_and_routes_intact():
    objs, _, _ = desktop()
    s, _ = state(objs)
    expected = s.poll(0)
    for data in ([1], {"props": [1]}):
        objs.append({"type": "PipeWire:Interface:Port", "id": 500, "info": data})
        assert s.poll(0) == expected
        objs.pop()


def test_default_checks_distinct_matching_lanes_on_the_selected_pcm():
    objs, info, defaults = desktop()
    defaults[0]["value"] = {"name": "apollo_line_out_78"}
    info[120]["props"]["node.name"] = "apollo_line_out_78"
    for node in (120, 121):
        info[node]["props"]["node.description"] = "Apollo Line Out 7+8"
    info[120]["props"]["audio.position"] = ["FL", "FR"]
    info[121]["props"]["audio.position"] = "[ AUX8 AUX9 ]"
    info[100]["props"]["audio.position"] = "[ AUX0 AUX1 AUX8 AUX9 ]"
    for port, node, channel, direction in (
        (300, 121, "AUX8", "out"), (301, 121, "AUX9", "out"),
        (302, 100, "AUX8", "in"), (303, 100, "AUX9", "in"),
        (304, 100, "AUX8", "out"),
    ):
        info[port] = {"props": {"node.id": str(node), "audio.channel": channel,
                                "port.direction": direction}}
        objs.append({"type": "PipeWire:Interface:Port", "id": port, "info": info[port]})
    info[201].update({"output-port-id": 301, "input-port-id": 303})
    info[202].update({"output-port-id": 300, "input-port-id": 302})
    s, _ = state(objs)
    assert s.poll(0)["DefaultSink"] == "apollo_line_out_78"
    with patch.dict(info[301], {"props": [1]}):
        v = s.poll(0)
        assert v["DefaultSink"] == ""
        assert v["DefaultSource"] == "apollo_mic_1" and v["Quantum"] == 1024
    for obj, key, bad in (
        (info[201], "input-port-id", 302),
        (info[201], "output-port-id", 300),
        (info[201], "output-port-id", 999),
        (info[202], "input-port-id", 304),
        (info[303]["props"], "node.id", 140),
        (info[301]["props"], "node.id", 130),
        (info[121]["props"], "audio.position", "[ AUX8 AUX8 ]"),
        (info[121]["props"], "audio.position", "[ AUX0 AUX1 ]"),
        (info[100]["props"], "audio.position", "[ AUX0 AUX1 ]"),
    ):
        with patch.dict(obj, {key: bad}):
            assert s.poll(0)["DefaultSink"] == "", key
    with patch.dict(info[301]["props"], {"audio.channel": "AUX8"}), \
            patch.dict(info[303]["props"], {"audio.channel": "AUX8"}):
        assert s.poll(0)["DefaultSink"] == ""
    info[201]["input-port-id"], info[202]["input-port-id"] = 302, 303
    assert s.poll(0)["DefaultSink"] == ""


def test_paused_mono_source_can_share_a_capture_port_with_another_stream():
    objs, info, _ = desktop()
    info[110]["props"]["audio.position"] = "[ MONO ]"
    info[111]["props"]["audio.position"] = "[ AUX0 ]"
    for port, node, direction in ((400, 101, "output"), (401, 111, "input")):
        info[port] = {"direction": direction,
                      "props": {"node.id": node, "audio.channel": "AUX0"}}
        objs.append({"type": "PipeWire:Interface:Port", "id": port, "info": info[port]})
    info[200].update({"output-port-id": 400, "input-port-id": 401})
    objs.append({"type": "PipeWire:Interface:Node", "id": 150,
                 "info": {"props": {"media.class": "Stream/Input/Audio"}}})
    objs.append({"type": "PipeWire:Interface:Port", "id": 403,
                 "info": {"props": {"node.id": 150, "audio.channel": "AUX0"}}})
    objs.append({"type": "PipeWire:Interface:Link", "id": 402,
                 "info": {"output-node-id": 101, "input-node-id": 150,
                          "output-port-id": 400, "input-port-id": 403, "state": "paused"}})
    s, _ = state(objs)
    assert s.poll(0)["DefaultSource"] == "apollo_mic_1"
    info[400]["props"]["audio.channel"] = "AUX2"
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


def test_removal_notices_leave_the_pipewire_panel_intact():
    objs, _, _ = desktop()
    s, _ = state(objs, top=TOP)
    expected = s.poll(0)
    assert expected["DefaultSource"] == "apollo_mic_1"
    graph = json.dumps(objs)
    for dump in (REMOVALS + graph, graph + REMOVALS, REMOVALS + graph + REMOVALS):
        s.run = Mock(side_effect=[dump, TOP])
        assert s.poll(0) == expected


def test_meter_finds_the_capture_node_amid_removals():
    graph = json.dumps(DUMP).encode()
    with patch.object(metering.subprocess, "run") as run:
        run.return_value.returncode = 0
        for dump in (graph, REMOVALS.encode() + graph + REMOVALS.encode()):
            run.return_value.stdout = dump
            assert metering.find_pipewire_capture_node({}) == "alsa_input.pci-test.pro-input-0"


def test_undecodable_dump_removes_the_previous_default():
    s, _ = state(desktop()[0])
    assert s.poll(0)["DefaultSink"] == "apollo_monitor"
    s.run = Mock(side_effect=UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid"))
    assert not s.poll(0)["DefaultSink"]
    assert not s.available and s.env is None


def test_missing_malformed_or_ambiguous_snapshot_is_unavailable():
    graph = json.dumps(DUMP)
    s, _ = state()
    assert s.poll()["Available"]
    with patch.object(metering.subprocess, "run") as run:
        run.return_value.returncode = 0
        for dump in ("[]", REMOVALS, graph * 2, graph + "broken",
                     graph + '[{"id":true}]', graph + '[{"id":101,"info":{}}]'):
            s.run = Mock(return_value=dump)
            v = s.poll()
            assert not v["Available"] and s.env is None
            assert v["Owner"] == "pipewire (4242)" and v["Nodes"] == "[]"
            assert s.force("ForceQuantum", 256) is None
            s.run.assert_called_once_with(["pw-dump"], {})
            run.return_value.stdout = dump.encode()
            assert metering.find_pipewire_capture_node({}) is None
        run.return_value.stdout = graph.encode() + b"\xff"
        assert metering.find_pipewire_capture_node({}) is None


def test_meter_records_the_selected_card_when_another_apollo_is_first():
    objs, info, _ = desktop()
    target = {**info[101]["props"], "node.name": "second", "alsa.card": 2}
    objs.append({"type": "PipeWire:Interface:Node", "id": 102, "info": {"props": target}})
    with patch.object(metering, "read_record_channel_ids", return_value=[1]), \
            patch.object(metering.subprocess, "run") as run, \
            patch.object(metering.time, "sleep", side_effect=AssertionError), \
            patch.object(metering.subprocess, "Popen", side_effect=OSError) as record:
        run.return_value.returncode = 0
        run.return_value.stdout = json.dumps(objs).encode()
        meter = metering.PipeWireMeter(2, {})
        meter._running = True
        meter._capture_loop()
        assert record.call_args.args[0][:3] == ["pw-record", "--target", "second"]


def test_meter_uses_device_card_and_rejects_conflicting_pcm_properties():
    objs, info, _ = desktop()
    pcm = info[101]["props"]
    del pcm["alsa.card"]
    pcm["device.id"] = 90
    objs.append({"type": "PipeWire:Interface:Device", "id": 90,
                 "info": {"props": {"api.alsa.card": "2"}}})
    with patch.object(metering.subprocess, "run") as run:
        run.return_value.returncode = 0
        run.return_value.stdout = json.dumps(objs).encode()
        assert metering.find_pipewire_capture_node({}, 2) == pcm["node.name"]
        assert metering.find_pipewire_capture_node({}, 0) is None
        for key, value in (("api.alsa.pcm.card", 0), ("api.alsa.pcm.device", 1),
                           ("api.alsa.pcm.stream", "playback")):
            pcm[key] = value
            run.return_value.stdout = json.dumps(objs).encode()
            assert metering.find_pipewire_capture_node({}, 2) is None
            del pcm[key]


def test_meter_accepts_only_a_single_unidentified_source():
    source = next(o for o in DUMP if o["id"] == 101)
    with patch.object(metering.subprocess, "run") as run:
        run.return_value.returncode = 0
        run.return_value.stdout = json.dumps([source]).encode()
        assert metering.find_pipewire_capture_node({}, 2) == source["info"]["props"]["node.name"]
        run.return_value.stdout = json.dumps([source, dict(source, id=102)]).encode()
        assert metering.find_pipewire_capture_node({}, 2) is None


def test_bad_node_clears_previous_panel_and_meter():
    objs, _, _ = desktop()
    for bad in ({"id": 102, "info": [1]}, {"info": {}}, {"id": 102, "info": {"props": [1]}}):
        s, _ = state(objs)
        assert s.poll(0)["DefaultSource"]
        dump = json.dumps(objs + [dict(bad, type="PipeWire:Interface:Node")])
        with patch.object(metering.subprocess, "run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = dump.encode()
            assert metering.find_pipewire_capture_node({}, 0) is None
        s.run = Mock(return_value=dump)
        v = s.poll(0)
        assert not v["Available"] and s.env is None
        assert v["DefaultSource"] == "" and v["Nodes"] == "[]"


def test_meter_rejects_failed_dump_and_invalid_or_duplicate_target():
    objs, info, _ = desktop()
    with patch.object(metering.subprocess, "run") as run:
        run.return_value.stdout = json.dumps(objs).encode()
        run.return_value.returncode = 1
        assert metering.find_pipewire_capture_node({}, 0) is None
        run.return_value.returncode = 0
        for name in (info[140]["props"]["node.name"], 5, "  ", "bad\0name"):
            info[101]["props"]["node.name"] = name
            run.return_value.stdout = json.dumps(objs).encode()
            assert metering.find_pipewire_capture_node({}, 0) is None


def test_legacy_source_requires_consistent_card_and_device_evidence():
    source = copy.deepcopy(next(o for o in DUMP if o["id"] == 101))
    source["info"]["props"]["device.id"] = 90
    sink = {"type": "PipeWire:Interface:Node", "id": 100, "info": {"props": {
        "alsa.driver_name": "ua_apollo", "device.id": 90, "media.class": "Audio/Sink",
        "alsa.card": 0}}}
    device = {"type": "PipeWire:Interface:Device", "id": 91,
              "info": {"props": {"alsa.driver_name": "ua_apollo"}}}
    with patch.object(metering.subprocess, "run") as run:
        run.return_value.returncode = 0
        run.return_value.stdout = json.dumps([source, sink]).encode()
        assert metering.find_pipewire_capture_node({}, 0) == source["info"]["props"]["node.name"]
        assert metering.find_pipewire_capture_node({}, 2) is None
        run.return_value.stdout = json.dumps([source, device]).encode()
        assert metering.find_pipewire_capture_node({}, 0) is None
        source["info"]["props"]["alsa.card"] = 0
        run.return_value.stdout = json.dumps([source, device]).encode()
        assert metering.find_pipewire_capture_node({}, 0) == source["info"]["props"]["node.name"]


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


def test_discarded_poll_does_not_change_the_settings_backend():
    import asyncio

    d, _, _ = daemon()
    d.state.subscribe("c1", "/openapollo/pipewire/DefaultSink/value")
    d.pipewire.run = lambda cmd, env: None
    before = d.pipewire.env

    async def tick():
        d._poll_pipewire()
        d._set_hw_paused(True)
        await d._pw_task

    asyncio.run(tick())
    assert d.pipewire.available == d.state.get_value("/openapollo/pipewire/Available") is True
    assert d.pipewire.env == before


def test_daemon_drops_defaults_and_ignores_late_results_after_idle_pause_and_loss():
    import asyncio
    from types import SimpleNamespace

    d, client, _ = daemon()
    path = "/openapollo/pipewire/DefaultSink/value"
    d.pipewire.poll = Mock(return_value={"DefaultSink": "apollo_monitor"})

    def reset(boundary):
        if boundary == "idle":
            d._handle_unsubscribe(client, SimpleNamespace(path=path))
            d.state.subscribe(client.id, path)
        elif boundary == "pause":
            d._set_hw_paused(True)
            d._set_hw_paused(False)
        else:
            d._set_device_online(False)
            d._set_device_online(True)

    async def check():
        d.state.subscribe(client.id, path)
        for boundary in ("idle", "pause", "loss"):
            d._poll_pipewire()
            await d._pw_task
            assert d.state.get_value(path) == "apollo_monitor"
            reset(boundary)
            assert d.state.get_value(path) == ""
            previous = d._pw_task
            d._poll_pipewire()
            assert d._pw_task is not previous
            reset(boundary)
            await d._pw_task
            assert d.state.get_value(path) == ""
            assert path not in d.state._dirty

    asyncio.run(check())
