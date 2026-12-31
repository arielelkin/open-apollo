# SPDX-License-Identifier: GPL-2.0-only
"""Physical 1176LN Legacy and 88RS leases with synthetic transport and device replies."""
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
from test_legacy_1176_table import blob  # noqa: F401


_PINNED_FILES = d.FILES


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


def editable_lease(rig, bundle, bank, lane=1, additional=()):
    """Drive the existing sparse offline transcript through the physical host."""
    from tools.build_1176 import Transcript

    memory = Transcript()
    rig.instances, rig.ops = 0, 3

    def create(**kwargs):
        rig.instances, rig.ops = 1, 12
        assert tuple(kwargs["input_pair"]) == (lane, 32)
        return memory.create(**kwargs)

    def start(current):
        memory.start(current)
        rig.ops = 12 if len(additional) == 3 else 15

    def service(current, **kwargs):
        assert kwargs.pop("live_input", False) is ("writes" in kwargs)
        if not memory.live:
            rig.ops = 268
        return memory.service(current, **kwargs)

    def destroy(current, *, live_input=False):
        assert live_input
        memory.destroy(current)
        rig.instances, rig.ops = 0, 3

    rig.driver.create.side_effect = create
    rig.driver.start.side_effect = start
    rig.driver.service.side_effect = service
    rig.driver.destroy.side_effect = destroy
    host = d.Host(42, bundle, streaming=True, capacity=4, lane=lane, peers=lambda: (0, 0), input_bank=bank,
                  additional=additional)
    rig.words[host.render_id - d.plugin_license.BOARD_BASE] = 0x81000000
    return host, memory


@pytest.mark.parametrize("base,initial,changes,blocks", [
    ("1176", 52, (31,)*5, (32,)*5),
    ("neve88legacy", 53, (18, 18, 18, 18, 23), (4, 4, 4, 4, 41)),
    ("neve88", 119, (54, 38, 38, 53, 37), (16, 3, 3, 16, 7)),
])
@pytest.mark.parametrize("mode,lane", [("mon", 0), ("rec", 1)])
def test_local_editable_input(rig, monkeypatch, tmp_path, base, initial, changes, blocks, mode, lane):
    key = f"{base}-{mode}"
    if base == "1176":
        if not {"OA_TEST_INPUT_1176", "OA_TEST_INPUT_BANK"} <= os.environ.keys():
            pytest.skip("optional local input and mono 1176")
        # The rig replaces the 1176 bank pins. Restore only those pins.
        monkeypatch.setattr(d, "FILES", _PINNED_FILES)
        bundle = d.load_bundle(Path(os.environ["OA_TEST_INPUT_1176"]) / mode, key=key)
        bank = d.load_bundle(os.environ["OA_TEST_INPUT_BANK"])
    else:
        if "OA_TEST_NEVE" not in os.environ:
            pytest.skip("optional local mono 88RS profiles")
        root = Path(os.environ["OA_TEST_NEVE"])
        import desktop_classics

        bundle = d.load_bundle(root.parent / "inputs" / key, key=key)
        stage = tmp_path / base
        stage.mkdir()
        for name in desktop_classics.files(base, (root / base / "startup.json").read_bytes()):
            (stage / name).write_bytes((root / base / name).read_bytes())
        bank = d.load_bundle(stage, key=base)
        with pytest.raises(ValueError):
            editable_lease(rig, bundle, None)
    host, memory = editable_lease(rig, bundle, bank, lane)
    with pytest.raises(RuntimeError):
        host.input_set(0, 0)
    assert host.start() and host.bound and host.tx == initial
    assert not any(c[0] == "write" for c in memory.calls)
    for i, (delta, count) in enumerate(zip(changes, blocks)):
        tx, writes = host.tx, host.writes
        target = 8192 if i < 4 else 1
        assert host.input_set(i, target) == target
        assert (host.tx - tx, host.writes - writes, host.edits) == (delta, count, i+1)
        assert [c[1:3] for c in memory.calls[-4:]] == [[0, 7], [0, 9], [1, 4], [10, 4]]
        assert host.input_set(i, target) == target
        assert host.tx == tx + delta
    if base == "1176":
        assert 0 <= host.input_meter() <= 65536
        assert host.polls == 1 and host.tx == initial + sum(changes) + 1
    else:
        with pytest.raises(RuntimeError):
            host.input_meter()
    # Direct changed during pre-checks. The next *distinct* request must
    # use the same unconsumed sequence even for multi-bank EQ switches.
    service = rig.driver.service.side_effect
    tx, blocks = host.tx, host.writes
    refused = []

    def decline(current, **kwargs):
        if kwargs.get("writes"):
            assert kwargs["live_input"]
            refused.append(kwargs["writes"])
            raise OSError(errno.EADDRINUSE, "Direct changed")
        return service(current, **kwargs)

    rig.driver.service.side_effect = decline
    assert host.input_set(4, 0) is None and host.bound and host.edits == 5
    assert host.tx == tx + {"1176": 13, "neve88legacy": 10, "neve88": 29}[base]
    assert host.writes == blocks and len(refused) == 1
    rig.driver.service.side_effect = service
    assert host.input_set(0, 12288) == 12288 and host.edits == 6
    last = next(c[1] for c in reversed(memory.calls) if c[0] == "write")
    if base == "1176":
        assert last[161] == refused[0][161]
    else:
        assert last[3] == refused[0][3 if base == "neve88legacy" else 7]
    host.destroy(running=True)
    assert host.inserts == 1


