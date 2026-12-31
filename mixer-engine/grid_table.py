# SPDX-License-Identifier: GPL-2.0-only
"""Replay coupled control grids. Private banks never supply command addresses."""
import hashlib
import math
import struct
from typing import NamedTuple

from classic_table import Edit, _encode, _observe, _startup_hash, stereo_pair


# Keep stereo routes, starts and banks separate even when the coefficient
# cells are identical. Pultec-Pro also has a shorter stereo EQP block.
STEREO = {
    "ampegst": "ampeg",
    "inflatorst": "inflator", "envolutionst": "envolution", "maagst": "maag",
    "pultecprost": "pultecpro", "heliosst": "helios",
    "realverbst": "realverb", "cs1st": "cs1",
    "rawst": "raw", "subsynthst": "subsynth", "ua610bst": "ua610b",
    "moogst": "moog", "moogsest": "moogse", "moogxlst": "moogxl",
}


class Group(NamedTuple):
    """Controls with a joint response. A setter may republish other groups."""
    indices: tuple
    payload: tuple  # (row, offset, width) retained per joint position
    writes: tuple   # same format, widths 0, -1, ... denote successive sequence tags

    # Independent mapper sequence (first tag and increment), where present.
    counter: tuple = ()

    def addresses(self):
        return tuple((r, o + i) for r, o, n in self.payload for i in range(n))

    def cell(self):
        return struct.Struct(f"<{sum(n for _, _, n in self.payload)}I")


class Layout(NamedTuple):
    render_id: int
    first: int
    before: tuple
    groups: tuple


def _runs(row, start, end, size=16):
    return tuple((row, i, min(size, end-i)) for i in range(start, end, size))


def _scalars(row, *offsets):
    return tuple((row, o, 1) for o in offsets)


def _scalar(i, row, offset):
    spans = _scalars(row, offset)
    return Group((i,), spans, spans)


# The two 2091 variants republish the same pair of marked banks. SE
# additionally publishes its resonance flag at row 7, word 17 before
# the scalar. Other bank edits must retain this flag.
_MOOG_BANKS = ((10, 7, 0), *_scalars(10, 8, 9), (10, 11, 0),
               (7, 7, -1), *_scalars(7, 10, 8, 9, *range(11, 18)), (7, 18, -1))


def _moog(se):
    return Layout(2091, 21, ((6, 31, 1), (6, 39, 10), (7, 7, 12), (10, 7, 3), (10, 11, 1)), (
        _scalar(0, 6, 43),
        Group((1,), ((7, 17, 1), (6, 44, 1)), (*_MOOG_BANKS, (6, 44, 1))) if se else _scalar(1, 6, 44),
        Group((2, 3, 5, 6), ((7, 8, 9 if se else 10),), _MOOG_BANKS),
        Group((4,) if se else (4, 15), ((10, 9, 1),), _MOOG_BANKS),
        _scalar(7, 6, 31), _scalar(8, 6, 40), _scalar(9, 6, 39), _scalar(10, 6, 41),
        Group((11,), ((6, 47, 2),), _scalars(6, 47, 48)),
        _scalar(12, 6, 42), Group((13, 14), ((6, 45, 2),), _scalars(6, 45, 46))))


def _xl(indices, *offsets):
    spans = _scalars(6, *offsets)
    return Group(indices, spans, spans)


