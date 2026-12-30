# SPDX-License-Identifier: GPL-2.0-only
"""Exact coupled EQP-1A Legacy edits for a confirmed Virtual preset.

LF Boost, Low Freq and HF Boost each affect all sixteen coefficients.
Never splice individual responses or interpolate between captured cells.
"""
import hashlib
import struct

from classic_table import Edit, _encode, _observe, _startup_hash


_MAGIC = b"OAEQPV01"
_HEADER = struct.Struct("<8s32s")
_CELL = struct.Struct("<16I")
_COUNT = 33 * 4 * 33
_INITIAL = (0, 3, 0, 0, 0)
_SPANS = ((10, 7, 4), (13, 7, 16), (13, 23, 2), (13, 32, 1))


def quantize(values):
    if (type(values) is not tuple or len(values) != 5
            or any(type(x) is not int or not 0 <= x <= top
                   for x, top in zip(values, (32768, 3, 32768, 0, 0)))):
        raise ValueError("expected bounded EQP positions and two zeros")
    low, freq, high, _, _ = values
    return (1024 * ((low + 512) // 1024), freq, 1024 * ((high + 512) // 1024), 0, 0)


def _index(values):
    low, freq, high, _, _ = values
    return (freq * 33 + low // 1024) * 33 + high // 1024


def _response(seq, cell):
    return ((13, 7, (seq, 0, *cell[:14])), (13, 23, cell[14:]), (13, 32, (seq,)))


class _Table:
    quantize = staticmethod(quantize)

    def __init__(self, startup, cells):
        self._cells = cells
        self.values = _INITIAL
        self._pending = None
        self._retired = False
        self._next = 14
        memory = {(r, o + i): w for call in startup if call[0] == "read"
                  for _, r, o, words in (call,) for i, w in enumerate(words)}
        self.observations = _observe(memory, _SPANS)
        if self.observations[1:] != _response(12, cells[_index(_INITIAL)]):
            raise ValueError("EQP default differs from cold response")

    def plan(self, requested):
        if self._retired or self._pending is not None:
            raise RuntimeError("retired or unconfirmed EQP table")
        target = quantize(requested)
        if target == self.values:
            return None
        if sum(a != b for a, b in zip(self.values, target)) != 1:
            raise ValueError("exactly one EQP control per setter call")
        if self._next >= 0x7f800000:
            raise RuntimeError("EQP sequence exhausted")
        seq, cell = self._next, self._cells[_index(target)]
        words = (*_encode(13, 7, (seq,)), *_encode(13, 8, (0, *cell)), *_encode(13, 32, (seq,)))
        self._pending = Edit(target, words, self.observations, _response(seq, cell))
        return self._pending

    def commit(self, edit, observed):
        if (edit is None or edit is not self._pending or type(observed) is not tuple
                or observed != edit.after or any(type(r) is not int or type(o) is not int
                    or any(type(w) is not int for w in words) for r, o, words in observed)):
            self._retired = True
            self._pending = None
            raise ValueError("unconfirmed EQP edit, table retired")
        self.observations = (self.observations[0], *edit.after)
        self.values = edit.values
        self._pending = None
        self._next += 3


def stereo_pair(calls):
    action, recipe = calls[0]
    pair = tuple(recipe["input_pair"])
    if (action != "create" or recipe["render_id"] != 2067 or recipe["dsp"] != 1
            or recipe["stage"] is not True or recipe["chain"] is not True
            or pair not in ((24, 25), (26, 27))
            or [call[0] for call in calls if call[0] != "read"] != ["create", "start"]):
        raise ValueError("unexpected EQP stereo route")
    split = calls.index(["start"])
    for segment in (calls[1:split], calls[split+1:]):
        if any(["read", r, w, values] not in segment for r, w, values in (
                (0, 1, [2, 2]), (6, 1, [2, 2]), (1, 4, [0]), (6, 4, [4]),
                (0, 7, [2110]), (0, 9, [2067]))):
            raise ValueError("unconfirmed EQP stereo route")
    if ["read", 1, 1, [2, 2]] not in calls[1:split]:
        raise ValueError("unconfirmed EQP stereo strip")
    return pair


def load_table(raw_bytes, expected_sha256, *, key, startup):
    if (key not in ("eqp", "eqpst") or type(raw_bytes) is not bytes
            or len(raw_bytes) != _HEADER.size + _COUNT * _CELL.size
            or hashlib.sha256(raw_bytes).hexdigest() != expected_sha256
            or _HEADER.unpack_from(raw_bytes) != (_MAGIC, _startup_hash(startup))
            or startup[0][0] != "create" or startup[0][1]["render_id"] != 2067):
        raise ValueError("unexpected EQP table or startup")
    if key == "eqpst":
        stereo_pair(startup)
    elif startup[0][1].get("input_pair", [24, 32]) != [24, 32]:
        raise ValueError("unexpected mono EQP route")
    cells = tuple(_CELL.iter_unpack(raw_bytes[_HEADER.size:]))
    if any(w & 0x7f800000 == 0x7f800000 for cell in cells for w in cell):
        raise ValueError("nonfinite EQP data")
    return _Table(startup, cells)