@pytest.fixture
def editable_1176(rig, tmp_path, monkeypatch, blob):
    from legacy_1176_table import load_input_table

    bundle = input_bundle(tmp_path, monkeypatch, "1176-rec")
    calls = json.loads(bundle.startup)
    data, pin = blob
    table = load_input_table(data, pin)
    route = [(0, 0, [0x40000000, 1, 1]), (0, 4, [34, 2]), (10, 1, [1, 1]),
             (10, 4, [4]), (0, 9, [2054]), (1, 4, [0]), (0, 7, [2118])]
    words = []
    for r, o, values in route:
        words.extend([0x140003 + len(values), (r << 24) | o, 0, *values])
    calls[0][1]["commands"] = [*words, *table.words]
    calls = [calls[0], calls[1], ["start"], *[["read", *x] for x in route]]
    startup = json.dumps(calls).encode()
    monkeypatch.setitem(d.INPUT_STARTUPS, bundle.key, hashlib.sha256(startup).hexdigest())
    spec = json.dumps({"effectName": "UAD UA 1176LN Legacy", "meterSources": {"meter0": {
        "vendorSpecificFloat": 45, "calibration": [[0, 0], [1, 1]]}}}).encode()
    bank = d.Bundle(b"startup", data, spec, bundle.modules)
    monkeypatch.setattr(d, "FILES", {"startup.json": hashlib.sha256(bank.startup).hexdigest(),
                                     "legacy1176.bin": pin, d.SPEC: hashlib.sha256(spec).hexdigest()})
    return editable_lease(rig, replace(bundle, startup=startup), bank)


@pytest.mark.parametrize("fault", ["bind", "busy", "post", "route", "time"])
def test_failed_edit_never_retries_or_publishes(editable_1176, rig, fault, monkeypatch):
    host, memory = editable_1176
    service = rig.driver.service.side_effect
    writes = 0

    def inject(instance, **kwargs):
        nonlocal writes
        if kwargs.get("writes"):
            writes += 1
            if fault == "busy":
                raise OSError(errno.EBUSY, "input changed")
        reply = service(instance, **kwargs)
        read = kwargs.get("read")
        if ((fault == "bind" and read == (10, 14, 4))
                or (fault == "post" and writes and read == (10, 14, 4))
                or (fault == "route" and writes and read == (10, 4, 1))):
            return (reply[0] ^ 1, *reply[1:])
        if fault == "time" and writes and read == (15, 7, 11):
            monkeypatch.setattr(d.time, "monotonic", lambda: 10**12)
        return reply

    rig.driver.service.side_effect = inject
    if fault == "bind":
        with pytest.raises(RuntimeError, match="^Input 2 1176-rec live preset differs at row 10 offset 14$"):
            host.start()
        assert not any(c[:3] == ["read", 0, 7] for c in memory.calls[memory.calls.index(["start"]):])
    else:
        assert host.start()
        assert memory.calls[-1] == ["read", 0, 7, (2118,)]
        tx, blocks = host.tx, host.writes
        error = {"busy": OSError, "post": ValueError, "route": RuntimeError, "time": TimeoutError}[fault]
        with pytest.raises(error):
            host.input_set(0, 8192)
        assert host.tx - tx == {"busy": 13, "post": 27, "route": 31, "time": 27}[fault]
        assert host.writes - blocks == (0 if fault == "busy" else 32)
    assert not host.bound and not host.edits
    with pytest.raises(RuntimeError):
        host.input_set(0, 8192)
    assert writes == int(fault != "bind")


def test_unpublished_write_preserves_input_and_meter(editable_1176, rig):
    host, memory = editable_1176
    assert host.start()
    service = rig.driver.service.side_effect
    attempted = []

    def conflict(instance, **kwargs):
        if "writes" in kwargs:
            assert kwargs["live_input"]
            attempted.append(kwargs["writes"])
            raise OSError(errno.EADDRINUSE, "Direct changed")
        return service(instance, **kwargs)

    before, tx, blocks = host._controls.values, host.tx, host.writes
    rig.driver.service.side_effect = conflict
    assert host.input_set(0, 8192) is None
    assert host.bound and host._controls.values == before and not host.edits
    assert len(attempted) == 1 and host.tx == tx + 13 and host.writes == blocks
    rig.driver.service.side_effect = service
    assert host.input_set(1, 8192) == 8192
    actual, = [c[1] for c in memory.calls if c[0] == "write"]
    assert actual[161] == attempted[0][161] == 17
    assert host.edits == 1 and host.tx == tx + 44
    memory.memory[10, 45] = 0x7fc00000
    assert host.input_meter() is None and host.polls == 1 and host.bound
    memory.memory[10, 45] = 0x3f000000
    assert host.input_meter() == 32768 and host.polls == 2 and host.tx == tx + 46
    host.destroy(running=True)
    assert host.inserts == 1


@pytest.mark.parametrize("where", ("pre", "post", "route", "meter"))
def test_conflict_errno_from_read_is_fatal(editable_1176, rig, where):
    host, memory = editable_1176
    assert host.start()
    service = rig.driver.service.side_effect

    def unexpected(instance, **kwargs):
        read = kwargs.get("read")
        wrote = any(call[0] == "write" for call in memory.calls)
        if read and ((where == "pre" and not wrote) or (where == "post" and wrote)
                     or (where == "route" and wrote and read == (0, 9, 1)) or where == "meter"):
            raise OSError(errno.EADDRINUSE, "read")
        return service(instance, **kwargs)

    rig.driver.service.side_effect = unexpected
    with pytest.raises(OSError):
        host.input_meter() if where == "meter" else host.input_set(0, 8192)
    assert not host.bound and not host.edits and not host.polls
    with pytest.raises(RuntimeError):
        host.input_set(1, 8192)
