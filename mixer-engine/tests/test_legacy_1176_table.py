"""Synthetic batches with the same dimensions, no vendor assets."""
import hashlib
import socket
import struct
from types import SimpleNamespace

import pytest

import legacy_1176_table as t
from legacy_1176 import EFFECT, Virtual1176
from vst3_1176 import ControlPort


def records(*, corrupt=False):
    # Small invented integer payloads. The joint value depends on both controls.
    base = []
    for row, start, n in ([(6, o, 1) for o in (24, *range(29, 42), *range(46, 51), 53, 54, 55, 58, 59)]
                          + [(9, 0, 5), (10, 0, 30), (11, 0, 18)]
                          + [(6, o, 1) for o in (14, 15, 16, 17, 19)]):
        base.extend([0x140000 + 3 + n, row << 24 | start, 0] + [0] * n)
    spans = [(6, 14, 4), (6, 19, 1), (6, 24, 1), (6, 29, 13), (6, 46, 5),
             (6, 53, 3), (6, 58, 2), (9, 3, 2), (10, 3, 3), (10, 7, 16),
             (10, 23, 7), (11, 3, 3), (11, 7, 11)]
    reads = t._layout(base, spans)
    values = list(t.INITIAL)
    counter = 17
    before = []
    for i, v in [(None, None), *t._sweep()]:
        if i is not None:
            if values[i] == v:
                yield i, v, []
                continue
            values[i] = v
        words = base.copy()
        counter += 3
        words[161] = words[177] = counter
        words[165], words[169], words[55] = values[0], values[1], values[3]
        words[3] = 100000 * values[4] + values[2]
        words[99] = 1 + words[3]  # 9:0 changes but is outside the provider's observations.
        if corrupt and counter == 26:
            words[7] = 1  # History-dependent change outside the independent fields.
        after = [('read', r, o, tuple(words[j] for j in ids)) for r, o, ids in reads]
        yield i, v, [*(before or after), ('write', words), *after]
        before = after


@pytest.fixture(scope='module')
def blob():
    data = t._compile(records())
    return data, hashlib.sha256(data).hexdigest()


class ActiveLease:
    def __init__(self, words):
        self.lease = SimpleNamespace(dsp=1)
        self.writes = self.reads = 0
        self.damage_at = None
        self.memory = {(6, 45): struct.unpack('<I', struct.pack('<f', .75))[0]}
        self.store(words)

    def store(self, words):
        start = 0
        while start < len(words):
            length = words[start] & 65535
            row, pos = divmod(words[start + 1], 1 << 24)
            for i, word in enumerate(words[start + 3:start + length]):
                self.memory[row, pos + i] = word
            start += length

    def service(self, instance, *, writes=None, read=None):
        assert instance is self.lease
        if writes:
            self.writes += 1
            self.store(writes)
            return ()
        self.reads += 1
        row, start, n = read
        values = tuple(self.memory[row, start + i] for i in range(n))
        return (values[0] ^ 1, *values[1:]) if self.reads == self.damage_at else values


def controller(blob):
    table = t.load_table(*blob)
    owner = ActiveLease(table.words)
    spec = {'effectName': EFFECT, 'meterSources': {'meter0': {
        'vendorSpecificFloat': 45, 'calibration': [[0., .1], [1., .9]]}}}
    return owner, Virtual1176(owner, owner.lease, table, spec, seed=table.words,
                              observations=table.observations)


def test_fair_automation_and_stopped_target(blob):
    driver, live = controller(blob)
    assert live.service(t.INITIAL) == (None, True)
    assert driver.writes == driver.reads == 0
    order = []
    for i in range(5):
        desired = (i * 100, 0, 0, 0, 1)
        k, synced = live.service(desired)
        order.append(k)
    assert order == [1, 2, 3, 4, 0] and synced
    assert live.values == t.quantize(desired)
    assert driver.writes == 5 and driver.reads == 5 * 26
    assert live.meter() == pytest.approx((.75, .7))


def test_unobserved_meter_cannot_be_a_write(blob):
    seed = list(t.load_table(*blob).words)
    seed[1] = (6 << 24) | 45
    with pytest.raises(ValueError, match='layout'):
        t._layout(seed, ())


