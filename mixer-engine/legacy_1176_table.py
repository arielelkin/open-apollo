"""Private offline compilation and bounded playback for one mono recipe.

Build on the ordinary user's offline Transcript after the two drive edits.
Pin the resulting bytes alongside the recipe. A fresh table belongs to one
admitted 48 kHz Virtual 1 or physical input lease. The owner must compare its current batch
and observed spans before use, check every read and retire on uncertainty.
The owner binds the approved digest to the recipe and clock, serializes
exclusive edits from table.values, checks edit.before before each write,
then commits the freshly returned spans and publishes edit.values.

The provider reads 71 of the 82 destinations. It omits words 0..2 on rows
9, 10 and 11 and word 6 on rows 10 and 11. Eight omitted words varied in
the offline sweep (9:0..2, 10:1, 11:0..2 and 11:6). These are compared in
the full emitted batches offline. They remain unconfirmed by device reads.
No file access, device access, authorization or DAW command parsing here.
"""
import hashlib
import random
import struct
from typing import NamedTuple


INPUT_INITIAL = (16384, 20480, 16384, 21823, 0)
INITIAL = (28672, 8192, 16384, 21823, 0)
_MAX = (32768, 32768, 32768, 32768, 4)
_SINGLE = ((0, 165), (1, 169), (3, 55))
_COUNTERS = (161, 177)
_MAGIC = b'OA1176V1'
_BATCH = struct.Struct('<178I')
_SPANS = struct.Struct('<39B')
_KNOB = struct.Struct('<513I')
_SIZE = len(_MAGIC) + _SPANS.size + 3 * _KNOB.size + 5 * 513 * _BATCH.size


def _position(index, step):
    # Preserve the exact installed Release default in the nearest grid cell.
    return INITIAL[3] if index == 3 and step == 341 else step * 64


