# SPDX-License-Identifier: GPL-2.0-only
"""Stereo preset, pair isolation and optional private offline replay."""
import copy
import hashlib
import json
import os
from pathlib import Path
import struct

import pytest

import bx20_stereo as stereo
import bx20_table as table
from desktop_classics import PROFILES, write_count
from legacy_1176 import VirtualControls
from tools import build_bx20_stereo as build
from tools.build_1176 import Transcript


def sample(pair):
    recipe = dict(render_id=2181, input_pair=list(pair), chain=True, stage=True, dsp=1)
    page = []
    controls = []
    for row, offset, count in table._SPANS:
        values = [0x3f000000 if row == 33 and 22 <= i <= 25 else 0
                  for i in range(offset, offset + count)]
        if offset == 633954:
            values = [36]
        else:
            for i, value in enumerate(values, offset):
                page.extend(table._encode(row, i, (value,)))
        controls.append(["read", row, offset, values])
    calls = [["create", recipe], ["write", page]]
    for n in range(22, 37):
        calls[-1][1].extend(table._encode(33, 1, (n,)))
        if n in (24, 25, 29):
            for slot in (range(88) if n == 24 else range(88, 616)):
                payload = (n + slot,) * 512
                calls.append(["write", list(table._encode(33, 94 + 1029 * slot, payload))])
        if n != 24:
            calls[-1][1].extend(table._encode(33, 633954, (n,)))
    head = [["read", 0, 0, [0x40000000, 2, 2]], ["read", 0, 4, [34, 2]]]
    strip = [["read", 1, 1, [2, 2]], ["read", 1, 5, [2048]],
             ["read", 1, 8, [0]], ["read", 1, 16, [26]]]
    taps = [["read", 0, 1, [2, 2]], ["read", 6, 1, [2, 2]], ["read", 6, 4, [4]],
            ["read", 0, 9, [2181]], ["read", 1, 4, [0]]]
    carrier = ["read", 0, 7, [2110]]
    sentinels = [["read", 33, i, [v]] for i, v in zip((94, 317026, 632929), (24, 337, 644))]
    calls.extend([*head, *strip, *controls, *taps, *sentinels, carrier, ["start"],
                  *head, *taps, carrier, *controls])
    one = 0x3f800000
    matrix = [(1, 37), (9, 37), (10, one), (11, 0), (12, 0), (13, one), (26, 37), (633954, 37)]
    words = [w for offset, value in matrix for w in (0x00140004, 0x21000000 | offset, 0, value)]
    calls.extend([["write", words], ["read", 33, 9, [37, one, 0, 0, one]],
                  ["read", 33, 26, [37]], ["read", 33, 633954, [37]]])
    raw = table._HEADER.pack(table._STEREO_MAGIC, table._startup_hash(calls))
    raw += bytes(4 * sum(n * width for n, width in table._LAYOUT))
    half = 0x3f000000
    raw += struct.pack("<16I", half, 0, half, one, half, half, half, half,
                       one, half, 0, half, one, 0, 0, one)
    return calls, raw


@pytest.mark.parametrize("pair", stereo.PAIRS)
def test_stereo_requires_complete_matrix_before_dry(pair):
    calls, raw = sample(pair)
    sha = hashlib.sha256(raw).hexdigest()
    assert stereo.KEY not in PROFILES
    assert table.stereo_pair(calls) == pair
    with pytest.raises(ValueError):
        table.load_table(raw, sha, key="bx20", startup=calls)
    for index in (-4, -3, -2, -1):
        changed = calls[:-4] + copy.deepcopy(calls[-4:])
        changed[index][-1][-1] ^= 1
        with pytest.raises(ValueError, match="stereo input"):
            table.stereo_pair(changed)
    t = table.load_table(raw, sha, key=stereo.KEY, startup=calls)
    seq = []
    for wet in (False, True):
        for edit in t.calibration(wet=wet):
            seq.append(edit.words[3])
            t.commit(edit, edit.after)
    assert seq == [40, 43, 46, 49]
    assert t.plan((0, 0, 16384, 0, 16384, 0)).words[-1] == 52


