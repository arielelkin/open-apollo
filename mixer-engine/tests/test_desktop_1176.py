# SPDX-License-Identifier: GPL-2.0-only
"""Lease transitions using synthetic data, with no actual device or vendor files."""
import hashlib
import json
import os
from pathlib import Path
import socket
import struct
from unittest.mock import Mock

import pytest

import desktop_1176 as d
import desktop_classics as profiles
from plugin_driver import NativeInstance


@pytest.fixture
def rig(tmp_path, monkeypatch):
    recipe = {"resources": ["ab" * 32]}
    calls = [["create", recipe], ["read", 0, 7, [1]], ["start"], ["write", [2]]]
    calls += [["read", 6, i, [1]] for i in range(13)]
    data = {"startup.json": json.dumps(calls).encode(), "legacy1176.bin": b"T", d.SPEC: b"{}"}
    data.update({pin + ".bill": b"M" for pin in d.MODULES})
    for name, value in data.items():
        (tmp_path / name).write_bytes(value)
    monkeypatch.setattr(d, "FILES", {k: hashlib.sha256(v).hexdigest() for k, v in data.items()})
    board = Mock()
    board.words = [0] * 768
    board.words[6] = 0x81000000
    board.ops = 3
    board.instances = 0

    def ioctl(fd, request, buf):
        assert request == d.hardware.UA_IOCTL_GET_PLUGIN_CAPS
        return d.hardware._PLUGIN_CAPS.pack(len(buf), 0x3A, board.ops, 2, 3, 0, 3, 0, board.instances)

    def change(n, ops):
        board.instances, board.ops = n, ops
        return NativeInstance(1, 1, 2)

    board.driver.create.side_effect = lambda **kwargs: change(1, 268)
    board.driver.start.side_effect = lambda instance: change(1, 12)
    board.driver.destroy.side_effect = lambda instance: change(0, 0 if board.ops == 4 else 3)
    board.driver.service.return_value = (1,)
    monkeypatch.setattr(d.fcntl, "ioctl", ioctl)
    monkeypatch.setattr(d.hardware.HardwareBackend, "get_version", lambda self: {"features2": d._FEATURES})
    monkeypatch.setattr(d.hardware, "board_query", lambda fd: (0, 2, board.words))
    monkeypatch.setattr(d, "PluginDriver", lambda fd: board.driver)
    monkeypatch.setattr(d, "load_table", Mock())
    monkeypatch.setattr(d, "Virtual1176", Mock(return_value=board.controls))
    monkeypatch.setattr(d, "ControlPort", Mock(return_value=board.port))
    board.host = d.Host(42, d.load_bundle(tmp_path))
    return board


@pytest.mark.parametrize("word", [0, 1, 0x80000000, 0x83000000])
def test_unlicensed_session_is_consumed(rig, word):
    rig.words[6] = word
    assert rig.host.start() is False
    assert (rig.host.queries, rig.host.inserts) == (1, 0)
    rig.driver.create.assert_not_called()
    with pytest.raises(RuntimeError):
        rig.host.start()


@pytest.mark.parametrize("running", [True, False])
def test_streaming_legacy_release_or_final_close(rig, tmp_path, running):
    def create(**kwargs):
        rig.ops, rig.instances = 12, 1
        return NativeInstance(7, 1, 2)

    def read(*args, **kwargs):
        if not rig.driver.start.called:
            rig.ops = 268
        return (1,)

    rig.driver.create.side_effect = create
    rig.driver.service.side_effect = read
    host = d.Host(42, d.load_bundle(tmp_path), streaming=True)
    assert host.start()
    host.live(object())
    assert host.handle == 7
    if not running:
        rig.ops = 4
    host.destroy(running=running)
    assert rig.ops == (3 if running else 0)
    with pytest.raises(RuntimeError):
        host.start()


def test_single_live_binding(rig):
    host = rig.host
    assert host.authorize() and host.queries == 1
    assert host.start() and host.queries == 2
    rig.ops = 8
    host.live(object())
    rig.controls.verify.assert_called_once()
    rig.port.service.return_value = ((1, 1, 1), 0, False, (0.0, 0.0))
    assert host.service() == rig.port.service.return_value
    assert (host.bound, host.edits, host.polls) == (True, 1, 1)
    rig.ops = 4
    host.destroy()
    assert host.inserts == 1
    host.invalidate()
    for operation in (host.service, host.start, host.destroy):
        with pytest.raises(RuntimeError):
            operation()