# The XL range switches emit two identical copies of the rate pair.
# Boost republishes the volume, mix and balance, leaving Output Sum (word 83) alone.
_XL_OUTPUT = _scalars(6, 80, 81, 82, 84)
_XL_DRIVE = _scalars(6, 61, 62)
_XL_ENV = _scalars(6, 529, 530)
_XL = Layout(2222, 1, (
    (6, 33, 1), (6, 36, 2), (6, 61, 16), (6, 77, 8),
    *((6, i, 6) for i in (157, 179, 201, 223)), (6, 331, 1), (6, 341, 4), (6, 346, 1),
    (6, 349, 7), (6, 371, 4), (6, 529, 2), (7, 7, 2), (7, 10, 1), (14, 10, 2), (15, 10, 2)), (
    _xl((0,), 75, 355), _xl((1,), 76, 341), _xl((2, 3), 343, 344, 78, 79, 346),
    _xl((4,), 77, 349), _scalar(5, 6, 331),
    Group((6,), _scalars(6, 61), _XL_DRIVE),
    Group((7,), _scalars(6, 62), _XL_DRIVE + _XL_OUTPUT),
    Group((8,), _scalars(6, 80), _XL_OUTPUT), Group((9,), _scalars(6, 81), _XL_OUTPUT),
    _scalar(10, 6, 63), _scalar(11, 6, 64),
    Group((12,), _scalars(6, 529), _XL_ENV), Group((13,), _scalars(6, 530), _XL_ENV),
    _xl((14,), 371, 372, 373, 374),
    Group((15,), _scalars(6, 69, 73), _scalars(6, 69, 73) * 2), _scalar(16, 6, 71),
    Group((17,), _scalars(6, 70, 74), _scalars(6, 70, 74) * 2), _scalar(18, 6, 72),
    _xl((19,), 350, 65), _xl((20, 21), 351, 352, 353, 354, 67, 68)))


# Helios republishes EQ and output in every edit. Only the changed group's
# payload comes from the new cell. The other bank must still match readback.
_HELIOS = ((13, 7, 0), (13, 8, 23), (13, 40, 0),
           (10, 7, -1), (10, 8, 1), (10, 9, 1), (10, 10, -1))
_HELIOS_READ = ((10, 7, 4), (13, 7, 16), (13, 23, 8), (13, 40, 1))
_AIR = ((13, 25, 5), (13, 35, 1))


def _pultec(indices, offset, count=20):
    payload = ((13, offset, count),)
    return Group(indices, payload, ((13, 7, 0), *payload, (13, 54, 0)))


def _tail(tag):
    return ((6, 29, tag), *_scalars(6, 371, 372, 378, 373, 375, 374, 376, 377, 379, 381, 383, 380, 382, 384),
            (6, 365, tag), (6, 385, 4))


# The 610-B EQ republishes the input gain tail. Do not recalculate it from
# the EQ grid or from the factory preset after an input gain edit.
_INPUT = _scalars(6, 39, 41, 40, 42, 44)
_CURVE = (*_runs(6, 53, 365, 33), (6, 52, 1))
_BANDS = ((7, 10, 6), (7, 16, 6), (7, 22, 6), (7, 28, 8), (7, 36, 8))
_OUTPUT = _scalars(10, 10, 8, 9)
_CS1_MIX = ((6, 116, 4), *_scalars(6, 120, 121))
_CS1_MOD = _scalars(6, 128, 129, 127, 125)
_RV_MIX = ((6, 163, 4), (6, 155, 4), (6, 159, 4))
_RV_DIFFUSE = ((6, 405, 8), (6, 47, 32))

# The two Oxford processors republish a complete block for every knob.
# Replay unchanged values from the last readback, including the cold preset.
_INFLATOR = ((7, 7, 0), *_scalars(7, 9, 13, 12, 10, 11, 15, 14, 8), (7, 16, 0))
_ENVO = ((7, 7, 0), *_scalars(7, 8, 10, 9, 11, 12, 13, 14, 15), (7, 16, 7), (7, 23, 7),
         *_scalars(7, *range(30, 36), *range(42, 46), *range(36, 42), *range(46, 50)), (7, 50, 0))


def _envelope(index, *offsets):
    return Group((index,), _scalars(7, *offsets), _ENVO)


# Raw uses two independent counters. A distortion edit sends nine scalars
# before the filter bank. Volume and output send the same joint gain twice.
_RAW_DRIVE = _scalars(6, 2532, 2536, 2538, 2540, 2534, 2544, 2546, 2548, 2542)
_RAW_FILTERS = ((7, 8, 6), (7, 14, 6), (7, 20, 6), (7, 26, 9), (7, 35, 9))


def _sub(index, *spans):
    payload = tuple((13, offset, width) for offset, width in spans)
    return Group((index,), payload, payload)


# The last 10:186 write also carries a fixed all-ones sentinel, filtered
# by the mapper from floating-point observations and kept out of the bank.
_AMPEG_CAB = (*_runs(10, 21, 213, 33), (10, 216, 1), (11, 38, 2))
_AMPEG_INPUT = ((13, 28, 5),)
_AMPEG_VOLUME = ((10, 421, 5), (10, 436, 5), (10, 471, 1))
_AMPEG_TONE = ((10, 497, 5), (10, 512, 5), (10, 527, 5), (10, 547, 1))


