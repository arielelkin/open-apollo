# SPDX-License-Identifier: GPL-2.0-only
"""Digest-bound Teletronix coefficients for a verified mono or paired Virtual lease.

Private tables contain data words only. The command shapes and observation
windows are fixed here. A fresh table starts at the exact cold preset. The
owner verifies that preset on the device before offering any controls.
"""
import hashlib
import json
import struct

from legacy_1176_table import Edit


_MAGIC = b"OALA2V01"
_HEADER = struct.Struct("<8s8s32s5I")
_MAXIMA = {
    "la2a": (32768, 32768, 1, 0, 0),
    "gray": (32768, 32768, 1, 32768, 0),
    "silver": (32768, 32768, 1, 32768, 0),
    "la2": (32768, 32768, 32768, 0, 0),
}
STEREO = {"grayst": "gray", "silverst": "silver", "la2st": "la2", "la2ast": "la2a"}
# In order: WRITE payload spans excluding the enclosing sequence words,
# then the precise post-write SERVICE observations (offset, word count).
_PEAK = (((26, 1), (27, 1), (28, 1), (32, 1), (10, 16)),
         ((7, 1), (10, 16), (26, 3), (32, 1), (40, 1)))
_GAIN = (((31, 1),), ((7, 1), (31, 1), (40, 1)))
_MODE = (((29, 2),), ((7, 1), (29, 2), (40, 1)))
_EMPHASIS = (((33, 7),), ((7, 1), (33, 8)))
_LEGACY = (tuple((i, 1) for i in range(15, 19)), ((14, 6),))


def stereo_pair(calls, render_id):
    """Confirm a single wet stereo effect before START and on the live pair."""
    action, recipe = calls[0]
    pair = tuple(recipe["input_pair"])
    if (action != "create" or recipe["render_id"] != render_id or recipe["dsp"] != 1
            or recipe["stage"] is not True or recipe["chain"] is not True
            or pair not in ((24, 25), (26, 27))):
        raise ValueError("unexpected stereo route")
    if render_id == 2248:
        from desktop_classics import check_ampeg_startup

        check_ampeg_startup(calls, stereo=True)
    elif [call[0] for call in calls if call[0] != "read"] != ["create", "start"]:
        raise ValueError("unexpected stereo route")
    split = calls.index(["start"])
    for segment in (calls[1:split], calls[split+1:]):
        if any(["read", r, w, values] not in segment for r, w, values in (
                (0, 1, [2, 2]), (6, 1, [2, 2]), (1, 4, [0]), (6, 4, [4]),
                (0, 7, [2110]), (0, 9, [render_id]))):
            raise ValueError("unconfirmed stereo route")
    if ["read", 1, 1, [2, 2]] not in calls[1:split]:
        raise ValueError("unconfirmed stereo strip")
    return pair


def _layout(key):
    """Bank lengths and widths for the exact mapper data in controls.bin."""
    key = STEREO.get(key, key)
    if key == "la2a":
        return ((2 * 513, 2), (513, 1))  # Peak × mode, independent Gain
    if key not in _MAXIMA:
        raise ValueError("unsupported Teletronix class")
    return ((513, 20), (513, 1), (513, 7)) + (() if key == "la2" else ((2, 2),))