def _named_lease(rig, monkeypatch, key, bundle, *, streaming=False, pair=None):
    """Run the actual owner and its sequenced socket against the offline mapper."""
    from tools.build_1176 import Transcript
    from vst3_1176 import ControlPort
    memory = Transcript()
    options = dict(streaming=streaming)
    if pair is not None:
        options.update(capacity=4, lane=2 * pair, peers=lambda: (0, 0))
        profile = d.paired_profile(key).PROFILES[pair]
    else:
        profile = profiles.PROFILES[key]
        if key in profiles.LIVE_ONLY:
            options.update(capacity=4, peers=lambda: (0, 0))
    live_ops = 15 if pair is not None or key in profiles.LIVE_ONLY else 12
    monkeypatch.setattr(d, "ControlPort", ControlPort)
    rig.driver.service.side_effect = memory.service

    def operation(op, next_ops):
        def run(*args, **kwargs):
            result = op(*args, **kwargs)
            rig.ops = next_ops
            rig.instances = int(memory.instance is not None)
            return result
        return run

    rig.driver.create.side_effect = operation(memory.create, 12 if streaming else 268)
    rig.driver.start.side_effect = operation(memory.start, live_ops)
    rig.driver.destroy.side_effect = operation(memory.destroy, 3 if streaming else 0)
    if streaming:
        def staged_service(instance, **kwargs):
            result = memory.service(instance, **kwargs)
            if not memory.live and "read" in kwargs:
                rig.ops = 268
            return result
        rig.driver.service.side_effect = staged_service
    # A mono Legacy grant must not satisfy another title. For the paired
    # Legacy itself, start with that same board entitlement absent.
    if profile.board_id != profile.render_id:
        # A Precision directory bit alone is not the Mix Rack license.
        rig.words[profile.render_id - d.plugin_license.BOARD_BASE] = 0x81000000
    rig.words[profile.board_id - d.plugin_license.BOARD_BASE] = 0
    assert not d.Host(42, bundle, **options).start()
    rig.driver.create.assert_not_called()
    rig.words[profile.board_id - d.plugin_license.BOARD_BASE] = 0x81000000
    host = d.Host(42, bundle, **options)
    assert host.start()
    if key == "ampeg" and len(host._calls[0][1]["commands"]) == 994:
        assert (host.uploads, host.fills, host.tx, host.writes) == (1, 16, 181, 80)
    if key == "ampegst" and len(host._calls[0][1]["commands"]) == 994:
        assert (host.uploads, host.fills, host.tx, host.writes) == (1, 16, 183, 81)
    assert rig.driver.create.call_args.kwargs["render_id"] == profile.render_id
    assert host.uploads == len(bundle.modules)
    if pair is not None:
        modules, rows, scratch = host.pool_request(bundle.modules)
        counts = {"eqpst": 7, "la2ast": 3, "1176sest": 7, "revast": 11, "aest": 11,
                  "lnst": 3, "inflatorst": 1, "envolutionst": 1, "neve88legst": 8,
                  "neve88st": 14, "maagst": 1, "pultecprost": 7, "heliosst": 7,
                  "realverbst": 10, "cs1st": 15,
                  "rawst": 2, "subsynthst": 1, "ua610bst": 10,
                  "moogst": 11, "moogsest": 7, "moogxlst": 10,
                  "ampegst": 1, "pchannelst": 10, "pdelayst": 7, "pdelaylst": 7, "preflectst": 7}
        assert len(modules) == counts.get(key, 10)
        assert len(rows) == host.fills and len(scratch) == 3
        assert rig.driver.create.call_args.kwargs["input_pair"] == [24 + 2 * pair, 25 + 2 * pair]
    rig.ops = live_ops if streaming else 8
    owner, client = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with owner, client:
        host.live(owner)
        values = list(host._controls.values)
        spec = json.loads((Path(__file__).parents[2] / "vst3/classics.json").read_bytes())[key]
        # Drive the entire new grid from a single automation request, including
        # controls on later editor pages. One setter is confirmed per turn.
        indices = (0,)
        if key in profiles.GRID or pair is not None or key == "reve":
            indices = range(len(spec["ordinals"]))
        elif key in profiles.NEVE88:
            indices = (0, 4)
        elif key == "eqp":
            indices = (0, 1, 2)
        for i in indices:
            values[i] = 0 if values[i] else spec["maxima"][i]
        edits = len(indices)
        for ordinal, changed in enumerate(indices):
            reached = ordinal == edits - 1
            client.send(struct.pack(f"={4 + len(values)}I", profile.code, 1, 1, 2, *values))
            assert host.service() == ((1, 1, 2), changed, reached, None)
            assert struct.unpack("=5I", client.recv(21))[:4] == (1, 1, 2, reached)
        assert host._controls.values == tuple(values)
        assert host.tx == rig.driver.service.call_count + 4 + host.uploads
        assert host.writes > profiles.write_count(memory.calls[0][1]["commands"])
    rig.ops = live_ops if streaming else 4
    host.destroy(running=streaming)
    assert (host.bound, host.queries, host.inserts, host.edits) == (True, 2, 1, edits)
    assert memory.instance is None


def test_pool_request_uses_final_create_and_only_extra_modules(rig):
    def module(kind, words):
        payload = bytes(32 + 4 * words)
        return struct.pack("<5I", 0x6c6c6942, 7, kind, len(payload), words) + payload

    host = rig.host
    recipe = host._calls[0][1]
    recipe.update(resources=list("abcde") + ["code", "data"], scratch=[20, 30, 40],
                  private_rows=[[3, 7, 0, 0]])
    modules = {"code": module(0, 9), "data": module(4, 5)}
    assert host.pool_request(modules) == ({"code": (0, 6), "data": (1, 5)},
                                          recipe["private_rows"], recipe["scratch"])
    for bad in ({}, dict(modules, data=b""), dict(modules, data=module(5, 1)),
                dict(modules, code=module(0, 5))):
        with pytest.raises(ValueError):
            host.pool_request(bad)
    rig.driver.create.assert_not_called()