LAYOUTS = {
    "ampeg": Layout(2248, 1, (
        *_runs(10, 21, 213), (10, 216, 1), *_AMPEG_VOLUME, *_AMPEG_TONE, (11, 38, 2), *_AMPEG_INPUT), (
        _scalar(0, 13, 1), _scalar(1, 13, 2), Group((2,), _AMPEG_CAB, _AMPEG_CAB),
        Group((3,), _AMPEG_INPUT, _AMPEG_INPUT), Group((4, 5, 6), _AMPEG_VOLUME, _AMPEG_VOLUME),
        Group((7, 8), _AMPEG_TONE, _AMPEG_TONE), _scalar(9, 13, 0))),
    "inflator": Layout(2121, 2, ((7, 7, 10),), tuple(
        Group((i,), _scalars(7, o), _INFLATOR) for i, o in enumerate((10, 15, 14, 11, 9, 12, 13)))),
    "envolution": Layout(2204, 2, _runs(7, 7, 51), (
        _envelope(0, 42), _envelope(1, 30, 32), _envelope(2, 45), _envelope(3, 44),
        _envelope(4, 31, 34, 35), Group((5, 6), ((7, 16, 7),), _ENVO), _envelope(7, 14),
        _envelope(8, 46), _envelope(9, 47), _envelope(10, 49), _envelope(11, 48),
        Group((12, 13), ((7, 23, 7),), _ENVO), _envelope(14, 15), _envelope(15, 13),
        _envelope(16, 10), _envelope(17, 11), _envelope(18, 12))),
    "raw": Layout(2169, 6, (
        (6, 2531, 2), *_scalars(6, *range(2534, 2551, 2)), *_runs(7, 7, 45),
        (14, 7, 2), (14, 10, 1), (17, 7, 2), (17, 10, 1)), (
        Group((0,), (*_RAW_DRIVE, *_RAW_FILTERS),
              (*_RAW_DRIVE, (7, 7, 0), *_RAW_FILTERS, (7, 44, 0)), (6, 6)),
        _scalar(1, 6, 2550),
        Group((2, 3), ((14, 8, 1), (17, 8, 1)),
              ((14, 7, 0), (14, 8, 1), (14, 10, 0), (17, 7, -1), (17, 8, 1), (17, 10, -1)),
              (14, 9)),
        _scalar(4, 6, 2531))),
    "subsynth": Layout(2226, 1, (
        (13, 3, 3), *_runs(13, 7, 50), (13, 65, 15), (13, 100, 5), *_runs(13, 110, 132)), (
        _scalar(0, 13, 9), _sub(1, (100, 5)),
        _sub(2, (65, 5), (110, 1)), _scalar(3, 13, 128),
        _sub(4, (70, 5), (111, 1)), _scalar(5, 13, 129),
        _sub(6, (75, 5), (112, 1)), _scalar(7, 13, 130),
        _sub(8, (11, 4)), _scalar(9, 13, 5), _scalar(10, 13, 8), _scalar(11, 13, 4),
        _sub(12, (15, 10)), _sub(13, (25, 10)), _sub(14, (35, 15), (131, 1)),
        _sub(15, (10, 1), (113, 5)))),

    "moog": _moog(False),
    "moogse": _moog(True),
    "moogxl": _XL,

    "realverb": Layout(2066, 397, (
        *_runs(6, 16, 79), (6, 155, 13), *_runs(6, 244, 413), (6, 415, 1),
        *((r, o, n) for r in (18, 21) for o, n in ((3, 3), (7, 16), (23, 11)))), (
        Group((0, 1), _RV_MIX, tuple(span for i, block in enumerate(_RV_MIX)
                                   for span in ((6, 16, -i), block, (6, 167, -i)))),
        Group((2,), _RV_DIFFUSE, ((6, 244, 0), (6, 405, 8), (6, 415, 0),
                                  (6, 16, -1), (6, 47, 32), (6, 167, -1))),
        Group((3, 4), ((6, 17, 30),), ((6, 16, 0), (6, 17, 30), (6, 167, 0))))),

    "cs1": Layout(2064, 28, (
        (6, 12, 10), *_runs(6, 23, 74), (6, 105, 16), (6, 121, 2), (6, 125, 6),
        (6, 158, 16), (6, 174, 4),
        *((r, o, n) for r in (22, 23, 26, 29) for o, n in ((3, 3), (7, 16), (23, 9)))), (
        Group((0, 1), _CS1_MIX, ((6, 105, 0), *_CS1_MIX, (6, 122, 0))),
        Group((2, 3), _CS1_MOD, _CS1_MOD))),

    "maag": Layout(2153, 1, ((13, 25, 13),),
                   (*(_scalar(i, 13, 30+i) for i in range(5)), Group((5, 6), _AIR, _AIR),
                    _scalar(7, 13, 36))),
    "helios": Layout(2077, 24, _HELIOS_READ, (
        Group((0, 1, 2, 3), ((13, 8, 23),), _HELIOS),
        Group((4, 5), ((10, 8, 2),), _HELIOS))),
    "pultecpro": Layout(2076, 42, ((10, 7, 4), *_runs(13, 7, 48), (13, 54, 1)),
                        (_pultec((0, 1, 2, 3), 28), _pultec((4, 5, 6), 8))),
    "ua610b": Layout(2122, 68, (
        (6, 29, 1), (6, 39, 4), (6, 44, 1), *_runs(6, 52, 366), *_runs(6, 371, 389),
        (7, 7, 2), *_runs(7, 10, 44), (7, 50, 1), (10, 7, 12), (10, 20, 1)), (
        Group((0,), (*_INPUT, *_CURVE, (6, 371, 18)),
              ((6, 29, 0), *_INPUT, (6, 365, 0), (6, 29, -1), *_CURVE, (6, 365, -1), *_tail(-2))),
        Group((1, 2), _BANDS, ((7, 7, 0), *_BANDS, (7, 50, 0), *_tail(-1))),
        Group((3, 4), _OUTPUT, ((10, 7, 0), *_OUTPUT, (10, 20, 0))))),
}


