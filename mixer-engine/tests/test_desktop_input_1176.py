# SPDX-License-Identifier: GPL-2.0-only
"""Fixed physical 1176LN Legacy leases, synthetic transport and device replies."""
from dataclasses import replace
import errno
import hashlib
import json
import os
from pathlib import Path

import pytest

import desktop_1176 as d
from plugin_driver import NativeInstance
from test_desktop_1176 import rig  # noqa: F401


def input_bundle(tmp_path, monkeypatch, key):
    directory = tmp_path / key
    directory.mkdir()
    modules = {hashlib.sha256(blob).hexdigest(): blob for blob in (b"A", b"B", b"C")}
    monkeypatch.setattr(d, "MODULES", tuple(modules))
    for sha, blob in modules.items():
        (directory / (sha + ".bill")).write_bytes(blob)
    recipe = dict(resources=["00" * 32] * 5 + list(modules), input_pair=[0, 32], render_id=2054,
                  commands=[0x140004, 0, 0, 0], private_rows=[[1, 10, 0, 0]])
    reads = [["read", 0, 7, [0x846]], ["read", 1, 4, [0 if key == "1176-rec" else 4]]]
    raw = json.dumps([["create", recipe], *reads, ["start"], *reads]).encode()
    monkeypatch.setitem(d.INPUT_STARTUPS, key, hashlib.sha256(raw).hexdigest())
    (directory / "startup.json").write_bytes(raw)
    return d.load_bundle(directory, key=key)


def lease(rig, bundle, lane, *, fault=None):
    peers = (1, 2)
    host = d.Host(42, bundle, streaming=True, capacity=4, lane=lane, peers=lambda: peers)
    rig.instances, rig.ops = 1, 15
    instance = NativeInstance(7, 1, 2)
    reads = iter(step for step in json.loads(bundle.startup) if step[0] == "read")

    def create(**kwargs):
        assert tuple(kwargs["input_pair"]) == (lane, 32)
        rig.instances, rig.ops = 2, 12
        return instance

    def service(current, *, read):
        assert current is instance and not host.bound
        _, row, offset, words = next(reads)
        assert read == (row, offset, len(words))
        if not rig.driver.start.called:
            rig.ops = 268
        if fault == ("running" if rig.driver.start.called else "staged"):
            return ()
        return tuple(words)

    def start(current):
        assert current is instance
        if fault in ("busy", "uncertain"):
            if fault == "uncertain":
                rig.ops = 15
            raise OSError(errno.EBUSY, fault)
        rig.ops = 15

    def destroy(current, *, live_input=False):
        assert live_input == (rig.ops == 15)
        assert current is instance
        rig.instances, rig.ops = 1, 4 if rig.ops == 4 else 15

    rig.driver.create.side_effect = create
    rig.driver.service.side_effect = service
    rig.driver.start.side_effect = start
    rig.driver.destroy.side_effect = destroy
    return host


@pytest.mark.parametrize("key,code", [("1176-rec", 13), ("1176-mon", 14)])
@pytest.mark.parametrize("lane,running", [(0, True), (1, False)])
def test_bound_without_controls(rig, tmp_path, monkeypatch, key, code, lane, running):
    bundle = input_bundle(tmp_path, monkeypatch, key)
    host = lease(rig, bundle, lane)
    assert host.start() and host.bound and host.physical
    assert (host.code, host.queries, host.tx, host.writes, host.fills, host.uploads) == (code, 2, 11, 1, 1, 3)
    assert not host.edits and not host.polls
    for op in (host.service, lambda: host.live(None), lambda: host.service_instance(None, writes=[1])):
        with pytest.raises(RuntimeError):
            op()
    d.ControlPort.assert_not_called()
    if not running:
        rig.ops = 4
    host.destroy(running=running)
    assert host.inserts == 1
    rig.driver.destroy.assert_called_once()


