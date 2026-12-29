# SPDX-License-Identifier: GPL-2.0-only
"""Lease transitions using synthetic data, with no actual device or vendor files."""
import hashlib
import json
from unittest.mock import Mock

import pytest

import desktop_1176 as d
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
    with pytest.raises(RuntimeError):
        rig.host.start()
    with pytest.raises(RuntimeError):
        rig.host.start()
    rig.driver.start.assert_not_called()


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
