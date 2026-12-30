# SPDX-License-Identifier: GPL-2.0-only
"""Replay coupled control grids. Private banks never supply command addresses."""
import hashlib
import math
import struct
from typing import NamedTuple

from classic_table import Edit, _encode, _observe, _startup_hash


class Group(NamedTuple):
    """Controls with a joint response. A setter may republish other groups."""
    indices: tuple
    payload: tuple  # (row, offset, width) retained per joint position
    writes: tuple   # same format, widths 0, -1, ... denote successive sequence tags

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


# Helios republishes EQ and output in every edit. Only the changed group's
# payload comes from the new cell. The other bank must still match readback.
_HELIOS = ((13, 7, 0), (13, 8, 23), (13, 40, 0),
           (10, 7, -1), (10, 8, 1), (10, 9, 1), (10, 10, -1))
_HELIOS_READ = ((10, 7, 4), (13, 7, 16), (13, 23, 8), (13, 40, 1))
_AIR = ((13, 25, 5), (13, 35, 1))


def _pultec(indices, offset):
    payload = ((13, offset, 20),)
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
LAYOUTS = {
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
        self._next, self.values = layout.first, self.initial
        self._memory = {(r, o+i): word for call in startup if call[0] == "read"
                        for _, r, o, data_words in (call,) for i, word in enumerate(data_words)}
        self.observations = _observe(self._memory, layout.before)
        self._banks = {}
        self._pending = None
        self._retired = False
        for group in layout.groups:
            cell = group.cell()
            end = offset + self.size(group) * cell.size
            if end > len(data):
                raise ValueError("truncated grid")
            bank = tuple(cell.iter_unpack(data[offset:end]))
            cold = tuple(self._memory[a] for a in group.addresses())
            if (bank[self.index(group, self.initial)] != cold
                    or any((w & 0x7fffffff) >= 0x7f800000 for entry in bank for w in entry)):
                raise ValueError("nonfinite grid or wrong cold preset")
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
        words, advance = [], 0
        for row, offset, n in group.writes:
            if n <= 0:
                memory[row, offset] = self._next - n
                advance = max(advance, 3 * (1-n))
            data = tuple(memory[row, offset+j] for j in range(max(n, 1)))
            words.extend(_encode(row, offset, data))
        if self._next + advance >= 0x7f800000:
            raise RuntimeError("grid sequence exhausted")
        self._pending = Edit(target, tuple(words), self.observations, _observe(memory, post))
        self._proposed = memory, self._next + advance
        return self._pending

    def commit(self, edit, observed):
        if (edit is None or edit is not self._pending or type(observed) is not tuple
                or observed != edit.after or any(type(r) is not int or type(o) is not int
                    or any(type(w) is not int for w in words) for r, o, words in observed)):
            self._retired = True
            self._pending = None
            raise ValueError("unconfirmed grid edit, table retired")
        self._memory, self._next = self._proposed
        self.observations = _observe(self._memory, self.layout.before)
        self.values = edit.values
        self._pending = None


def load_table(raw_bytes, expected_sha256, *, key, startup):
    layout = LAYOUTS.get(key)
    if (layout is None or type(raw_bytes) is not bytes or hashlib.sha256(raw_bytes).hexdigest() != expected_sha256
            or not startup or startup[0][0] != "create" or startup[0][1]["render_id"] != layout.render_id
            or startup[0][1].get("input_pair") != [24, 32] or not raw_bytes.startswith(header(key, startup))):
        raise ValueError("unexpected grid or startup")
    try:
        return _Table(layout, startup, raw_bytes[_HEADER.size:])
    except (KeyError, struct.error) as error:
        raise ValueError("missing grid axes or cold observations") from error