def test_collection_family_does_not_select_an_arbitrary_member(rig, monkeypatch):
    from classic_table import _encode, _startup_hash
    from test_classic_table import fixture
    key = "gray"
    bank, calls = fixture(key)
    original = _startup_hash(calls)
    commands = [w for op, *row in calls if op == "read" for w in _encode(*row)]
    calls[0][1].update(commands=commands, resources=["ab"*32]*5 + ["cd"*32], private_rows=[])
    startup = json.dumps(calls).encode()
    bank = bank.replace(original, _startup_hash(calls))
    data = profiles.Profile(2, 2130, hashlib.sha256(startup).hexdigest(), hashlib.sha256(bank).hexdigest())
    monkeypatch.setitem(profiles.PROFILES, key, data)
    with pytest.raises(ValueError):
        d.Host(42, d.Bundle(startup, bank, b"", {}, "silver"))
    with pytest.raises(ValueError):
        d.Host(42, d.Bundle(startup, bank[:-1], b"", {}, key))
    _named_lease(rig, monkeypatch, key, d.Bundle(startup, bank, b"", {"cd"*32: b"x"}, key))


@pytest.mark.skipif("OA_TEST_CLASSICS" not in os.environ, reason="optional local mapper data")
@pytest.mark.parametrize("key", sorted(profiles.PROFILES.keys() - profiles.LIVE_ONLY))
@pytest.mark.parametrize("streaming", [False, True])
def test_generated_named_lease(key, rig, monkeypatch, tmp_path, streaming):
    origin = Path(os.environ["OA_TEST_CLASSICS"]) / key
    stage = tmp_path / key
    stage.mkdir()
    for name in profiles.files(key, (origin / "startup.json").read_bytes()):
        (stage / name).write_bytes((origin / name).read_bytes())
    _named_lease(rig, monkeypatch, key, d.load_bundle(stage, key=key), streaming=streaming)


@pytest.mark.parametrize("key", sorted(profiles.LIVE_ONLY))
def test_requires_live_four_lane_owner(key, rig):
    for streaming, capacity in ((False, 1), (True, 1), (True, 2)):
        with pytest.raises(ValueError, match="live four-lane"):
            d.Host(42, d.Bundle(b"", b"", b"", {}, key), streaming=streaming,
                   peers=(lambda: (0, 0)) if capacity > 1 else None, capacity=capacity)
    rig.driver.create.assert_not_called()


@pytest.mark.parametrize("key", sorted(profiles.LIVE_ONLY))
def test_four_lane_lease(key, rig, monkeypatch, tmp_path):
    variable = "OA_TEST_GRID" if key in profiles.GRID else "OA_TEST_NEVE"
    if key == "reve":
        variable = "OA_TEST_REVE"
    if variable not in os.environ:
        pytest.skip(f"optional local {variable} profiles")
    folder = Path(os.environ[variable]) / key
    stage = tmp_path / key
    stage.mkdir()
    for name in profiles.files(key, (folder / "startup.json").read_bytes()):
        (stage / name).write_bytes((folder / name).read_bytes())
    _named_lease(rig, monkeypatch, key, d.load_bundle(stage, key=key), streaming=True)


@pytest.mark.parametrize("lane, capacity", [(0, 1), (0, 2), (1, 4), (3, 4)])
@pytest.mark.parametrize("key", sorted(d.PAIRED_MODULES.keys() - {"bx20st"}))
def test_pair_requires_aligned_four_lane_owner(rig, lane, capacity, key):
    bundle = d.Bundle(b"", b"", b"", {}, key)
    with pytest.raises(ValueError, match="aligned four-lane"):
        d.Host(42, bundle, streaming=True, lane=lane, capacity=capacity,
               peers=(lambda: (0, 0)) if capacity > 1 else None)
    rig.driver.create.assert_not_called()


@pytest.mark.parametrize("key", sorted(d.PAIRED_MODULES.keys() - {"bx20st"}))
@pytest.mark.parametrize("pair", (0, 1))
def test_pair_lease(key, pair, rig, monkeypatch):
    variable = "OA_TEST_" + key.upper()
    if variable not in os.environ:
        pytest.skip(f"optional local {variable} profiles")
    folder = Path(os.environ[variable]) / ("12", "34")[pair]
    bundle = d.load_bundle(folder, key=key, pair=pair)
    with pytest.raises(ValueError, match="digest mismatch"):
        d.Host(42, bundle, streaming=True, lane=2 * (1 - pair), capacity=4, peers=lambda: (0, 0))
    _named_lease(rig, monkeypatch, key, bundle, streaming=True, pair=pair)


def test_admitted_family_codes_match_the_published_processor():
    specs = json.loads((Path(__file__).parents[2] / "vst3/classics.json").read_bytes())
    assert "reve" in profiles.LIVE_ONLY
    for name, profile in profiles.PROFILES.items():
        assert (profile.code, profile.render_id) == (specs[name]["code"], specs[name]["id"])