def test_offline_words_and_readback_have_distinct_coverage(blob):
    table = t.load_table(*blob)
    edit = table.plan((*t.INITIAL[:4], 3))
    assert edit.words[99] != table.words[99]
    assert edit.words[99] == edit.words[3] + 1
    driver = ActiveLease(edit.words)
    assert driver.memory[9, 0] == edit.words[99]
    driver.memory[9, 0] ^= 1
    # Do not claim that a successful readback verifies an unreadable word.
    actual = tuple((r, o, driver.service(driver.lease, read=(r, o, len(part))))
                   for r, o, part in edit.after)
    assert actual == edit.after


@pytest.mark.parametrize('length', [31, 33, 100])
def test_port_rejects_malformed_before_io(blob, length):
    owner, live = controller(blob)
    local, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with local, peer:
        port = ControlPort(local, live)
        peer.send(bytes(length))
        with pytest.raises(ValueError, match='malformed'):
            port.service()
        for ticket in [(0, 1, 1), (1, 0, 1), (1, 1, 0)]:
            peer.send(struct.pack('=8I', *ticket, *t.INITIAL))
            with pytest.raises(ValueError, match='ticket'):
                port.service()
        peer.send(struct.pack('=8I', 1, 1, 1, *t.INITIAL[:4], 5))
        with pytest.raises(ValueError, match='bounded'):
            port.service()
        peer.close()
        with pytest.raises(ValueError, match='missing'):
            port.service()
        assert owner.reads == owner.writes == 0


def test_control_session_port(blob, monkeypatch):
    owner, live = controller(blob)
    clock = [1.]
    monkeypatch.setattr('time.monotonic', lambda: clock[0])
    local, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with local, peer:
        port = ControlPort(local, live)
        for i, index in enumerate([1, 2, 3, 4, 0, None]):
            peer.send(struct.pack('=8I', 1, 1, 2, 32, 0, 0, 0, 4))
            ticket, changed, reached, reading = port.service()
            assert ticket == (1, 1, 2) and changed == index and reached == (i >= 4)
            assert (reading is not None) == (i == 0)
            assert struct.unpack('=5I', peer.recv(64)) == (*ticket, int(reached), round(.7 * 65536))
        assert live.values == (64, 0, 0, 0, 4)
        assert owner.writes == 5 and owner.reads == 131
        # A new lease must not inherit the previous meter reading.
        owner.memory[6, 45] = 0x7fc00000
        peer.send(struct.pack('=8I', 2, 1, 2, *live.values))
        assert port.service()[3] == (None, None)
        assert struct.unpack('=5I', peer.recv(64)) == (2, 1, 2, 1, 0xffffffff)


def test_closed_worker_cannot_erase_completed_control_or_meter(blob):
    owner, live = controller(blob)
    local, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with local, peer:
        port = ControlPort(local, live)
        peer.send(struct.pack('=8I', 1, 1, 2, 32, 0, 0, 0, 4))
        peer.close()
        ticket, changed, reached, reading = port.service()
        assert ticket == (1, 1, 2) and changed == 1 and not reached
        assert reading is not None and owner.writes == 1 and owner.reads == 27


def test_deadline_before_write_retires_lease(blob, monkeypatch):
    owner, live = controller(blob)
    monkeypatch.setattr('time.monotonic', lambda: float(owner.reads))
    with pytest.raises(TimeoutError):
        live.service((0, 0, 0, 0, 0), deadline=13.)
    assert owner.reads == 13 and owner.writes == 0
    with pytest.raises(RuntimeError, match='retired'):
        live.meter()


def test_first_live_reads_before_host_admission(blob):
    owner, live = controller(blob)
    live.verify()
    assert owner.reads == 13 and not owner.writes
    owner.damage_at = 17
    with pytest.raises(RuntimeError, match='live preset'):
        live.verify()
    with pytest.raises(RuntimeError, match='retired'):
        live.service(t.INITIAL)
    assert not owner.writes


@pytest.mark.parametrize('bad_read,writes', [(1, 0), (13, 0), (14, 1), (26, 1)])
def test_no_live_retry_after_readback_error(blob, bad_read, writes):
    driver, live = controller(blob)
    driver.damage_at = bad_read
    with pytest.raises((ValueError, RuntimeError)):
        live.service((0, 0, 0, 0, 0))
    with pytest.raises(RuntimeError, match='retired'):
        live.service(t.INITIAL)
    assert driver.writes == writes and live.values == t.INITIAL