def test_linked_pan_round_trip_and_mixed_replay():
    calls, raw = sample(stereo.PAIRS[0])
    old = b"OABX20S1" + raw[8:-64]
    with pytest.raises(ValueError, match="unexpected BX 20 table"):
        table.load_table(old, hashlib.sha256(old).hexdigest(), key=stereo.KEY, startup=calls)
    mismatch = raw[:-48] + bytes(16) + raw[-32:]
    with pytest.raises(ValueError, match="centered pan"):
        table.load_table(mismatch, hashlib.sha256(mismatch).hexdigest(), key=stereo.KEY, startup=calls)
    t = table.load_table(raw, hashlib.sha256(raw).hexdigest(), key=stereo.KEY, startup=calls)
    assert t.values == (*table._INITIAL, 0)
    for bad in (table._INITIAL, (*table._INITIAL, 2), (*table._INITIAL, True)):
        with pytest.raises(ValueError):
            t.quantize(bad)
    with pytest.raises(RuntimeError, match="calibration"):
        t.plan((*table._INITIAL, 1))
    records = []

    def record(i, edit):
        tx = [["read", *span] for span in edit.before] + [["write", edit.words]]
        tx.extend(["read", *span] for span in edit.after)
        records.append((i, edit.values, tx))
        t.commit(edit, edit.after)

    moves = build._sweep()
    for wet in (False, True):
        for edit in t.calibration(wet=wet):
            record(next(moves)[0], edit)
    for i, value in moves:
        target = list(t.values)
        target[(*build.bx.ORDINALS, 13).index(i)] = build._PAN_POSITIONS.index(value) if i == 13 else value
        edit = t.plan(tuple(target))
        if edit is not None:
            record(i, edit)
    assert build.bx.compile_records(calls, records, key=stereo.KEY) == raw
    for idx, seq in ((4, 52), (6, 61)):
        tx = records[idx][2]
        words = tx[-4][1]
        assert len(words) == 64 and words[3] == seq and words[-1] == seq + 1
        assert words[1::4] == tuple(0x21000000 + o for o in (1, 9, 22, 23, 24, 25, 26, 633954)) * 2
        assert tx[-3:] == [["read", 33, 9, (seq+1,)], ["read", 33, 22, words[43:60:4]],
                           ["read", 33, 633954, (seq+1,)]]
    assert records[5][2][-5][1][7] == 58
    assert records[7][2][-5][1][7] == 67
    t._sequence = 0x7f7fffff
    with pytest.raises(RuntimeError, match="exhausted"):
        t.plan((*t.values[:5], 1))
    t._sequence = 100
    edit = t.plan((*t.values[:5], 1))
    with pytest.raises(ValueError, match="retired"):
        t.commit(edit, edit.after[:-1])
    with pytest.raises(RuntimeError, match="retired"):
        t.plan((*t.values[:5], 1))


def test_stereo_linked_pan_rejects_unpaired_controls():
    values = [0] * 17
    for left, right, link in ((0, 0, 1), (16384, 16384, 0), (32768, 0, 1), (8192, 24576, 1)):
        values[13:16] = [left, right, link]
        with pytest.raises(ValueError):
            build._positions(values)
    for left, right, choice in ((16384, 16384, 0), (0, 32768, 1)):
        values[13:16] = [left, right, 1]
        assert build._positions(values)[5] == choice


def test_only_ordered_cold_uploads_and_exact_checks():
    calls, _ = sample(stereo.PAIRS[0])
    start = calls.index(["start"])
    assert start == 1168
    for i, replacement in (
        (1, ["write", [*calls[1][1], *table._encode(33, 633954, (24,))]]),
        (2, ["write", [*calls[2][1], *calls[2][1]]]),
        (2, ["write", list(table._encode(6, 4, (4,)))]),
        (2, ["write", list(table._encode(33, 94, (0,)))]),
        (2, ["start"]),
        (start - 3, ["read", 33, 317026, [333]]),  # stale value from the first upload
        (start - 1, ["read", 0, 7, [0]]),
        (start + 1, ["read", 0, 0, [0x40000000, 1, 1]]),
        (start + 15, ["read", 33, 633954, [22]]),
    ):
        with pytest.raises(ValueError):
            table.stereo_pair([*calls[:i], replacement, *calls[i + 1:]])