@pytest.mark.parametrize("fault", ["staged", "running", "busy", "uncertain"])
def test_failed_before_publish(rig, tmp_path, monkeypatch, fault):
    host = lease(rig, input_bundle(tmp_path, monkeypatch, "1176-rec"), 1, fault=fault)
    if fault == "busy":
        assert not host.start() and host.canceled
        assert (host.inserts, host.tx) == (1, 8)
    else:
        with pytest.raises(RuntimeError):
            host.start()
        assert not host.canceled and not host.inserts
    assert not host.bound
    assert rig.driver.start.call_count == int(fault != "staged")
    assert rig.driver.destroy.call_count == int(fault == "busy")
    with pytest.raises(RuntimeError):
        host.start()


def test_reject_other_mode_lane_or_legacy_table(rig, tmp_path, monkeypatch):
    bundle = input_bundle(tmp_path, monkeypatch, "1176-rec")
    with pytest.raises(ValueError):
        d.load_bundle(tmp_path / bundle.key, key="1176-mon")
    for args in (dict(), dict(streaming=True, capacity=4, lane=2, peers=lambda: (0, 0))):
        with pytest.raises(ValueError):
            d.Host(42, bundle, **args)
    for changed in (replace(bundle, table=b"T"), replace(bundle, startup=b"[]")):
        with pytest.raises(ValueError):
            lease(rig, changed, 0)
    rig.driver.create.assert_not_called()


@pytest.mark.skipif("OA_TEST_INPUT_1176" not in os.environ, reason="optional local mapper data")
@pytest.mark.parametrize("mode,writes", [("rec", 18), ("mon", 19)])
@pytest.mark.parametrize("lane", [0, 1])
def test_local_input_receipts(rig, mode, writes, lane):
    bundle = d.load_bundle(Path(os.environ["OA_TEST_INPUT_1176"]) / mode, key="1176-" + mode)
    host = lease(rig, bundle, lane)
    assert host.start() and host.bound
    assert (host.queries, host.tx, host.writes, host.fills, host.uploads) == (2, 39, writes, 16, 3)
    assert rig.driver.service.call_count == 32
    host.destroy(running=True)


@pytest.mark.parametrize("error", [errno.EADDRINUSE, errno.EDQUOT, errno.EBUSY, errno.ESTALE])
def test_create_conflict_accounting(rig, tmp_path, monkeypatch, error):
    host = lease(rig, input_bundle(tmp_path, monkeypatch, "1176-rec"), 1)
    rig.driver.create.side_effect = OSError(error, "CREATE")
    if error in (errno.EADDRINUSE, errno.EDQUOT):
        assert host.start() is False
        assert host.conflict == (error == errno.EADDRINUSE)
        assert host.quota == (error == errno.EDQUOT)
        assert host.queries == 1 + host.quota
        assert not host.bound and host.handle is None
    else:
        with pytest.raises(OSError):
            host.start()
    rig.driver.service.assert_not_called()
    with pytest.raises(RuntimeError):
        host.start()


@pytest.mark.parametrize("operation", ["create", "destroy"])
def test_conflict_requires_unchanged_occupancy(rig, tmp_path, monkeypatch, operation):
    host = lease(rig, input_bundle(tmp_path, monkeypatch, "1176-rec"), 1)

    def conflict(*args, **kwargs):
        host.peers = lambda: (1, 1)  # Same CAPS count, different lane usage.
        raise OSError(errno.EADDRINUSE, operation)

    if operation == "destroy":
        assert host.start()
    getattr(rig.driver, operation).side_effect = conflict
    with pytest.raises(RuntimeError, match="changed peers"):
        host.start() if operation == "create" else host.destroy(running=True)


def test_refused_live_destroy_keeps_instance_for_later_release(rig, tmp_path, monkeypatch):
    host = lease(rig, input_bundle(tmp_path, monkeypatch, "1176-mon"), 0)
    assert host.start()
    retire = rig.driver.destroy.side_effect
    rig.driver.destroy.side_effect = OSError(errno.EADDRINUSE, "DESTROY")
    assert host.destroy(running=True) is False
    assert host.bound and host.handle == 7 and host.inserts == 0
    rig.driver.destroy.assert_called_once_with(host._instance, live_input=True)
    rig.driver.destroy.side_effect = retire
    host.destroy(running=True)
    assert host.inserts == 1