@pytest.mark.parametrize("transported", [True, False])
def test_destroy_after_early_exit(rig, transported):
    assert rig.host.start()
    if transported:
        rig.ops = 4
    rig.host.destroy(transported=transported)
    assert rig.host.inserts == 1
    assert not rig.host.bound and rig.ops == (0 if transported else 3)


def test_lost_transport_during_first_read_never_admits_controls(rig):
    assert rig.host.start()
    rig.ops = 8
    rig.controls.verify.side_effect = lambda **kw: setattr(rig, "ops", 0)
    with pytest.raises(RuntimeError):
        rig.host.live(object())
    with pytest.raises(RuntimeError):
        rig.host.service()
    rig.port.service.assert_not_called()


def test_readback_failure_consumes_start(rig):
    rig.driver.service.return_value = (2,)
    with pytest.raises(RuntimeError, match="^Virtual 1 startup readback differs before START at row 0 offset 7$"):
        rig.host.start()
    with pytest.raises(RuntimeError):
        rig.host.start()
    rig.driver.start.assert_not_called()


@pytest.mark.parametrize("reply", [(1, 1, 42, 43), (1, 1)])
def test_post_start_failure_reports_first_differing_word(rig, reply):
    rig.host._calls[4] = ["read", 6, 153, [1, 1, 1, 1]]
    rig.driver.service.side_effect = [(1,), (), reply]
    with pytest.raises(RuntimeError, match="^Virtual 1 startup readback differs after START at row 6 offset 155$"):
        rig.host.start()
    rig.driver.start.assert_called_once()
    assert rig.driver.service.call_count == 3
    with pytest.raises(RuntimeError):
        rig.host.live(object())
    rig.controls.verify.assert_not_called()


@pytest.mark.parametrize("reply", [(12, 13, 99, 98), (12, 13)])
def test_live_preset_mismatch_names_pair_and_first_offset_without_values(rig, monkeypatch, reply):
    profile = Mock(PROFILES=d.paired_profile("moogxlst").PROFILES)
    recipe = dict(resources=["00"*32]*5, input_pair=[26, 27], commands=[], private_rows=[])
    profile.startup.return_value = [["create", recipe], ["read", 0, 7, [1]], ["start"]]
    profile.load_table.return_value.observations = (
        (6, 33, (11,)), (6, 341, (12, 13, 14, 15)), (7, 7, (16, 17)))
    monkeypatch.setattr(d, "paired_profile", lambda key: profile)
    host = d.Host(42, d.Bundle(b"", b"", b"", {}, "moogxlst"), streaming=True,
                  capacity=4, lane=2, peers=lambda: (0, 0))
    rig.words[host.render_id - d.plugin_license.BOARD_BASE] = 0x81000000

    def create(**kwargs):
        rig.instances, rig.ops = 1, 12
        return NativeInstance(7, 1, 2)

    def staged_read(instance, *, read):
        rig.ops = 268
        return (1,)

    rig.driver.create.side_effect = create
    rig.driver.service.side_effect = staged_read
    rig.driver.start.side_effect = lambda instance: setattr(rig, "ops", 15)
    assert host.start()
    rig.driver.service.side_effect = [(11,), reply, (99, 98)]
    with pytest.raises(RuntimeError, match="^Virtual 3 moogxlst live preset differs at row 6 offset 343$"):
        host.live(object())
    with pytest.raises(RuntimeError):
        host.live(object())
    assert not host.bound and not host.edits
    assert rig.driver.service.call_count == 4  # One staged read and all three live spans, once.
    rig.port.service.assert_not_called()


def test_large_startup_is_scoped_to_the_pinned_stereo_spring(tmp_path):
    path = tmp_path / "startup.json"
    with path.open("wb") as fd:
        fd.truncate(6_518_081)
    for key in ("1176", "ampegst"):
        with pytest.raises(ValueError, match="regular insert file"):
            d.load_bundle(tmp_path, key=key)
    # Large enough to enter the BX validator, but not a trusted transcript.
    with pytest.raises(ValueError, match="BX 20 stereo startup digest mismatch"):
        d.load_bundle(tmp_path, key="bx20st", pair=0)
    with path.open("ab") as fd:
        fd.write(b"0")
    with pytest.raises(ValueError, match="regular insert file"):
        d.load_bundle(tmp_path, key="bx20st", pair=0)


def test_lost_cold_page_stops_without_start_or_retry(rig, monkeypatch):
    profile = Mock(PROFILES=d.paired_profile("bx20st").PROFILES)
    recipe = dict(resources=["00"*32]*5, input_pair=[24, 25], commands=[], private_rows=[])
    profile.startup.return_value = [["create", recipe], ["write", [1]], ["write", [2]], ["start"]]
    monkeypatch.setattr(d, "paired_profile", lambda key: profile)
    host = d.Host(42, d.Bundle(b"", b"", b"", {}, "bx20st"), streaming=True,
                  capacity=4, lane=0, peers=lambda: (0, 0))
    rig.words[host.render_id - d.plugin_license.BOARD_BASE] = 0x81000000

    def create(**kwargs):
        rig.instances, rig.ops = 1, 12
        return NativeInstance(7, 1, 2)

    rig.driver.create.side_effect = create
    rig.driver.service.side_effect = TimeoutError("staged page")
    with pytest.raises(TimeoutError, match="staged page"):
        host.start()
    with pytest.raises(RuntimeError):
        host.start()
    rig.driver.service.assert_called_once()
    rig.driver.start.assert_not_called()
    assert not host.inserts and not host.bound