# The stereo EQP setter skips row 13 words 28 through 30 on reads and writes.
_PULTEC_STEREO = Layout(2076, 42, ((10, 7, 4), *_runs(13, 7, 28), *_runs(13, 31, 48), (13, 54, 1)),
                        (_pultec((0, 1, 2, 3), 31, 17), _pultec((4, 5, 6), 8)))


# Precision Mix Rack has separate directory and board IDs. Keep this
# compiler path out of build_virtual's one-ID rehearsal inventory.
def _precision(indices, end, *spans):
    return Group(indices, spans, ((6, 12, 0), *spans, (6, end, 0)))


_PRECISION_DELAY = Layout(2063, 32, (*_runs(6, 12, 42), (6, 44, 6)), (
    _precision((0, 1), 41, (6, 27, 4), *_scalars(6, 31, 32)),
    _precision((2,), 41, (6, 33, 8)), _precision((3,), 41, (6, 13, 6))))

PRECISION = {
    "pchannel": Layout(2062, 102, ((6, 12, 12), *_runs(6, 75, 116), (6, 341, 1)), (
        *(_precision((i,), 115, (6, 75+8*i, 8)) for i in range(4)),
        _precision((4,), 115, (6, 107, 8), *_scalars(6, 13, 14)),
        _precision((5,), 115, (6, 17, 1)), _precision((6,), 115, (6, 18, 1)),
        _precision((7,), 115, *_scalars(6, 21, 341, 15, 16)))),
    "pdelay": _PRECISION_DELAY,
    # The long-delay title has its own preset and setter sequence.
    "pdelayl": _PRECISION_DELAY._replace(first=26),
    "preflect": Layout(2061, 20, (
        *_runs(6, 12, 32),
        *((r, o, n) for r in (14, 15, 18, 21) for o, n in ((3, 3), (7, 16), (23, 9)))), (
        _precision((0, 1), 31, (6, 23, 4), *_scalars(6, 29, 30)),
        _precision((2,), 31, *_scalars(6, 27, 28)),
        _precision((3,), 31, (6, 13, 10)))),
}
PRECISION_STEREO = {key + "st": key for key in PRECISION}