def test_paging_preserves_overlapping_payloads_and_single_marker():
    first = (27 << 24) + 1
    last = (27 << 24) + 633954
    events = [["write", 87, [0]], ["write", first - 1, [22]], ["write", first, [22]],
              ["write", last, [22]], ["begin", first, last, 23], ["end", last, 23],
              ["write", first, [24]], ["write", first + 93, [0] * 512],
              ["begin", first, last, 25], ["write", first + 93, [1] * 512],
              ["end", last, 25]]
    for i in (2, 3):
        with pytest.raises(ValueError, match="marker 22"):
            build._pages(events[:i] + events[i + 1:])
    pages = build._pages(events)
    assert pages == (
        (*table._encode(6, 87, (0,)), *table._encode(33, 0, (22,)),
         *table._encode(33, 1, (22,)), *table._encode(33, 633954, (22,)),
         *table._encode(33, 1, (23,)), *table._encode(33, 633954, (23,)),
         *table._encode(33, 1, (24,)), *table._encode(33, 94, (0,) * 512),
         *table._encode(33, 1, (25,))),
        (*table._encode(33, 94, (1,) * 512), *table._encode(33, 633954, (25,))),
    )


def test_only_inactive_writable_effect_memory_can_stage():
    rows = [(1, 64, 0xffffffff, 0)] * 34
    rows[7] = (1, 64, (6 << 24) + 8, 2)
    driver = Transcript()
    instance = driver.create(commands=[], private_rows=rows, resources=[], stage=True,
                             render_id=2181, input_pair=stereo.PAIRS[0], chain=True)
    for row, offset in ((6, 4), (6, 8), (6, 64), (7, 0), (34, 0)):
        with pytest.raises(ValueError):
            build.stage(driver, instance, table._encode(row, offset, (9,)))
    assert not driver.memory
    page = table._encode(6, 5, (9,))
    build.stage(driver, instance, page)
    assert driver.memory == {(6, 5): 9}
    driver.service(instance, read=(6, 5, 1))
    with pytest.raises(ValueError):
        build.stage(driver, instance, page)
    driver.start(instance)
    with pytest.raises(ValueError):
        build.stage(driver, instance, page)


@pytest.mark.parametrize("pair", [(24, 32), (25, 26), (25, 24), (24, 24), (24, 27)])
def test_wrong_synchronization_pair(pair):
    calls, _ = sample(pair)
    with pytest.raises(ValueError, match="route"):
        table.stereo_pair(calls)


@pytest.mark.parametrize("field", ["normalized_io", "host_requested_io", "io",
                                    "configured_input_channels", "stereo_channel_request"])
def test_reject_mono_configuration(monkeypatch, field):
    desc = dict(normalized_io=[2, 2], host_requested_io=[2, 2], io=[2, 2],
                configured_input_channels=2, block_size=32, latency_samples=974, load_units=3621)
    data = {"descriptor": desc, "profile": {"stereo_channel_request": True}}
    if field == "stereo_channel_request":
        data["profile"][field] = False
    else:
        desc[field] = 1 if field == "configured_input_channels" else [1, 1]
    monkeypatch.setattr(build.paired, "_checked_bundle", lambda *args: data)
    with pytest.raises(ValueError, match="stereo descriptor"):
        build.mapped(None, None, None, None, 14)


def test_pinned_startup_and_bank_integrity(monkeypatch):
    calls, raw = sample(stereo.PAIRS[0])
    data = json.dumps(calls).encode()
    profile = stereo.PROFILES[0]._replace(startup=hashlib.sha256(data).hexdigest(),
                                          controls=hashlib.sha256(raw).hexdigest())
    monkeypatch.setattr(stereo, "PROFILES", (profile, stereo.PROFILES[1]))
    assert stereo.startup(0, data) == calls
    stereo.load_table(0, calls, raw)
    # The route and matrix are untouched. Only the digest can detect this.
    calls[2][1][5] ^= 1
    with pytest.raises(ValueError, match="startup digest mismatch"):
        stereo.startup(0, json.dumps(calls).encode())
    calls[2][1][5] ^= 1
    with pytest.raises(ValueError, match="unexpected BX 20 table"):
        stereo.load_table(0, calls, raw[:-1] + bytes([raw[-1] ^ 1]))