def test_refuse_changed_data(rig, tmp_path):
    (tmp_path / "legacy1176.bin").write_bytes(b"X")
    with pytest.raises(ValueError):
        d.load_bundle(tmp_path)


def test_json_preset_to_live_edit(monkeypatch):
    """Exercise JSON lists through the actual driver, table and control port."""
    import ctypes
    import socket
    import struct

    import legacy_1176_table as t
    from legacy_1176 import EFFECT
    from plugin_driver import INSTANCE, PLUGIN_INSTANCE
    from test_legacy_1176_table import ActiveLease, records

    blob = t._compile(records())
    table = t.load_table(blob, hashlib.sha256(blob).hexdigest())
    recipe = dict(render_id=2054, resources=["ab" * 32], private_rows=[[1, 16, 0, 0]],
                  dsp=1, input_pair=[2, 32], commands=[0x140004, 0, 0, 42], stage=True)
    calls = [["create", recipe], ["start"], ["write", table.words]]
    calls.extend(["read", *span] for span in table.observations)
    spec = {"effectName": EFFECT, "meterSources": {"meter0": {
        "vendorSpecificFloat": 45, "calibration": [[0, 0], [1, 1]]}}}
    bundle = d.Bundle(json.dumps(calls).encode(), blob, json.dumps(spec).encode(), {})
    monkeypatch.setattr(d, "FILES", {k: hashlib.sha256(v).hexdigest() for k, v in (
        ("startup.json", bundle.startup), ("legacy1176.bin", blob), (d.SPEC, bundle.spec))})

    memory = ActiveLease([])
    ops = 3
    h = d.hardware

    def ioctl(fd, request, buf, mutate=False):
        nonlocal ops
        assert fd == 42
        if request == h.UA_IOCTL_GET_VERSION:
            return struct.pack("<IIII16sI12x", 1, 8, 0, h.UA_FEAT_FEATURES2, b"fake", d._FEATURES)
        if request == h.UA_IOCTL_BOARD_QUERY:
            struct.pack_into(h._BOARD_QUERY_HEAD, buf, 0, len(buf), 0, 0, 0, 2)
            struct.pack_into("<I", buf, struct.calcsize(h._BOARD_QUERY_HEAD) + 6 * 4, 0x81000000)
            return 0
        if request == h.UA_IOCTL_GET_PLUGIN_CAPS:
            return h._PLUGIN_CAPS.pack(len(buf), 0x3A, ops, 2, 3, 0, 3, 0, int(ops > 3))
        assert request == PLUGIN_INSTANCE and mutate
        fields = list(INSTANCE.unpack(buf))
        if fields[1] == 1:
            fields[3], fields[5], fields[10] = 7, 1, 2
            INSTANCE.pack_into(buf, 0, *fields)
            ops = 268
        elif fields[1] == 8:
            ops = 12
        elif fields[1] == 2:
            ops = 0
        else:
            assert fields[1] == 3
            if fields[14]:
                pointer = fields[15] | fields[16] << 32
                words = (ctypes.c_uint32 * fields[14]).from_address(pointer)
                memory.service(memory.lease, writes=tuple(words))
            else:
                row, start = divmod(fields[13], 1 << 24)
                values = (ctypes.c_uint32 * fields[17]).from_address(fields[9])
                values[:] = memory.service(memory.lease, read=(row, start, fields[17]))
        return 0

    monkeypatch.setattr(d.fcntl, "ioctl", ioctl)
    host = d.Host(42, bundle)
    assert host.start()
    ops = 8
    port = Mock(family=socket.AF_UNIX, type=socket.SOCK_SEQPACKET)
    port.recv.return_value = struct.pack("=8I", 1, 1, 1, *t.INITIAL[:4], 4)
    port.send.return_value = 20
    host.live(port)
    assert host.service() == ((1, 1, 1), 4, True, (.75, .75))
    assert (memory.writes, memory.reads) == (2, 4 * 13 + 1)
    ops = 4
    host.destroy()