def test_refuse_history_dependent_sweep():
    with pytest.raises(ValueError, match='transaction differs'):
        t._compile(records(corrupt=True))


def test_quantize_and_lease_commit(blob):
    table = t.load_table(*blob)
    assert table.plan(t.INITIAL) is None
    assert table.quantize((1, 32767, 45, 21824, 4)) == (0, 32768, 64, 21823, 4)
    edit = table.plan((*t.INITIAL[:4], 4))
    assert table.values == t.INITIAL
    assert edit.before == table.observations
    assert edit.words[3] == 416384 and edit.words[161] == edit.words[177] == 23
    with pytest.raises(RuntimeError):
        table.plan(t.INITIAL)
    table.commit(edit, edit.after)
    assert table.values == edit.values and table.observations == edit.after
    assert table.plan(edit.values) is None
    edit = table.plan((28672, 8192, 0, 21823, 4))
    assert edit.words[3] == 400000 and edit.words[161] == 26


def test_rejects_bad_pin_sequence_or_values(blob):
    data, pin = blob
    for invalid in [data[:-1], data[:-1] + bytes([data[-1] ^ 1])]:
        with pytest.raises(ValueError):
            t.load_table(invalid, pin)
    with pytest.raises(ValueError):
        t.load_table(*blob, initial_counter=23)
    table = t.load_table(*blob, initial_counter=32)
    assert table.words[161] == table.words[177] == 32
    for bad in ((), (False, 0, 0, 0, 0), (0, 0, 32769, 0, 0), (0, 0, 0, 0, 5),
                (0, 0, 0, 0, 0), (0,) * 178, (0, 0, 0, -1, 0)):
        with pytest.raises(ValueError):
            table.plan(bad)


@pytest.mark.parametrize('bad', ['prior', 'wrong-edit', 'wrong-type', 'missing'])
def test_bad_commit_permanently_retires_table(blob, bad):
    table = t.load_table(*blob)
    edit = table.plan((*t.INITIAL[:4], 4))
    observed = edit.after
    sent = edit
    if bad == 'prior':
        observed = edit.before
    elif bad == 'wrong-edit':
        sent = edit._replace(words=())
    elif bad == 'wrong-type':
        row, start, words = observed[0]
        observed = ((row, start, tuple(map(float, words))), *observed[1:])
    else:
        observed = observed[:-1]
    with pytest.raises(ValueError, match='retired'):
        table.commit(sent, observed)
    assert table.values == t.INITIAL
    with pytest.raises(ValueError):
        table.commit(edit, edit.after)
    with pytest.raises(RuntimeError, match='retired'):
        table.plan(t.INITIAL)


def test_validate_all_batches_and_knobs_even_with_matching_digest(blob):
    data, _ = blob
    knobs = len(t._MAGIC) + t._SPANS.size
    last = len(data) - t._BATCH.size
    for offset, word in ((last, 0x140006), (last + 4, 0), (last + 8, 1),
                         (last + 12, 0xff800000), (knobs, 0x7fc00000)):
        bad = data[:offset] + word.to_bytes(4, 'little') + data[offset + 4:]
        with pytest.raises(ValueError):
            t.load_table(bad, hashlib.sha256(bad).hexdigest())


def test_bad_layout_and_sequence_exhaustion(blob):
    table = t.load_table(*blob)
    spans = [(r, o, len(w)) for r, o, w in table.observations]
    words = list(table.words)
    words[1] = words[5]
    with pytest.raises(ValueError, match='duplicate'):
        t._layout(words, spans)
    with pytest.raises(ValueError, match='outside'):
        t._layout(table.words, [(127, 0, 1), *spans[1:]])
    with pytest.raises(ValueError, match='boundary'):
        t._layout([0x140005, 0xffffff, 0, 0, 0], spans)
    table._counter = 0x7f800000 - 3
    with pytest.raises(RuntimeError, match='exhausted'):
        table.plan((*t.INITIAL[:4], 4))