def test_refuse_different_preset_or_pair():
    with pytest.raises(ValueError, match="calibration"):
        build.compile_plans(({}, [1] * 11), ({}, [2] * 11))
    for pair in (-1, True, 2):
        with pytest.raises(ValueError, match="pair"):
            stereo.startup(pair, b"")
    a, bank = sample(stereo.PAIRS[0])
    b, _ = sample(stereo.PAIRS[1])
    with pytest.raises(ValueError):
        table.load_table(bank, hashlib.sha256(bank).hexdigest(), key=stereo.KEY, startup=b)
    a[-4][1][11] = 0
    with pytest.raises(ValueError):
        table.stereo_pair(a)


def kernel_pin(recipe):
    def pack(values):
        return struct.pack(f"<{len(values)}I", *values)

    resources, rows, commands = (recipe[k] for k in ("resources", "private_rows", "commands"))
    x, y, z = recipe["scratch"]
    meta = [recipe["render_id"], len(resources), len(rows), len(commands), x | y << 16, z]
    parts = (pack(meta), bytes.fromhex("".join(resources)), pack(sum(rows, [])), pack(commands))
    return hashlib.sha256(b"".join(hashlib.sha256(part).digest() for part in parts)).hexdigest()


@pytest.mark.skipif("OA_TEST_BX20ST" not in os.environ, reason="optional local stereo data")
@pytest.mark.parametrize("pair", (0, 1))
def test_private_rehearsal(pair):
    path = Path(os.environ["OA_TEST_BX20ST"]) / build.PAIRS[pair]
    startup = (path / "startup.json").read_bytes()
    pins = stereo.files(pair, startup)
    assert {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in path.iterdir()} == pins
    calls = stereo.startup(pair, startup)
    bank = (path / "controls.bin").read_bytes()
    t = stereo.load_table(pair, calls, bank)
    with pytest.raises(ValueError):
        stereo.startup(1 - pair, startup)
    with pytest.raises(ValueError):
        stereo.load_table(1 - pair, calls, bank)

    recipe = calls[0][1]
    assert kernel_pin(recipe) == "38bf012ad638dd4eebe9e7926ef607ccbccde08dfb68523d765011a9efea48e6"
    staged = calls[1:calls.index(["start"])]
    pins = [hashlib.sha256(struct.pack(f"<{len(c[-1])}I", *c[-1])).digest() for c in staged]
    assert hashlib.sha256(b"".join(pins)).hexdigest() == (
        "3e133d36270fb7bf750a3e91bf1905520a4dd6b68358a19b332eb6306c71ae01")
    assert write_count(recipe["commands"]) == 17
    assert len(recipe["private_rows"]) == 76 and len(recipe["resources"]) == 12
    driver = Transcript()
    instance = driver.create(**dict(recipe, resources=[bytes.fromhex(s) for s in recipe["resources"]]))

    def check(spans):
        for row, offset, expected in spans:
            assert driver.service(instance, read=(row, offset, len(expected))) == tuple(expected)

    for action, *args in calls[1:]:
        if action == "start":
            driver.start(instance)
        elif action == "read":
            check([args])
        else:
            assert action == "write"
            if driver.live:
                driver.service(instance, writes=args[0])
            else:
                build.stage(driver, instance, args[0])
    assert len(driver.calls) == 1188
    controls = VirtualControls(driver.service, instance, t)
    one = 0x3f800000
    controls.calibration(wet=False, deadline=None)
    assert tuple(driver.memory[33, i] for i in range(18, 22)) == (one, 0) * 2
    controls.verify()
    controls.calibration(wet=True, deadline=None)
    # CREATE and START are the only non-SERVICE events in the transcript.
    assert len(driver.calls) - 2 == 1241
    writes = sum(write_count(call[1]) for call in driver.calls if call[0] == "write")
    assert write_count(recipe["commands"]) + writes == 6244
    for row in (0, 1, 6):
        check([(row, 1, (2, 2))])
    check([(1, 4, (0, 2048)), (1, 8, (0,)), (1, 16, (26,)), (6, 4, (4,))])
    for i, top in enumerate((1, 32768, 32768, 32768, 32768)):
        values = list(t.values)
        values[i] = top
        controls.service(tuple(values))
        assert controls.values == tuple(values)
    for wide in (1, 0):
        assert controls.service((*t.values[:5], wide)) == (5, True)
        check([(33, 10, (one, 0, 0, one)), (33, 18, (0, one) * 2),
               (33, 22, (one, 0, 0, one) if wide else (0x3f000000,) * 4)])
    driver.destroy(instance)
    assert driver.instance is None