@pytest.mark.parametrize("lane,capacity,handles", [
    (1, 2, 1), (1, 4, 1), (2, 4, 2), (3, 4, 3),
    (2, 4, 1), (3, 4, 2),  # Stereo peer alone or alongside another mono.
])
def test_lane_synch_and_surviving_caps(rig, tmp_path, monkeypatch, lane, capacity, handles):
    bundle = d.load_bundle(tmp_path)
    calls = json.loads(bundle.startup)
    recipe = calls[0][1]
    recipe.update(input_pair=[24, 32], resources=["00"*32]*5 + list(bundle.modules))
    raw = json.dumps(calls).encode()
    monkeypatch.setitem(d.FILES, "startup.json", hashlib.sha256(raw).hexdigest())
    peers = handles, lane
    host = d.Host(42, d.Bundle(raw, bundle.table, bundle.spec, bundle.modules),
                  streaming=True, lane=lane, peers=lambda: peers, capacity=capacity)
    rig.ops, rig.instances = 15, handles

    def create(**kwargs):
        assert kwargs["input_pair"] == (24 + lane, 32)
        assert kwargs["resources"] == list(map(bytes.fromhex, recipe["resources"]))
        rig.ops, rig.instances = 12, handles + 1
        return NativeInstance(2, 1, 2)

    def service(*args, **kwargs):
        if not rig.driver.start.called:
            rig.ops = 268
        return (1,)

    def transition(ops, count):
        rig.ops, rig.instances = ops, count

    rig.driver.create.side_effect = create
    rig.driver.service.side_effect = service
    rig.driver.start.side_effect = lambda _: transition(12 if lane + 1 == capacity else 15, handles + 1)
    rig.driver.destroy.side_effect = lambda _: transition(15 if peers[0] else 3, peers[0])
    assert host.start()
    host.live(object())
    if handles < lane:
        # The stereo peer retires before this mono host.
        peers = handles - 1, lane - 2
        transition(15, handles)
    host.destroy(running=True)
    assert host.inserts == 1
    assert host._calls[0][1]["input_pair"] == [24, 32]


@pytest.mark.parametrize("capacity,code,changed", [
    (4, "EDQUOT", False), (4, "ENOSPC", False), (4, "EIO", False), (4, "EADDRINUSE", False),
    (4, "EDQUOT", True), (2, "EDQUOT", False),
])
def test_create_refusal_only_after_proven_four_lane_rollback(rig, tmp_path, monkeypatch,
                                                             capacity, code, changed):
    import errno

    bundle = d.load_bundle(tmp_path)
    calls = json.loads(bundle.startup)
    calls[0][1].update(input_pair=[24, 32], resources=["00"*32]*5 + list(bundle.modules))
    raw = json.dumps(calls).encode()
    monkeypatch.setitem(d.FILES, "startup.json", hashlib.sha256(raw).hexdigest())
    host = d.Host(42, d.Bundle(raw, bundle.table, bundle.spec, bundle.modules),
                  streaming=True, lane=1, peers=lambda: (1, 1), capacity=capacity)
    rig.ops, rig.instances = 15, 1

    def refuse(**kwargs):
        if changed:
            rig.instances += 1
        raise OSError(getattr(errno, code), code)

    rig.driver.create.side_effect = refuse
    if changed:
        with pytest.raises(RuntimeError, match="ownership"):
            host.start()
    elif capacity != 4 or code != "EDQUOT":
        with pytest.raises(OSError, match=code):
            host.start()
    else:
        assert not host.start() and host.quota and host.queries == 2
        assert host.handle is None and not host.inserts
    rig.driver.service.assert_not_called()
    rig.driver.start.assert_not_called()
    rig.driver.destroy.assert_not_called()
    with pytest.raises(RuntimeError):
        host.start()


@pytest.mark.parametrize("case", ["clean", "other profile", "service", "stale", "permission", "invalid",
                                  "lost", "published", "changed count", "peer", "destroy", "bad retirement"])
def test_only_confirmed_bx20st_start_busy_can_cancel(rig, monkeypatch, case):
    import errno

    key = "eqpst" if case == "other profile" else "bx20st"
    profile = d.paired_profile(key)
    recipe = dict(resources=["00"*32]*5 + ["ab"*32], input_pair=[26, 27], commands=[], private_rows=[])
    calls = [["create", recipe], ["read", 0, 7, [1]], ["start"], ["write", [2]]]
    monkeypatch.setattr(profile, "startup", lambda pair, data: calls)
    monkeypatch.setattr(profile, "load_table", Mock())
    bundle = d.Bundle(b"", b"", b"", {"ab"*32: b"M"}, key)
    peers = (1, 1)
    host = d.Host(42, bundle, streaming=True, capacity=4, lane=2, peers=lambda: peers)
    rig.words[host.render_id - d.plugin_license.BOARD_BASE] = 0x81000000
    rig.instances, rig.ops = 1, 15
    instance = NativeInstance(7, 1, 2)

    def create(**kwargs):
        rig.instances, rig.ops = 2, 12
        return instance

    def service(*args, **kwargs):
        rig.ops = 268
        if case == "service":
            raise OSError(errno.EBUSY, case)
        return (1,)

    def start(current):
        nonlocal peers
        assert current is instance
        if case == "peer":
            peers = (1, 2)
        if case == "published":
            rig.ops = 15  # One mono peer plus this started pair leaves a free lane.
        if case == "changed count":
            rig.instances = 1
        errors = {"stale": errno.ESTALE, "permission": errno.EPERM, "invalid": errno.EINVAL, "lost": errno.ENOENT}
        raise OSError(errors.get(case, errno.EBUSY), case)

    def destroy(current):
        assert current is instance
        if case == "destroy":
            raise OSError(errno.EBUSY, case)
        rig.instances, rig.ops = 1, 3 if case == "bad retirement" else 15

    rig.driver.create.side_effect = create
    rig.driver.service.side_effect = service
    rig.driver.start.side_effect = start
    rig.driver.destroy.side_effect = destroy
    if case == "clean":
        assert host.start() is False and host.canceled
        assert (host.handle, host.queries, host.inserts, host.tx) == (7, 2, 1, 5)
    else:
        expected = RuntimeError if case in ("published", "changed count", "peer", "bad retirement") else OSError
        with pytest.raises(expected):
            host.start()
        assert not host.canceled and not host.inserts
    for operation in (host.start, host.destroy, host.service):
        with pytest.raises(RuntimeError):
            operation()
    assert not (host.bound or host.edits or host.polls)
    assert rig.driver.service.call_count == 1
    assert rig.driver.start.call_count == int(case != "service")
    assert rig.driver.destroy.call_count == int(case in ("clean", "destroy", "bad retirement"))