def layout_for(key):
    precision = PRECISION_STEREO.get(key, key)
    if precision in PRECISION:
        return PRECISION[precision]
    if key == "pultecprost":
        return _PULTEC_STEREO
    if key in ("moogst", "moogsest"):
        # The Stereo setter runs during CREATE and consumes sequence tags.
        return LAYOUTS[STEREO[key]]._replace(first=25)
    return LAYOUTS.get(STEREO.get(key, key))


# Some factory values cannot be reproduced by a normalized setter. Raw
# emits a different filter bank after a distortion change. Envolution
# rounds certain defaults to its 32768-unit grid. Only allow the observed
# LE32 cold cell concatenated with the exact returned cell, per group.
_RESTORES = {
    # Channel Strip starts each flat band as identity. The native gain
    # setter restores zero dB using its filter state after the first edit.
    (2062, (0,)): "5db3719c732f7b5169227f8fc7503ac1bcd15cbc6e11a2d4d9f51b5e6fc96da0",
    (2062, (1,)): "c65463ac8e68871121b041321cf8cede867485cf432b72685a0ca39db904ec53",
    (2062, (2,)): "b64d37842f46e89cfe3fe2f6729d81a752b785ec055a3822c378cdd29f227318",
    (2062, (3,)): "4db85197f217626b14fc58489df3fc9b0db4c691a7d2473052179ce38e338c3b",
    (2062, (4,)): "18353f27082737d0f8346c2c3021a4ad3cd943b164386e109c27fe0db1df4886",
    (2204, (3,)): "c05c38f956f0014258396663625cb6d8056452340a544a25260623b9c78378e9",
    (2204, (4,)): "b053a19d9cef0258db2d4094900146fc9539c62f466429a2ab35c53426aa50c2",
    (2204, (9,)): "4e42402aad6404115e35e4b13bbdd474c30a5fa93d7ad5202cbe4c5e9934e486",
    (2204, (11,)): "3af7065f2b549a62374eaed748f2fdc34e9e0b7b24d385d21391c654f98f674a",
    (2204, (16,)): "e6b60dac0b251ed768512ec0f5669689dc889a0527bf272d5dde2325bd10f16a",
    (2169, (0,)): "cda55d16582e9f40fca9a5117b9192275bab23cdaaa60c45e36a776fea5e44c6",
}


_HEADER = struct.Struct("<8s12s32s")
_AXIS = struct.Struct("<3H")  # maximum, stride, factory value in native units


def header(key, startup):
    return _HEADER.pack(b"OAGRID01", key.encode(), _startup_hash(startup))


