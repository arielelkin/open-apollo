# SPDX-License-Identifier: GPL-2.0-only
"""Mono 88RS controls. Banks hold only native coefficients, never addresses."""
import hashlib
from math import prod
import struct

from classic_table import Edit, _encode, _observe, _startup_hash

_MAGIC = b"OA88RS02"
_HEADER = struct.Struct("<8s12s32s")
_IDS = {"neve88legacy": 2080, "neve88": 2190}
# The two titles share logical order but not ordinals, timing presets or circuits.
_SWITCHES = (4, 5, 8, 10, 12, 14, 16, 18, 20, 22, 24, 25, 26, 29, 30, 36, 37)
_ROUTES = (4, 5, 12, 24, 25)
_BANDS = ((28, 29, 30, 0), (31, 32, 1), (33, 34, 2), (35, 36, 37, 3))


def defaults(key):
    modern = key == "neve88"
    return ((16384,) * 4 + (0, 0, 2816, 32768, 0, 32768, 0, 0, 0, 0, 0, 264, 0,
            16416 if modern else 16194, 0, 16474 if modern else 15043) + (0,) * 7
            + (16384, 16384, 0, 0, 16384, 16384, 16384, 16384, 16384, 0, 0)
            + ((24479,) if modern else ()))


def maxima(key):
    return tuple(1 if i in _SWITCHES else 32768 for i in range(len(defaults(key))))


def strides(key):
    return tuple(1 if i in _SWITCHES else 256 if i < 4 else 4096 if i in (28, 31, 33, 35)
                 else 8192 if i in (32, 34) else 1024 if key == "neve88legacy" and i in (13, 27)
                 else 512 for i in range(len(defaults(key))))