@pytest.mark.parametrize("error", ["EBUSY", "ESTALE"])
def test_staged_pair_real_driver_refusal_without_peers(rig, monkeypatch, error):
    import errno
    from plugin_driver import INSTANCE, PLUGIN_INSTANCE, PluginDriver

    profile = d.paired_profile("bx20st")
    recipe = dict(render_id=2181, dsp=1, stage=True, chain=True, input_pair=[24, 25],
                  resources=["00"*32]*5 + ["ab"*32], private_rows=[[1, 16, 0, 0]],
                  commands=[0x140004, 0, 0, 42])
    calls = [["create", recipe], ["read", 0, 7, [0]], ["start"]]
    monkeypatch.setattr(profile, "startup", lambda pair, data: calls)
    monkeypatch.setattr(profile, "load_table", Mock())
    rig.words[2181 - d.plugin_license.BOARD_BASE] = 0x81000000
    requests = []

    def ioctl(fd, request, buf, mutate):
        assert fd == 42 and request == PLUGIN_INSTANCE and mutate
        fields = list(INSTANCE.unpack(buf))
        op = fields[1]
        requests.append((op, fields[3], fields[10]))
        if op == 1:
            fields[3], fields[5], fields[10] = 37, 1, 2
            INSTANCE.pack_into(buf, 0, *fields)
            rig.instances, rig.ops = 1, 12
        elif op == 3:
            assert fields[17] == 1  # The zero-initialized read buffer matches the recipe.
            rig.ops = 268
        elif op == 8:
            raise OSError(getattr(errno, error), error)
        else:
            assert fields == [INSTANCE.size, 2, 0, 37] + [0] * 15
            rig.instances, rig.ops = 0, 3
        return 0

    monkeypatch.setattr(d, "PluginDriver", lambda fd: PluginDriver(fd, ioctl=ioctl))
    bundle = d.Bundle(b"", b"", b"", {"ab"*32: b"M"}, "bx20st")
    host = d.Host(42, bundle, streaming=True, capacity=4, lane=0, peers=lambda: (0, 0))
    expected = [(1, 0, 0), (3, 37, 2), (8, 37, 2)]
    if error == "EBUSY":
        assert host.start() is False and host.canceled
        expected.append((2, 37, 0))
        assert (rig.instances, rig.ops) == (0, 3)
    else:
        with pytest.raises(OSError) as exc:
            host.start()
        assert exc.value.errno == errno.ESTALE
        assert not host.canceled
    assert requests == expected


def _ampeg_bundle(monkeypatch, *, reverse=False):
    from classic_table import _encode, _startup_hash
    from test_grid_table import fixture

    calls, bank = fixture("ampeg")
    original = _startup_hash(calls)
    pages = [_encode(10, 0, (1,)), _encode(11, 0, (2,)), _encode(12, 0, (3,))]
    calls[0][1].update(commands=pages[0], resources=["ab"*32]*5 + ["cd"*32], private_rows=[
        [1, 650, 0xffffffff, 0] for _ in range(14)], stage=True, chain=True, dsp=1)
    monkeypatch.setattr(profiles, "_AMPEG_PAGES", tuple(
        (len(p), hashlib.sha256(struct.pack(f"<{len(p)}I", *p)).hexdigest()) for p in pages))
    calls[1:1] = [["write", p] for p in (pages[:0:-1] if reverse else pages[1:])]
    # The fixture's initial state is all zeros. Page zero touches no observed word.
    startup = json.dumps(calls).encode()
    bank = bank.replace(original, _startup_hash(calls))
    profile = profiles.Profile(38, 2248, hashlib.sha256(startup).hexdigest(), hashlib.sha256(bank).hexdigest())
    monkeypatch.setitem(profiles.PROFILES, "ampeg", profile)
    return d.Bundle(startup, bank, b"", {"cd"*32: b"x"}, "ampeg")


def test_ampeg_four_lane_lease_and_page_order(rig, monkeypatch):
    with pytest.raises(ValueError, match="initializer"):
        d.Host(42, _ampeg_bundle(monkeypatch, reverse=True), streaming=True, capacity=4, peers=lambda: (0, 0))
    _named_lease(rig, monkeypatch, "ampeg", _ampeg_bundle(monkeypatch), streaming=True)