def quantize(values):
    if (type(values) is not tuple or len(values) != 5
            or any(type(v) is not int or not 0 <= v <= m for v, m in zip(values, _MAX))):
        raise ValueError('expected five bounded Legacy integer controls')
    return (*(_position(i, (values[i] + 32) // 64) for i in range(4)), values[4])


# The input variant moves this entire effect by four rows. Check the
# ordered command boundaries too, including destinations outside readback.
_BLOCKS = (
    *((6, o, 1) for o in (24, *range(29, 42), *range(46, 51), 53, 54, 55, 58, 59)),
    (9, 0, 5), (10, 0, 30), (11, 0, 18),
    *((6, o, 1) for o in (14, 15, 16, 17, 19)),
)
_READS = (
    (6, 14, 4), (6, 19, 1), (6, 24, 1), (6, 29, 13), (6, 46, 5),
    (6, 53, 3), (6, 58, 2), (9, 3, 2), (10, 3, 3), (10, 7, 16),
    (10, 23, 7), (11, 3, 3), (11, 7, 11),
)


def _layout(words, spans):
    # Never reduce a command batch to last-write-wins memory. Reject aliases.
    positions = {}
    blocks = []
    p = 0
    while p < len(words):
        length = words[p] & 65535
        if (words[p] >> 16 != 0x14 or not 4 <= length <= len(words) - p
                or words[p + 2] != 0):
            raise ValueError('unexpected Legacy write')
        row, start = divmod(words[p + 1], 1 << 24)
        blocks.append((row, start, length - 3))
        if start + length - 3 > 1 << 24:
            raise ValueError('Legacy write crosses a row boundary')
        for j in range(length - 3):
            if (row, start + j) in positions:
                raise ValueError('duplicate Legacy write')
            positions[row, start + j] = p + 3 + j
        p += length
    if (tuple(blocks) != _BLOCKS or len(positions) != 82 or (6, 45) in positions
            or (positions.get((6, 14)), positions.get((6, 19))) != _COUNTERS
            or tuple(positions.get((6, i)) for i in (15, 16, 41)) != (165, 169, 55)):
        raise ValueError('unexpected Virtual Legacy layout')
    try:
        reads = tuple((r, o, tuple(positions[r, o + i] for i in range(n))) for r, o, n in spans)
    except KeyError as exc:
        raise ValueError('observation outside the batch') from exc
    if (tuple(spans) != _READS or len(reads) != 13 or any(not ids for _, _, ids in reads)
            or sum(len(ids) for _, _, ids in reads) != 71
            or len({i for _, _, ids in reads for i in ids}) != 71):
        raise ValueError('unexpected Legacy read coverage')
    return reads


def _headers(seed):
    # Call only after _layout has validated all block lengths.
    pos = 0
    headers = []
    while pos < len(seed):
        headers.extend((pos, pos + 1, pos + 2))
        pos += seed[pos] & 65535
    return tuple(headers)


def _validate_batch(words, seed, headers):
    if (len(words) != 178 or any(words[j] != seed[j] for j in headers)
            or any(word & 0x7f800000 == 0x7f800000 for word in words)):
        raise ValueError('unexpected command shape or nonfinite word')


class Edit(NamedTuple):
    values: tuple
    words: tuple
    before: tuple
    after: tuple


class _Table:
    quantize = staticmethod(quantize)
    _initial = INITIAL
    _row_delta = 0

    def __init__(self, data, counter):
        self._data = data
        self._counter = counter
        self._retired = False
        self._pending = None
        self._values = self._initial
        header = _SPANS.unpack_from(data, len(_MAGIC))
        spans = tuple(zip(header[::3], header[1::3], header[2::3]))
        p = len(_MAGIC) + _SPANS.size
        self._knobs = tuple(_KNOB.unpack_from(data, p + i * _KNOB.size) for i in range(3))
        self._offset = p + 3 * _KNOB.size
        seed = self._batch(self._values, counter)
        reads = _layout(seed, spans)
        headers = _headers(seed)
        if any(word & 0x7f800000 == 0x7f800000 for knob in self._knobs for word in knob):
            raise ValueError('nonfinite Legacy control')
        for words in _BATCH.iter_unpack(memoryview(data)[self._offset:]):
            _validate_batch(words, seed, headers)
        self._addresses = headers[1::3]
        self._reads = tuple((r + self._row_delta, o, ids) for r, o, ids in reads)
        self.words = self._relocate(seed)
        self.observations = self._observe(self.words)

    @property
    def values(self):
        return self._values

    def _batch(self, values, counter):
        joint = 513 * values[4] + values[2] // 64
        words = list(_BATCH.unpack_from(self._data, self._offset + joint * _BATCH.size))
        for (i, col), knob in zip(_SINGLE, self._knobs):
            words[col] = knob[(values[i] + 32) // 64]
        for col in _COUNTERS:
            words[col] = counter
        return tuple(words)

    def _relocate(self, words):
        if not self._row_delta:
            return words
        moved = list(words)
        for column in self._addresses:
            moved[column] += self._row_delta << 24
        return tuple(moved)

    def _observe(self, words):
        return tuple((r, o, tuple(words[i] for i in ids)) for r, o, ids in self._reads)

    def plan(self, requested):
        if self._retired:
            raise RuntimeError('retired Legacy table')
        if self._pending is not None:
            raise RuntimeError('unconfirmed Legacy edit')
        target = quantize(requested)
        if target == self._values:
            return None
        if sum(a != b for a, b in zip(target, self._values)) != 1:
            raise ValueError('exactly one control per setter call')
        # The live driver's finite-word guard applies to both counters too.
        # Factory CREATE holds 16. The first setter produces 17, then
        # subsequent confirmed edits advance both sequence words by three.
        counter = 17 if self._counter == 16 else self._counter + 3
        if counter >= 0x7f800000:
            raise RuntimeError('Legacy sequence exhausted')
        words = self._relocate(self._batch(target, counter))
        self._pending = Edit(target, words, self.observations, self._observe(words))
        return self._pending

    def commit(self, edit, observed):
        """Require the actual ordered post-write readback before publishing."""
        if (edit is None or edit is not self._pending or type(observed) is not tuple
                or len(observed) != len(edit.after)
                or any(type(span) is not tuple or len(span) != 3
                       or type(span[0]) is not int or type(span[1]) is not int
                       or type(span[2]) is not tuple or any(type(w) is not int for w in span[2])
                       for span in observed)
                or observed != edit.after):
            self._pending = None
            self._retired = True
            raise ValueError('Legacy edit or observed spans differ, table retired')
        self._values, self.words, self.observations = edit.values, edit.words, edit.after
        self._counter = edit.words[_COUNTERS[0]]
        self._pending = None


class _InputTable(_Table):
    _initial = INPUT_INITIAL
    _row_delta = 4

    def cancel_unpublished(self, edit):
        """The kernel confirmed that this exact factory input proposal was never sent."""
        if self._retired or edit is None or self._pending is not edit:
            self._pending = None
            self._retired = True
            raise ValueError('unexpected unpublished input edit')
        self._pending = None


def _check_data(raw_bytes, expected_sha256):
    if (type(raw_bytes) is not bytes or len(raw_bytes) != _SIZE
            or not raw_bytes.startswith(_MAGIC)
            or hashlib.sha256(raw_bytes).hexdigest() != expected_sha256):
        raise ValueError('unexpected Legacy table')


def load_input_table(raw_bytes, expected_sha256):
    """For the pinned factory REC or MON input CREATE. No drive writes."""
    _check_data(raw_bytes, expected_sha256)
    return _InputTable(raw_bytes, 16)


def is_factory_input(table):
    """Only a fresh input table can bind to a new physical instance."""
    return (type(table) is _InputTable and not table._retired and table._pending is None
            and table.values == INPUT_INITIAL and table._counter == 16)


def load_table(raw_bytes, expected_sha256, *, initial_counter=20):
    """The owner supplies a trusted digest and checks words against its pinned startup."""
    _check_data(raw_bytes, expected_sha256)
    if type(initial_counter) is not int or initial_counter not in (20, 32):
        raise ValueError('unexpected Legacy table or startup sequence')
    return _Table(raw_bytes, initial_counter)


def _sweep():
    for index, _ in _SINGLE:
        for step in range(513):
            yield index, _position(index, step)
        yield index, INITIAL[index]
    for ratio in range(5):
        yield 4, ratio
        for step in range(513):
            yield 2, step * 64
    rng = random.Random(1176)
    for _ in range(350):
        i = rng.randrange(5)
        yield i, rng.randrange(5) if i == 4 else _position(i, rng.randrange(513))

    # Every corner at every ratio. A Gray-code walk changes one knob
    # between adjacent corners. Repeated requests must produce no I/O.
    for ratio in range(5):
        yield 4, ratio
        for n in range(16):
            mask = n ^ (n >> 1)
            for i in range(4):
                yield i, 32768 if mask & (1 << i) else 0


def _reads(calls):
    if len(calls) != 13 or any(c[0] != 'read' for c in calls):
        raise ValueError('unexpected transcript read sequence')
    return tuple((r, o, tuple(words)) for _, r, o, words in calls)


def _compile(records):
    # Compare every original batch, including addresses, masks, constants,
    # seed, before/after spans and counter changes. No fitted DSP formula.
    _, _, initial = next(records)
    seed = tuple(initial[13][1])
    spans = _reads(initial[14:])
    header = _SPANS.pack(*(v for r, o, w in spans for v in (r, o, len(w))))
    _layout(seed, [(r, o, len(w)) for r, o, w in spans])
    headers = _headers(seed)
    knobs = {i: {} for i, _ in _SINGLE}
    joint = {}
    trajectory = []
    values = INITIAL
    for expected, (i, v, calls) in zip(_sweep(), records, strict=True):
        if (i, v) != expected:
            raise ValueError('incomplete Legacy sweep')
        if values[i] == v:
            if calls:
                raise ValueError('repeated control issued I/O')
            continue
        if len(calls) != 27 or calls[13][0] != 'write':
            raise ValueError('expected one bounded batch per edit')
        values = (*values[:i], v, *values[i + 1:])
        words = tuple(calls[13][1])
        _validate_batch(words, seed, headers)
        trajectory.append(Edit(values, words, _reads(calls[:13]), _reads(calls[14:])))
        for index, column in _SINGLE:
            knobs[index].setdefault((values[index] + 32) // 64, words[column])
        joint.setdefault(513 * values[4] + values[2] // 64, words)

    data = (_MAGIC + header
            + b''.join(_KNOB.pack(*(grid[k] for k in range(513))) for grid in knobs.values())
            + b''.join(_BATCH.pack(*joint[k]) for k in range(513 * 5)))
    table = load_table(data, hashlib.sha256(data).hexdigest())
    if table.words != seed or table.observations != spans:
        raise ValueError('initial Virtual drive differs')
    for number, expected in enumerate(trajectory, 1):
        edit = table.plan(expected.values)
        if edit != expected:
            raise ValueError(f'Legacy transaction differs at step {number}')
        table.commit(edit, expected.after)
    return data


def build_table(controls, transcript):
    """Consume only a disposable offline Virtual Transcript after drive setup."""
    backend = controls._tx.backend
    provider = backend.providers.get((controls._slot, 'UAD UA 1176LN Legacy', (14,)))
    if (transcript.virtual is not True or backend.driver is not transcript
            or backend.render_id != 2054 or provider is None or provider.sample_rate != 48000
            or controls._slot != '/devices/0/inputs/14/effects/0'
            or controls.values() != tuple(v / m for v, m in zip(INITIAL, _MAX))):
        raise ValueError('expected the driven offline Virtual 1 setup')

    def records():
        yield None, None, transcript.calls[-27:]
        for i, v in _sweep():
            transcript.calls.clear()
            controls.submit(i, v / _MAX[i])
            if controls.service() != i or controls.values()[i] != v / _MAX[i]:
                raise ValueError('unconfirmed original control')
            yield i, v, transcript.calls

    return _compile(records())