@pytest.mark.skipif("OA_TEST_BX20ST" not in os.environ, reason="optional local stereo data")
@pytest.mark.parametrize("pair", (0, 1))
@pytest.mark.parametrize("monos", (1, 2))
def test_paired_host_live_authorization_and_accounting(pair, monos, monkeypatch):
    import socket
    from unittest.mock import Mock
    import desktop_1176 as d

    path = Path(os.environ["OA_TEST_BX20ST"]) / build.PAIRS[pair]
    bundle = d.load_bundle(path, key=stereo.KEY, pair=pair)
    memory = Transcript()
    driver = Mock()
    monkeypatch.setattr(d, "PluginDriver", lambda fd: driver)
    monkeypatch.setattr(d.hardware.HardwareBackend, "get_version", lambda self: {"features2": d._FEATURES})
    grants = [0] * d.plugin_license.BOARD_WORDS
    query = Mock(return_value=(0, 2, grants))
    monkeypatch.setattr(d.hardware, "board_query", query)
    caps = [monos, 15]

    def ioctl(fd, request, buf):
        assert request == d.hardware.UA_IOCTL_GET_PLUGIN_CAPS
        return d.hardware._PLUGIN_CAPS.pack(len(buf), 0x3A, caps[1], 2, 3, 0, 3, 0, caps[0])

    monkeypatch.setattr(d.fcntl, "ioctl", ioctl)

    def simulate(call, instances, operations):
        def run(*args, **kwargs):
            result = call(*args, **kwargs)
            caps[:] = [instances, operations]
            return result
        return run

    driver.create.side_effect = simulate(memory.create, monos + 1, 12)
    driver.start.side_effect = simulate(memory.start, monos + 1, 12 if monos == 2 else 15)
    driver.destroy.side_effect = simulate(memory.destroy, monos, 15)

    def lease(lane, capacity):
        return d.Host(42, bundle, streaming=True, lane=lane, capacity=capacity, peers=lambda: (monos, monos))

    for lane, capacity in ((0, 2), (1, 4), (3, 4), (2 - pair * 2, 4)):
        with pytest.raises(ValueError):
            lease(lane, capacity)
    query.assert_not_called()
    assert not lease(pair * 2, 4).start()
    driver.create.assert_not_called()
    grants[2181 - d.plugin_license.BOARD_BASE] = 0x81000000

    def service(instance, **kwargs):
        if not memory.live and "writes" in kwargs:
            build.stage(memory, instance, kwargs["writes"])
            return ()
        if not memory.live and kwargs["read"] == (0, 7, 1):
            caps[1] = 268
        return memory.service(instance, **kwargs)

    driver.service.side_effect = service
    host = lease(pair * 2, 4)
    assert host.start()
    assert query.call_count == 2
    recipe = driver.create.call_args.kwargs
    assert recipe["render_id"] == 2181 and recipe["input_pair"] == list(stereo.PAIRS[pair])
    assert tuple(memory.memory[33, i] for i in range(10, 14)) == (0x3f800000, 0, 0, 0x3f800000)
    assert tuple(memory.memory[33, i] for i in range(18, 22)) == (0x3f800000, 0) * 2
    owner, client = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with owner, client:
        host.live(owner)
        assert tuple(memory.memory[33, i] for i in range(18, 22)) == (0, 0x3f800000) * 2
        assert (host.uploads, host.fills, host.tx, host.writes) == (7, 76, 1252, 6244)
        client.send(struct.pack("=10I", 11, 1, 1, 2, 1, 16384, 16384, 0, 16384, 0))
        assert host.service() == ((1, 1, 2), 0, True, None)
        assert struct.unpack("=5I", client.recv(21))[:4] == (1, 1, 2, 1)
        client.send(struct.pack("=10I", 11, 2, 1, 3, 1, 16384, 16384, 0, 16384, 1))
        assert host.service() == ((2, 1, 3), 5, True, None)
        assert struct.unpack("=5I", client.recv(21))[:4] == (2, 1, 3, 1)
        assert tuple(memory.memory[33, i] for i in range(22, 26)) == (0x3f800000, 0, 0, 0x3f800000)
    host.destroy(running=True)
    assert (host.queries, host.inserts, host.edits) == (2, 1, 2)
    assert memory.instance is None