@pytest.mark.parametrize("fail", [1, 2])
def test_ampeg_incomplete_stage_never_starts(rig, monkeypatch, fail):
    host = d.Host(42, _ampeg_bundle(monkeypatch), lane=3, capacity=4, streaming=True, peers=lambda: (1, 1))
    rig.words[2248 - d.plugin_license.BOARD_BASE] = 0x81000000
    rig.instances, rig.ops = 1, 15

    def create(**kwargs):
        assert kwargs["input_pair"] == (27, 32)
        rig.instances, rig.ops = 2, 12
        return NativeInstance(7, 1, 2)

    def write(instance, *, writes):
        assert writes[1] == (10 + rig.driver.service.call_count) << 24
        if rig.driver.service.call_count == fail:
            raise OSError("unconfirmed page")
        return ()

    rig.driver.create.side_effect = create
    rig.driver.service.side_effect = write
    with pytest.raises(OSError, match="unconfirmed"):
        host.start()
    assert not host.bound and host.writes == fail and host.tx == 4 + fail
    with pytest.raises(RuntimeError):
        host.start()
    rig.driver.start.assert_not_called()


@pytest.mark.parametrize("bad,delta,short", [(6, 0, False), (7, 0, False), (8, 1, False), (7, 1, True)])
def test_reve_repeated_read_never_accepts_motion_or_truncation(rig, bad, delta, short):
    host = rig.host
    host.key = "reve"
    expected = (*range(7), 64, 0x3c800000)
    host._calls = [["create", host._calls[0][1]], ["read", 6, 153, list(expected)], ["start"]]
    host._table.observations = ((6, 153, expected),)
    wrong = tuple(v ^ (i == bad) for i, v in enumerate(expected))
    rig.driver.service.side_effect = [expected, expected[:-1] if short else wrong,
                                      expected if delta else wrong]
    match = "short Rev E readback" if short else "after START differs at"
    with pytest.raises(RuntimeError, match=match) as result:
        host.start()
    if not short:
        assert str(result.value).endswith(f"[{153+bad}], changed between reads at {[153+bad] if delta else []}")
    assert rig.driver.service.call_count == (2 if short else 3)
    with pytest.raises(RuntimeError):
        host.live(object())
    assert not host.bound


def test_reve_transport_failure_stops_before_second_read(rig):
    host = rig.host
    host.key = "reve"
    expected = (*range(7), 64, 0x3c800000)
    host._calls = [["create", host._calls[0][1]], ["read", 6, 153, list(expected)], ["start"]]
    host._table.observations = ((6, 153, expected),)
    rig.driver.service.side_effect = [expected, TimeoutError()]
    with pytest.raises(TimeoutError):
        host.start()
    assert rig.driver.service.call_count == 2 and not host.bound


@pytest.mark.parametrize("key,row", [("reve", 6), ("reve-rec", 10), ("reve-mon", 10)])
@pytest.mark.parametrize("pair", [(32, 0x3d000000), (64, 0x3c800000)])
def test_reve_binds_only_two_identical_running_reads(rig, key, row, pair, capsys):
    host = rig.host
    host.key = key
    host.physical = key != "reve"
    host.code = 8 if not host.physical else d.INPUT_CODES[key]
    host.tx = 0
    expected = (*range(7), 64, 0x3c800000)
    running = (*expected[:7], *pair)
    host._calls = [["create", host._calls[0][1]], ["read", row, 153, list(expected)], ["start"]]
    host._table.observations = ((row, 153, expected),)
    rig.driver.service.side_effect = [expected, running, running]
    assert host.start()
    host._table.bind_reve.assert_called_once_with(pair)
    assert [c.kwargs["read"] for c in rig.driver.service.call_args_list] == [(row, 153, 9)] * 3
    assert f"frames={pair[0]} reciprocal=match" in capsys.readouterr().err


@pytest.mark.parametrize("first,second,reason", [
    ((32, 0x3d000000), (64, 0x3c800000), "changed between reads at \\[160, 161\\]"),
    ((16, 0x3d800000), (16, 0x3d800000), "frames=16 reciprocal=match"),
    ((32, 0x3c800000), (32, 0x3c800000), "frames=32 reciprocal=mismatch"),
    ((0x41234567, 0x41234567), (0x41234567, 0x41234567), "frames=unknown reciprocal=unknown"),
    ((64.0, 0x3c800000), (64, 0x3c800000), "invalid Rev E readback"),
])
def test_reve_unverified_or_changing_block_never_binds(rig, first, second, reason):
    host = rig.host
    host.key = "reve"
    expected = (*range(7), 64, 0x3c800000)
    host._calls = [["create", host._calls[0][1]], ["read", 6, 153, list(expected)], ["start"]]
    host._table.observations = ((6, 153, expected),)
    rig.driver.service.side_effect = [expected, (*expected[:7], *first), (*expected[:7], *second)]
    with pytest.raises(RuntimeError, match=reason) as failure:
        host.start()
    assert str(0x41234567) not in str(failure.value)
    host._table.bind_reve.assert_not_called()
    assert not host.bound


def test_reve_synch_pair_cannot_satisfy_inactive_read(rig):
    host = rig.host
    host.key = "reve"
    expected = (*range(7), 64, 0x3c800000)
    host._calls = [["create", host._calls[0][1]], ["read", 6, 153, list(expected)], ["start"]]
    host._table.observations = ((6, 153, expected),)
    rig.driver.service.return_value = (*expected[:7], 32, 0x3d000000)
    with pytest.raises(RuntimeError, match="before START"):
        host.start()
    rig.driver.start.assert_not_called()
    assert not host.bound