class Grid:
    def __init__(self, layout, axes):
        self.layout = layout
        self.axes = tuple(axes)
        indices = [i for group in layout.groups for i in group.indices]
        if (not self.axes or sorted(indices) != list(range(len(self.axes)))
                or any(not 0 <= value <= high <= 32768 or high == 0 or step <= 0 or high % step
                       for high, step, value in self.axes)):
            raise ValueError("invalid control grid")
        self.initial = self.padded(tuple(value for _, _, value in self.axes))

    @staticmethod
    def padded(values):
        return values + (0,) * (5-len(values))

    def quantize(self, values):
        if (type(values) is not tuple or len(values) != len(self.initial)
                or any(type(x) is not int for x in values) or any(values[len(self.axes):])):
            raise ValueError("expected bounded positions with zero padding")
        cells = []
        for raw, (high, step, default) in zip(values, self.axes):
            if not 0 <= raw <= high:
                raise ValueError("position outside grid")
            cell = (raw + step//2) // step
            cells.append(default if cell == (default + step//2) // step else cell * step)
        return self.padded(tuple(cells))

    def group(self, index):
        return next(g for g in self.layout.groups if index in g.indices)

    def size(self, group):
        return math.prod(1 + self.axes[i][0] // self.axes[i][1] for i in group.indices)

    def index(self, group, values):
        result = 0
        for i in group.indices:
            high, step, _ = self.axes[i]
            result = result * (1 + high // step) + (values[i] + step//2) // step
        return result


def _post(writes):
    """Read back touched addresses once, sorted in contiguous runs of up to 16."""
    spans = []
    for r, w in sorted({(r, o+j) for r, o, n in writes for j in range(max(n, 1))}):
        if spans:
            row, start, count = spans[-1]
            if row == r and start + count == w and count < 16:
                spans[-1] = row, start, count + 1
                continue
        spans.append((r, w, 1))
    return tuple(spans)


class _Table(Grid):
    def __init__(self, layout, startup, data):
        count = sum(len(group.indices) for group in layout.groups)
        offset = count * _AXIS.size
        super().__init__(layout, _AXIS.iter_unpack(data[:offset]))
        self._next = {None: layout.first}
        self.values = self.initial
        self._memory = {(r, o+i): word for call in startup if call[0] == "read"
                        for _, r, o, data_words in (call,) for i, word in enumerate(data_words)}
        self.observations = _observe(self._memory, layout.before)
        self._banks = {}
        self._pending = None
        self._retired = False
        for group in layout.groups:
            if group.counter:
                self._next[group] = group.counter[0]
            cell = group.cell()
            end = offset + self.size(group) * cell.size
            if end > len(data):
                raise ValueError("truncated grid")
            bank = tuple(cell.iter_unpack(data[offset:end]))
            cold = tuple(self._memory[a] for a in group.addresses())
            restored = bank[self.index(group, self.initial)]
            if restored != cold:
                pin = hashlib.sha256(cell.pack(*cold) + cell.pack(*restored)).hexdigest()
                if pin != _RESTORES.get((layout.render_id, group.indices)):
                    raise ValueError("wrong cold preset or restored cell")
            if any((w & 0x7fffffff) >= 0x7f800000 for entry in bank for w in entry):
                raise ValueError("nonfinite grid")
            self._banks[group] = bank, _post(group.writes)
            offset = end
        if offset != len(data):
            raise ValueError("trailing grid bytes")

    def plan(self, requested):
        if self._retired or self._pending is not None:
            raise RuntimeError("retired or unconfirmed grid")
        target = self.quantize(requested)
        if target == self.values:
            return None
        changed = [i for i, x in enumerate(target) if x != self.values[i]]
        if len(changed) != 1:
            raise ValueError("one grid control per edit")
        group = self.group(changed[0])
        bank, post = self._banks[group]
        memory = self._memory.copy()
        memory.update(zip(group.addresses(), bank[self.index(group, target)], strict=True))
        counter = group if group.counter else None
        sequence = self._next[counter]
        words, advance = [], 0
        for row, offset, n in group.writes:
            if n <= 0:
                memory[row, offset] = sequence - n
                advance = max(advance, 3 * (1-n))
            data = tuple(memory[row, offset+j] for j in range(max(n, 1)))
            if self.layout.render_id == 2248 and (row, offset, n) == (10, 186, 27):
                data += (0xffffffff,)
            words.extend(_encode(row, offset, data))
        if group.counter:
            advance = group.counter[1]
        if sequence + advance >= 0x7f800000:
            raise RuntimeError("grid sequence exhausted")
        self._pending = Edit(target, tuple(words), self.observations, _observe(memory, post))
        self._proposed = memory, counter, sequence + advance
        return self._pending

    def commit(self, edit, observed):
        if (edit is None or edit is not self._pending or type(observed) is not tuple
                or observed != edit.after or any(type(r) is not int or type(o) is not int
                    or any(type(w) is not int for w in words) for r, o, words in observed)):
            self._retired = True
            self._pending = None
            raise ValueError("unconfirmed grid edit, table retired")
        self._memory, counter, sequence = self._proposed
        self._next[counter] = sequence
        self.observations = _observe(self._memory, self.layout.before)
        self.values = edit.values
        self._pending = None


def load_table(raw_bytes, expected_sha256, *, key, startup):
    layout = layout_for(key)
    if (layout is None or type(raw_bytes) is not bytes or hashlib.sha256(raw_bytes).hexdigest() != expected_sha256
            or not startup or startup[0][0] != "create" or startup[0][1]["render_id"] != layout.render_id
            or not raw_bytes.startswith(header(key, startup))):
        raise ValueError("unexpected grid or startup")
    if key in STEREO or key in PRECISION_STEREO:
        stereo_pair(startup, layout.render_id)
    elif startup[0][1].get("input_pair") != [24, 32]:
        raise ValueError("unexpected mono grid route")
    try:
        return _Table(layout, startup, raw_bytes[_HEADER.size:])
    except (KeyError, struct.error) as error:
        raise ValueError("missing grid axes or cold observations") from error