def test_all_corners_and_build_identity():
    from types import SimpleNamespace
    values = list(t.INITIAL)
    corners = set()
    for i, v in t._sweep():
        values[i] = v
        if all(x in (0, 32768) for x in values[:4]):
            corners.add(tuple(values))
    assert len(corners) == 80
    transcript = SimpleNamespace(virtual=True)
    slot = '/devices/0/inputs/14/effects/0'
    provider = SimpleNamespace(sample_rate=44100)
    backend = SimpleNamespace(driver=transcript, render_id=2054,
                              providers={(slot, 'UAD UA 1176LN Legacy', (14,)): provider})
    controls = SimpleNamespace(_slot=slot, _tx=SimpleNamespace(backend=backend))
    with pytest.raises(ValueError):
        t.build_table(controls, transcript)


def input_controller(blob):
    from legacy_1176 import Input1176

    table = t.load_input_table(*blob)
    driver = ActiveLease(table.words)
    driver.memory[10, 45] = driver.memory.pop((6, 45))
    spec = {'effectName': EFFECT, 'meterSources': {'meter0': {
        'vendorSpecificFloat': 45, 'calibration': [[0., .1], [1., .9]]}}}
    return driver, table, Input1176(driver.service, driver.lease, table, spec)


def test_input_factory_read_only_then_output_first(blob):
    driver, table, live = input_controller(blob)
    assert live.values == t.INPUT_INITIAL == (16384, 20480, 16384, 21823, 0)
    assert table.words[161] == table.words[177] == 16
    assert {r for r, _, _ in table.observations} == {10, 13, 14, 15}
    assert (driver.reads, driver.writes) == (0, 0)
    live.verify()
    assert live.service(t.INPUT_INITIAL) == (None, True)
    assert (driver.reads, driver.writes) == (13, 0)
    assert live.meter() == pytest.approx((.75, .7))
    virtual = t.load_table(*blob)
    desired = (16320, 20416, 16448, 21760, 1)
    for k, counter in zip((1, 2, 3, 4, 0), (17, 20, 23, 26, 29)):
        assert live.service(desired) == (k, k == 0)
        expected = list(virtual._batch(live.values, counter))
        for j in t._headers(virtual.words)[1::3]:
            expected[j] += 4 << 24
        assert table.words == tuple(expected)
        assert table.observations == tuple((r + 4, o, w) for r, o, w in virtual._observe(expected))
    assert (driver.reads, driver.writes) == (14 + 5 * 26, 5)
    assert live.meter() == pytest.approx((.75, .7))


@pytest.mark.parametrize('bad_read,writes', [(13, 0), (26, 0), (39, 1)])
def test_input_read_error_retires_lease(blob, bad_read, writes):
    driver, table, live = input_controller(blob)
    driver.damage_at = bad_read
    with pytest.raises((ValueError, RuntimeError)):
        live.verify()
        live.service((*t.INPUT_INITIAL[:4], 1))
    with pytest.raises(RuntimeError, match='retired'):
        live.meter()
    assert driver.writes == writes and table.values == t.INPUT_INITIAL


def test_input_rejects_virtual_or_pending_table(blob):
    from legacy_1176 import Input1176

    driver, table, _ = input_controller(blob)
    table.plan((*t.INPUT_INITIAL[:4], 1))
    for wrong in (t.load_table(*blob), table):
        with pytest.raises(ValueError, match='factory'):
            Input1176(driver.service, driver.lease, wrong, {})
    assert driver.writes == driver.reads == 0


def test_input_pins_layout_even_if_digest_recomputed(blob):
    data, pin = blob
    with pytest.raises(ValueError):
        t.load_input_table(data[:-1] + bytes([data[-1] ^ 1]), pin)
    # Reordering entire spans preserves coverage. It must still be rejected.
    p = len(t._MAGIC)
    bad = data[:p] + data[p + 3:p + 6] + data[p:p + 3] + data[p + 6:]
    with pytest.raises(ValueError, match='coverage'):
        t.load_input_table(bad, hashlib.sha256(bad).hexdigest())
    # Exchange two complete writes in every template, preserving destinations.
    raw = bytearray(data)
    for p in range(len(data) - 5 * 513 * t._BATCH.size, len(data), t._BATCH.size):
        raw[p:p + 32] = raw[p + 16:p + 32] + raw[p:p + 16]
    with pytest.raises(ValueError, match='layout'):
        t.load_input_table(bytes(raw), hashlib.sha256(raw).hexdigest())