def _startup_hash(startup):
    raw = json.dumps(startup, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(raw).digest()


def _observe(memory, spans):
    return tuple((row, start, tuple(memory[row, start + i] for i in range(n)))
                 for row, start, n in spans)


def _encode(row, start, payload):
    return (0x00140003 + len(payload), (row << 24) | start, 0, *payload)


class _Table:
    def __init__(self, key, startup, initial, banks):
        title = STEREO.get(key, key)
        self._legacy = title == "la2a"
        render_id = 2075 if self._legacy else 2130
        if key in STEREO:
            stereo_pair(startup, render_id)
        elif startup[0][0] != "create" or startup[0][1]["render_id"] != render_id:
            raise ValueError("unexpected startup family")
        self._maxima = _MAXIMA[title]
        self._initial = self.values = initial
        if self.quantize(initial) != initial:
            raise ValueError("bad default positions")
        self._banks = banks
        self._pending = None
        self._retired = False
        self._next = 8 if self._legacy else 1
        self._memory = {(r, o + i): w for call in startup if call[0] == "read"
                        for _, r, o, words in (call,) for i, w in enumerate(words)}
        if self._legacy:
            self._spans = ((6, 14, 6), (9, 45, 1))
        else:
            tail = ((9, 23, 6), (9, 31, 10)) if title == "la2" else ((9, 23, 16), (9, 39, 2))
            self._spans = ((6, 65, 1), (7, 141, 1), (9, 7, 16), *tail)
            self._shapes = (_PEAK, _GAIN, _EMPHASIS) if title == "la2" else (_PEAK, _GAIN, _MODE, _EMPHASIS)
        self.observations = _observe(self._memory, self._spans)

    def quantize(self, values):
        if (type(values) is not tuple or len(values) != 5
                or any(type(x) is not int or not 0 <= x <= top for x, top in zip(values, self._maxima))):
            raise ValueError("expected five bounded Teletronix positions including zero padding")
        return tuple(x if top != 32768 else default if (x + 32) // 64 == (default + 32) // 64
                     else 64 * ((x + 32) // 64)
                     for x, default, top in zip(values, self._initial, self._maxima))

    def _coefficients(self, index, values):
        if self._legacy:
            peak, gain = self._banks
            return (*peak[513 * values[2] + (values[0] + 32) // 64],
                    *gain[(values[1] + 32) // 64], self._memory[6, 18])
        if self._maxima[index] == 1:
            return self._banks[3][values[index]]
        return self._banks[min(index, 2)][(values[index] + 32) // 64]

    def plan(self, requested):
        if self._retired or self._pending is not None:
            raise RuntimeError("retired or unconfirmed Teletronix table")
        target = self.quantize(requested)
        if target == self.values:
            return None
        changed = [i for i in range(5) if self.values[i] != target[i]]
        if len(changed) != 1:
            raise ValueError("exactly one control per setter call")
        if self._next >= 0x7f800000:
            raise RuntimeError("Teletronix sequence exhausted")
        index, = changed
        data = self._coefficients(index, target)
        row, first, last = (6, 14, 19) if self._legacy else (9, 7, 40)
        writes, reads = _LEGACY if self._legacy else self._shapes[index]
        words = list(_encode(row, first, (self._next,)))
        memory = self._memory.copy()
        memory[row, first] = memory[row, last] = self._next
        p = 0
        for offset, size in writes:
            words.extend(_encode(row, offset, data[p:p + size]))
            for i in range(size):
                memory[row, offset + i] = data[p + i]
            p += size
        words.extend(_encode(row, last, (self._next,)))
        after = _observe(memory, ((row, offset, n) for offset, n in reads))
        self._pending = Edit(target, tuple(words), self.observations, after)
        self._proposed = memory
        return self._pending

    def commit(self, edit, observed):
        if (edit is None or edit is not self._pending or type(observed) is not tuple
                or observed != edit.after or any(type(r) is not int or type(o) is not int
                    or any(type(w) is not int for w in words) for r, o, words in observed)):
            self._retired = True
            self._pending = None
            raise ValueError("unconfirmed Teletronix edit, table retired")
        self._memory = self._proposed
        self.observations = _observe(self._memory, self._spans)
        self.values = edit.values
        self._pending = None
        self._next += 3


def load_table(raw_bytes, expected_sha256, *, key, startup):
    layout = _layout(key)
    size = _HEADER.size + 4 * sum(n * width for n, width in layout)
    if (type(raw_bytes) is not bytes or len(raw_bytes) != size
            or hashlib.sha256(raw_bytes).hexdigest() != expected_sha256):
        raise ValueError("unexpected Teletronix table")
    magic, tag, digest, *initial = _HEADER.unpack_from(raw_bytes)
    if magic != _MAGIC or tag != key.encode().ljust(8, b"\0") or digest != _startup_hash(startup):
        raise ValueError("Teletronix class or startup mismatch")
    banks = []
    pos = _HEADER.size
    for n, width in layout:
        end = pos + 4 * n * width
        bank = tuple(struct.iter_unpack(f"<{width}I", raw_bytes[pos:end]))
        if any(w & 0x7f800000 == 0x7f800000 for cell in bank for w in cell):
            raise ValueError("nonfinite Teletronix data")
        banks.append(bank)
        pos = end
    return _Table(key, startup, tuple(initial), banks)