def _position(value, stride):
    return (value + stride // 2) // stride


def grid(key):
    for initial, stride, top in zip(defaults(key), strides(key), maxima(key)):
        values = list(range(0, top + 1, stride))
        values[_position(initial, stride)] = initial
        yield tuple(values)


_LEGACY = tuple((6, o, n) for o, n in (
    (14, 16), (30, 16), (46, 16), (62, 14), (80, 8), (93, 1),
    (153, 1), (163, 3), (175, 4), (181, 1)))
# Repeated offsets and the original order of all six banks matter.
_SWITCH = (14, 27, 35, 75, 14, 43, 51, 75, 14, 59, 67, 75, 177,
           14, 22, 75, 93, 79, 80, 84, 85, 86, 87, 81, 82, 83, 88, 163,
           14, 23, 24, 25, 17, 18, 21, 26, 19, 16, 15, 20, 75)


def _runs(start, end, size):
    return tuple((21, o, min(size, end-o)) for o in range(start, end, size))


# The generic provider skips word zero of every private memory. Here row 22
# belongs to the effect. Check its EQ flag separately on bind and during edits.
_FLAG = (22, 0, 1)
_MODERN = ((17, 7, 12), (19, 7, 12), (19, 20, 9), (20, 7, 10),
           *_runs(7, 325, 16), (22, 21, 10), (22, 37, 1), (22, 45, 6), (22, 53, 1), _FLAG)
# Outer bands also write alternating single coefficients in a shared tail.
_OFFSETS = ((22, 138), (138, 164), (164, 190), (190, 304))


def _gain(key, index):
    if key == "neve88legacy":
        return ((6, 43 + index*8, 8),)
    spans = _runs(*_OFFSETS[index], 33)
    if index in (0, 3):
        spans += tuple((21, o, 1) for o in range(304 + index//3, 324, 2))
    return spans


def _refs(spans):
    return tuple((r, o+j) for r, o, count in spans for j in range(count))


def _layout(key):
    """Dependency axes and coefficient locations, all relative to Virtual 1.

    A multidimensional cell comes from one setter at the full combination,
    including disabled, Auto and both input polarity positions.
    """
    if key == "neve88legacy":
        def legacy(axes, *offsets):
            return axes, tuple((6, o) for o in offsets)

        yield legacy(_ROUTES, 19, 20, 22, 93)
        yield legacy((6,), 176, 177)
        yield legacy((7,), 25)
        yield legacy((8,), 21)
        yield legacy((9,), 26, 175)
        yield legacy((10,), 178)
        yield legacy((11,), 181)
        yield legacy((12, 26, 27, 13), 15)
        yield legacy((12, 14, 17), 17, 18)
        yield legacy((14, 16, 15), 23, 24)
        yield legacy((18,), 164, 165)
        yield legacy((19,), 153, *range(80, 88))
        yield legacy((20, 21), *range(35, 43))
        yield legacy((22, 23), *range(27, 35))
    else:
        yield _ROUTES, ((22, 0), (20, 14))
        yield (6,), ((22, 48), (22, 49))
        yield (7,), ((20, 12),)
        yield (8,), _refs(((19, 20, 8),))
        yield (9,), ((20, 13), (22, 47))
        yield (10,), ((22, 50),)
        yield (11,), ((22, 53),)
        yield (12, 13), ((20, 15),)
        yield (12, 14, 17), ((20, 8), (20, 9))
        yield (14, 16, 15), ((20, 10), (20, 11))
        yield (18,), ((22, 45), (22, 46))
        yield (19,), _refs(((22, 22, 8), (22, 37, 1)))
        yield (20, 21), _refs(((21, 8, 14),))
        yield (22, 23), _refs(((19, 8, 11),))
        yield (26,), ((17, 12),)
        yield (27,), ((17, 8),)
        yield (38,), ((17, 13),)
    for i, axes in enumerate(_BANDS):
        refs = _refs(_gain(key, i))
        if key == "neve88":
            # Share the fixed portion at each frequency/shape. Only the
            # following words also depend on gain. Replay checks every word.
            gains = ((31, 32, 33, 34, 35, 304, 306),
                     (141, 142, 143, 146, 155, 156, 157, 158, 159, 160),
                     (167, 168, 169, 172, 181, 182, 183, 184, 185, 186),
                     (199, 200, 201, 202, 305, 307))[i]
            yield axes[:-1], tuple(ref for ref in refs if ref[1] not in gains)
            refs = tuple(ref for ref in refs if ref[1] in gains)
        yield axes, refs


def _read_spans(refs):
    spans = []
    for r, o in sorted(set(refs)):
        if spans and spans[-1][0] == r and spans[-1][1] + spans[-1][2] == o and spans[-1][2] < 16:
            spans[-1][2] += 1
        else:
            spans.append([r, o, 1])
    return tuple(map(tuple, spans))


def _band(index):
    return next((i for i, controls in enumerate(_BANDS) if index in controls), None)


def _legacy(memory, previous, index, sequence):
    band = _band(index)
    if band is not None:
        offsets = _SWITCH[4:8] if band < 2 else _SWITCH[8:12]
    elif index == 4:
        offsets = _SWITCH
    elif index in (20, 21, 22, 23):
        offsets = _SWITCH[:4]
    else:
        route, output = _SWITCH[12:27], _SWITCH[27:]
        offsets = {
            6: route + (176,), 9: output + route + (175,), 10: (178,), 11: (181,),
            18: (164, 165), 19: route + (153,),
        }.get(index, route + output if index in _ROUTES else output)
    writes = []
    banks = 0
    for o in offsets:
        if o in (14, 79):
            banks += 1
        if o in (14, 75, 79, 88):
            memory[6, o] = sequence + banks - 1
        count = 8 if o in (27, 35, 43, 51, 59, 67) else 1
        writes.append((6, o, tuple(memory[6, o+j] for j in range(count))))
    # The mapper excludes the second pair of dynamic markers on Legacy.
    refs = ((r, o+j) for r, o, words in writes if o not in (79, 88) for j in range(len(words)))
    return writes, _read_spans(refs), 3 * banks


def _modern(memory, previous, index, sequence):
    spans = []
    banks = 0

    def bank(row, start, last, data):
        nonlocal banks
        memory[row, start] = memory[row, last] = sequence + banks
        spans.extend(((row, start, 1), *data, (row, last, 1)))
        banks += 1

    band = _band(index)
    if band is not None:
        bank(21, 7, 324, _gain("neve88", band))
    elif index == 6:
        # Expander / hysteresis latch changes before the continuous value.
        pair = ((22, 48, 1), (22, 49, 1))
        writes = [(22, 48, (previous[22, 48],)), *_observe(memory, pair[1:] + pair)]
        return writes, ((22, 48, 2),), 0
    elif index == 19:
        # The setter emits two whole banks. The first uses the old scalar,
        # both use the new Auto coefficients and distinct sequence tags.
        writes = []
        for n in range(2):
            memory[22, 21] = memory[22, 30] = sequence + n
            writes.append((22, 37, ((memory if n else previous)[22, 37],)))
            writes.extend(_observe(memory, ((22, 21, 10),)))
        return writes, ((22, 21, 10), (22, 37, 1)), 6
    elif index in (8, 22, 23):
        bank(19, 7, 28, ((19, 20, 8) if index == 8 else (19, 8, 11),))
    elif index in (20, 21):
        bank(21, 7, 324, ((21, 8, 14),))
    elif index in (10, 11, 18):
        spans.extend({10: ((22, 50, 1),), 11: ((22, 53, 1),), 18: ((22, 45, 1), (22, 46, 1))}[index])
    else:
        if index in _ROUTES:
            spans.append(_FLAG)
        if index in _ROUTES or index in (26, 27, 38):
            bank(17, 7, 18, ((17, 8, 10),))
        if index == 9:
            spans.append((22, 47, 1))
        if index not in (26, 27, 38):
            bank(20, 7, 16, ((20, 8, 8),))
    return _observe(memory, spans), _read_spans(_refs(spans)), 3 * banks


def _index(axes, sizes, positions):
    value = 0
    for i in axes:
        value = value * sizes[i] + positions[i]
    return value


class _Table:
    def __init__(self, key, startup, raw):
        self._key = key
        self._delta = 0
        self.values = defaults(key)
        self._pending = None
        self._retired = False
        self._grid = tuple(grid(key))
        self._strides = strides(key)
        self._sizes = tuple(map(len, self._grid))
        self._memory = {(r, o+i): word for call in startup if call[0] == "read"
                        for _, r, o, data in (call,) for i, word in enumerate(data)}
        if key == "neve88legacy":
            self._spans, self._next = _LEGACY, 130
        else:
            # Native Power On runs once after Resume at 63.
            self._spans, self._next = _MODERN, 64
            self._memory[22, 0] = 32
        self.observations = self._reads(self._memory, self._spans)
        self._banks = []
        cursor = _HEADER.size
        for axes, refs in _layout(key):
            cell = struct.Struct(f"<{len(refs)}I")
            end = cursor + prod(self._sizes[i] for i in axes) * cell.size
            if end > len(raw):
                raise ValueError("incomplete 88RS coefficients")
            bank = memoryview(raw)[cursor:end]
            # Reject non-finite coefficients even during offline compilation,
            # before the generated bank has a trusted provisioning digest.
            if any((word & 0x7fffffff) >= 0x7f800000 and
                   not (word == 0xffffffff and ref in ((6, 177), (22, 49)))
                   for values in cell.iter_unpack(bank) for ref, word in zip(refs, values)):
                raise ValueError("invalid 88RS coefficients")
            self._banks.append((axes, refs, cell, bank))
            cursor = end
        if cursor != len(raw):
            raise ValueError("trailing 88RS coefficients")
        cold = self._memory.copy()
        self._resolve(cold, self.values)
        if cold != self._memory:
            raise ValueError("88RS neutral coefficients differ from startup")

    def _reads(self, memory, spans):
        return tuple((r + self._delta, o, data) for r, o, data in _observe(memory, spans))

    def _positions(self, values):
        return tuple(_position(x, step) for x, step in zip(values, self._strides))

    def _resolve(self, memory, target):
        positions = self._positions(target)
        for axes, refs, cell, bank in self._banks:
            idx = _index(axes, self._sizes, positions)
            memory.update(zip(refs, cell.unpack_from(bank, idx * cell.size)))

    def quantize(self, values):
        if (type(values) is not tuple or len(values) != len(self.values)
                or any(type(x) is not int or not 0 <= x <= top for x, top in zip(values, maxima(self._key)))):
            raise ValueError("invalid 88RS positions")
        return tuple(g[p] for g, p in zip(self._grid, self._positions(values)))

    def plan(self, requested):
        if self._retired or self._pending is not None:
            raise RuntimeError("retired or unconfirmed 88RS table")
        target = self.quantize(requested)
        if target == self.values:
            return None
        changed = [i for i, value in enumerate(target) if self.values[i] != value]
        if len(changed) != 1:
            raise ValueError("exactly one 88RS control per setter call")
        index, = changed
        memory = self._memory.copy()
        self._resolve(memory, target)
        shape = _legacy if self._key == "neve88legacy" else _modern
        writes, post, advance = shape(memory, self._memory, index, self._next)
        if self._next + advance >= 0x7f800000:
            raise RuntimeError("88RS sequence exhausted")
        words = tuple(w for r, o, data in writes for w in _encode(r + self._delta, o, data))
        self._pending = Edit(target, words, self.observations, self._reads(memory, post))
        self._proposed = memory, self._next + advance
        return self._pending

    def cancel_unpublished(self, edit):
        if self._delta != 4 or self._retired or edit is None or self._pending is not edit:
            self._pending = None
            self._retired = True
            raise ValueError("unexpected unpublished 88RS input edit")
        self._pending = self._proposed = None

    def commit(self, edit, observed):
        if (edit is None or edit is not self._pending or type(observed) is not tuple
                or observed != edit.after or any(type(r) is not int or type(o) is not int
                    or any(type(w) is not int for w in words) for r, o, words in observed)):
            self._retired = True
            self._pending = None
            raise ValueError("unconfirmed 88RS edit, table retired")
        self._memory, self._next = self._proposed
        self.values = edit.values
        self.observations = self._reads(self._memory, self._spans)
        self._pending = None


def load_table(raw_bytes, expected_sha256, *, key, startup):
    if (key not in _IDS or type(raw_bytes) is not bytes or len(raw_bytes) < _HEADER.size
            or hashlib.sha256(raw_bytes).hexdigest() != expected_sha256
            or _HEADER.unpack_from(raw_bytes) != (_MAGIC, key.encode().ljust(12, b"\0"), _startup_hash(startup))
            or not startup or startup[0][0] != "create" or startup[0][1]["render_id"] != _IDS[key]
            or startup[0][1].get("input_pair", [24, 32]) != [24, 32]):
        raise ValueError("unexpected 88RS table or startup")
    try:
        return _Table(key, startup, raw_bytes)
    except KeyError as error:
        raise ValueError("incomplete 88RS startup observations") from error


def _effect_blocks(words, base):
    """Compare every initializer in order, preserving repeated addresses and masks."""
    cursor = 0
    effect = []
    while cursor < len(words):
        length = words[cursor] & 0xffff
        if words[cursor] >> 16 != 0x14 or not 4 <= length <= len(words)-cursor:
            raise ValueError("invalid 88RS initializer")
        row, offset = divmod(words[cursor+1], 1 << 24)
        if row >= base:
            effect.append((row-base, offset, *words[cursor+2:cursor+length]))
        cursor += length
    return effect


def _check_input(key, startup, physical):
    """Both transcripts are independently pinned by the owner before binding."""
    action, recipe = physical[0]
    source = startup[0][1]
    if (action != "create" or recipe["render_id"] != _IDS[key]
            or tuple(recipe["input_pair"]) not in ((0, 32), (1, 32))
            or recipe["stage"] is not True or recipe["chain"] is not True or recipe["dsp"] != 1
            or recipe.get("unison") or recipe["resources"] != source["resources"]
            or recipe["scratch"] != source["scratch"]
            or [call[0] for call in physical if call[0] != "read"] != ["create", "start"]):
        raise ValueError("unexpected 88RS mono input route")
    original = _effect_blocks(source["commands"], 6)
    moved = _effect_blocks(recipe["commands"], 10)
    if (not original or not moved or original[-1] != (0, 1, 2, 1, 1, 4)
            or moved[-1] not in ((0, 1, 2, 1, 1, 0), (0, 1, 2, 1, 1, 4))
            or moved[:-1] != original[:-1]):
        raise ValueError("88RS input initializer differs")
    tap = moved[-1][-1]
    split = physical.index(["start"])
    delay = 145 if key == "neve88" and tap == 4 else 200
    if ["read", 1, 16, [delay]] not in physical[1:split]:
        raise ValueError("unexpected 88RS input delay")
    for segment in (physical[1:split], physical[split+1:]):
        if any(["read", r, o, data] not in segment for r, o, data in (
                (0, 7, [2118]), (0, 9, [_IDS[key]]), (1, 4, [4-tap]),
                (10, 1, [1, 1]), (10, 4, [tap]))):
            raise ValueError("unconfirmed 88RS input taps or carrier")
    expected = [(r+4, o, data) for call in startup if call[0] == "read"
                for _, r, o, data in (call,) if r >= 6 and (r, o) != (6, 4)]
    actual = [(r, o, data) for call in physical if call[0] == "read"
              for _, r, o, data in (call,) if r >= 10 and (r, o) != (10, 4)]
    if actual != expected:
        raise ValueError("relocated 88RS startup observations differ")


def load_input_table(raw_bytes, expected_sha256, *, key, startup, physical):
    """Reuse the pinned Virtual bank for a fresh ordinary Mic strip REC or MON lease."""
    table = load_table(raw_bytes, expected_sha256, key=key, startup=startup)
    try:
        _check_input(key, startup, physical)
    except (IndexError, KeyError, TypeError) as error:
        raise ValueError("incomplete 88RS input startup") from error
    table._delta = 4
    table.observations = table._reads(table._memory, table._spans)
    return table
