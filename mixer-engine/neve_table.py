# SPDX-License-Identifier: GPL-2.0-only
"""Mono 88RS EQ. Tables hold gain coefficients only, never command addresses."""
import hashlib
import struct

from classic_table import Edit, _encode, _observe, _startup_hash


_MAGIC = b"OA88RS01"
_HEADER = struct.Struct("<8s12s32s")
_IDS = {"neve88legacy": 2080, "neve88": 2190}
# Absolute IEEE-754 limits from the same four gain shapes checked in
# ua_mkii_classic.h. NaN and infinity are above every allowed bound.
_LIMITS = {"neve88legacy": (0x40000000, 0x40000000, 0x40a00000, 0x40a00000),
           "neve88": (0x4a000000, 0x44800000, 0x44800000, 0x4d000000)}
_INITIAL = (16384, 16384, 16384, 16384, 0)
_MAXIMA = (32768, 32768, 32768, 32768, 1)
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


def _widths(key):
    return tuple(sum(n for _, _, n in _gain(key, i)) for i in range(4))


def quantize(values):
    if (type(values) is not tuple or len(values) != 5
            or any(type(x) is not int or not 0 <= x <= top for x, top in zip(values, _MAXIMA))):
        raise ValueError("expected four 88RS gains and EQ Enable")
    return tuple(256 * ((x + 128) // 256) for x in values[:4]) + values[4:]


def _legacy(memory, index, enabled, sequence):
    if index == 4:
        memory[6, 20] = enabled * 0x3f800000
        offsets = _SWITCH
        post = _LEGACY[:6] + ((6, 163, 1), (6, 177, 1))
    else:
        pair = 43 if index < 2 else 59
        offsets = (14, pair, pair + 8, 75)
        post = ((6, 14, 1), (6, pair, 16), (6, 75, 1))
    writes = []
    banks = 0
    for o in offsets:
        if o in (14, 79):
            banks += 1
        if o in (14, 75, 79, 88):
            memory[6, o] = sequence + banks - 1
        # Snapshot each paired marker before the next bank reuses it.
        count = 8 if o in (27, 35, 43, 51, 59, 67) else 1
        writes.append((6, o, tuple(memory[6, o+j] for j in range(count))))
    return writes, post, 3 * banks


def _modern(memory, index, enabled, sequence):
    if index == 4:
        memory[22, 0] = 32 + enabled
        spans = [_FLAG]
        for row, last, seq in ((17, 18, sequence), (20, 16, sequence + 1)):
            memory[row, 7] = memory[row, last] = seq
            spans.extend(((row, 7, 1), (row, 8, last-8), (row, last, 1)))
        return _observe(memory, spans), ((17, 7, 12), (20, 7, 10), _FLAG), 6
    memory[21, 7] = memory[21, 324] = sequence
    spans = ((21, 7, 1), *_gain("neve88", index), (21, 324, 1))
    post = ((21, 7, 1), *_runs(*_OFFSETS[index], 16))
    if index == 0:
        post += tuple((21, o, 1) for o in range(304, 324, 2))
    if index == 3:
        # Last odd coefficient and end marker form a single read.
        post += tuple((21, o, 1) for o in range(305, 323, 2)) + ((21, 323, 2),)
    else:
        post += ((21, 324, 1),)
    return _observe(memory, spans), post, 3


class _Table:
    quantize = staticmethod(quantize)

    def __init__(self, key, startup, banks):
        self._key, self._banks = key, banks
        self._delta = 0
        self.values = _INITIAL
        self._pending = None
        self._retired = False
        self._memory = {(r, o+i): word for call in startup if call[0] == "read"
                        for _, r, o, data in (call,) for i, word in enumerate(data)}
        if key == "neve88legacy":
            self._spans, self._next = _LEGACY, 130
        else:
            # The mapper applies native Power On once after Resume, at 63.
            self._spans, self._next = _MODERN, 64
            self._memory[22, 0] = 32
        self.observations = self._reads(self._memory, self._spans)
        for i, bank in enumerate(banks):
            cold = tuple(w for _, _, data in _observe(self._memory, _gain(key, i)) for w in data)
            if bank[64] != cold:
                raise ValueError("88RS neutral coefficients differ from startup")

    def _reads(self, memory, spans):
        return tuple((r + self._delta, o, data) for r, o, data in _observe(memory, spans))

    def plan(self, requested):
        if self._retired or self._pending is not None:
            raise RuntimeError("retired or unconfirmed 88RS table")
        target = quantize(requested)
        if target == self.values:
            return None
        changed = [i for i in range(5) if self.values[i] != target[i]]
        if len(changed) != 1:
            raise ValueError("exactly one 88RS control per setter call")
        index, = changed
        memory = self._memory.copy()
        if index < 4:
            cell = iter(self._banks[index][target[index] // 256])
            for row, offset, count in _gain(self._key, index):
                for j in range(count):
                    memory[row, offset+j] = next(cell)
        shape = _legacy if self._key == "neve88legacy" else _modern
        writes, post, advance = shape(memory, index, target[4], self._next)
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
    if (key not in _IDS or type(raw_bytes) is not bytes
            or len(raw_bytes) != _HEADER.size + 129 * 4 * sum(_widths(key))
            or hashlib.sha256(raw_bytes).hexdigest() != expected_sha256
            or _HEADER.unpack_from(raw_bytes) != (_MAGIC, key.encode().ljust(12, b"\0"), _startup_hash(startup))
            or not startup or startup[0][0] != "create" or startup[0][1]["render_id"] != _IDS[key]
            or startup[0][1].get("input_pair", [24, 32]) != [24, 32]):
        raise ValueError("unexpected 88RS table or startup")
    banks = []
    offset = _HEADER.size
    for width, limit in zip(_widths(key), _LIMITS[key]):
        cell = struct.Struct(f"<{width}I")
        end = offset + 129 * cell.size
        bank = tuple(cell.iter_unpack(raw_bytes[offset:end]))
        if (any((w & 0x7fffffff) > limit for data in bank for w in data)
                or (key == "neve88legacy" and any(data[0] for data in bank))):
            raise ValueError("invalid 88RS coefficients")
        banks.append(bank)
        offset = end
    try:
        return _Table(key, startup, banks)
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
