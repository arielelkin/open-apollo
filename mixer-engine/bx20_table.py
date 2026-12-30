# SPDX-License-Identifier: GPL-2.0-only
"""BX 20 mono and paired Virtual data and two-step dry / wet calibration transitions.

Only private data from the pinned offline mapper fills the fixed payloads.
The owner must confirm both calibration transitions on this same lease.
"""
import hashlib
import struct

from classic_table import Edit, _encode, _observe, _startup_hash


_MAGIC = b"OABX20V1"
_STEREO_MAGIC = b"OABX20S1"
_HEADER = struct.Struct("<8s32s")
_LAYOUT = ((4, 4), (2, 1), (33, 1), (33, 1), (33 * 33, 17), (513, 2), (513, 2))
_INITIAL = (0, 16384, 16384, 0, 16384)
# Re-read the same ranges as the mapped controller. Low Cut and Predelay
# have their own immediate confirmations. The sequence at row 33 offset 1
# is a write marker, outside the mapper's stable observation set.
_SPANS = ((6, 87, 2), (33, 4, 2), (33, 7, 1), (33, 9, 16), (33, 25, 16),
          (33, 41, 5), (33, 633954, 1))


def quantize(values):
    if (type(values) is not tuple or len(values) != 5
            or any(type(x) is not int or not 0 <= x <= top
                   for x, top in zip(values, (1, 32768, 32768, 32768, 32768)))):
        raise ValueError("expected five bounded BX 20 positions")
    return tuple(step * ((x + step // 2) // step)
                 for x, step in zip(values, (1, 1024, 1024, 64, 64)))


class _Table:
    quantize = staticmethod(quantize)

    def __init__(self, startup, banks, *, stereo):
        if startup[0][0] != "create" or startup[0][1]["render_id"] != 2181:
            raise ValueError("wrong BX 20 startup family")
        self._banks = banks
        self.values = _INITIAL
        self._sequence = 26 if stereo else 23
        self._phase = 0
        self._retired = False
        self._pending = None
        self._memory = {(r, o + i): w for call in startup if call[0] == "read"
                        for _, r, o, words in (call,) for i, w in enumerate(words)}
        self.observations = _observe(self._memory, _SPANS)

    def _available(self):
        if self._retired or self._pending is not None:
            raise RuntimeError("retired or unconfirmed BX 20 table")

    def _prepare(self, values, blocks, reads, sequence=False):
        self._available()
        if sequence and self._sequence >= 0x7f800000:
            raise RuntimeError("BX 20 sequence exhausted")
        words = []
        memory = self._memory.copy()
        for row, offset, data in blocks:
            words.extend(_encode(row, offset, data))
            memory.update(((row, offset + i), w) for i, w in enumerate(data))
        self._pending = Edit(values, tuple(words), self.observations, _observe(memory, reads))
        self._proposed = memory
        self._advance = sequence
        return self._pending

    def calibration(self, *, wet):
        """Yield one transaction at a time. Commit each confirmed readback to proceed."""
        first = 2 if wet else 0
        if type(wet) is not bool or self._phase != first:
            raise RuntimeError("unexpected BX 20 calibration phase")
        for phase in (first, first + 1):
            if self._phase != phase:
                raise RuntimeError("unconfirmed BX 20 transition")
            seq = (self._sequence,)
            mix = self._banks[0][phase]
            blocks = [(33, 1, seq), (33, 9, seq)]
            blocks.extend((33, offset, (w,)) for offset, w in zip((18, 20, 19, 21), mix))
            blocks.extend(((33, 26, seq), (33, 633954, seq)))
            reads = ((33, 9, 1), (33, 18, 4), (33, 26, 1), (33, 633954, 1))
            yield self._prepare(self.values, blocks, reads, sequence=True)
            if self._phase != phase + 1:
                raise RuntimeError("unconfirmed BX 20 transition")

    def plan(self, requested):
        self._available()
        if self._phase != 4:
            raise RuntimeError("BX 20 calibration incomplete")
        target = quantize(requested)
        if target == self.values:
            return None
        changed = [i for i in range(5) if self.values[i] != target[i]]
        if len(changed) != 1:
            raise ValueError("exactly one control per setter call")
        index, = changed
        if index == 0:
            return self._prepare(target, [(33, 6, self._banks[1][target[0]])], ((33, 6, 1),))
        if index in (1, 2):
            seq = (self._sequence,)
            offset = 86 + index
            tone = self._banks[index + 1][target[index] // 1024]
            joint = self._banks[4][33 * (target[1] // 1024) + target[2] // 1024]
            blocks = ((6, offset, tone), (33, 1, seq), (33, 27, seq), (33, 28, joint),
                      (33, 45, seq), (33, 633954, seq))
            reads = ((6, offset, 1), (33, 27, 16), (33, 43, 3), (33, 633954, 1))
            return self._prepare(target, blocks, reads, sequence=True)
        a, b = self._banks[index + 2][target[index] // 64]
        if index == 3:
            return self._prepare(target, [(19, 2, (a,)), (20, 2, (b,))], ((19, 2, 1), (20, 2, 1)))
        return self._prepare(target, [(33, 4, (a,)), (33, 5, (b,))], ((33, 4, 2),))

    def commit(self, edit, observed):
        if (edit is None or edit is not self._pending or type(observed) is not tuple
                or observed != edit.after or any(type(r) is not int or type(o) is not int
                    or any(type(w) is not int for w in words) for r, o, words in observed)):
            self._retired = True
            self._pending = None
            raise ValueError("unconfirmed BX 20 edit, table retired")
        self._memory = self._proposed
        self.observations = _observe(self._memory, _SPANS)
        self.values = edit.values
        self._pending = None
        if self._phase < 4:
            self._phase += 1
        if self._advance:
            self._sequence += 3


def stereo_pair(startup):
    """Require the mapped Stereo setter and its full post-START confirmation."""
    action, recipe = startup[0]
    pair = tuple(recipe["input_pair"])
    if (action != "create" or recipe["render_id"] != 2181 or recipe["dsp"] != 1
            or recipe["stage"] is not True or recipe["chain"] is not True
            or pair not in ((24, 25), (26, 27))):
        raise ValueError("unexpected BX 20 stereo route")
    marker = 23
    identity = [0x3f800000, 0, 0, 0x3f800000]
    values = [marker, marker, *identity, marker, marker]
    offsets = (1, 9, 10, 11, 12, 13, 26, 633954)
    edit = [w for offset, value in zip(offsets, values) for w in _encode(33, offset, (value,))]
    if ([call[0] for call in startup if call[0] != "read"] != ["create", "start", "write"]
            or startup[-4:] != [["write", edit], ["read", 33, 9, [marker, *identity]],
                                ["read", 33, 26, [marker]], ["read", 33, 633954, [marker]]]):
        raise ValueError("unconfirmed BX 20 stereo input")
    return pair


def load_table(raw_bytes, expected_sha256, *, key, startup):
    size = _HEADER.size + 4 * sum(n * width for n, width in _LAYOUT)
    stereo = key == "bx20st"
    magic = _STEREO_MAGIC if stereo else _MAGIC
    if (key not in ("bx20", "bx20st") or type(raw_bytes) is not bytes or len(raw_bytes) != size
            or hashlib.sha256(raw_bytes).hexdigest() != expected_sha256
            or _HEADER.unpack_from(raw_bytes) != (magic, _startup_hash(startup))):
        raise ValueError("unexpected BX 20 table or startup")
    banks = []
    pos = _HEADER.size
    for n, width in _LAYOUT:
        end = pos + 4 * n * width
        bank = tuple(struct.iter_unpack(f"<{width}I", raw_bytes[pos:end]))
        if any(w & 0x7f800000 == 0x7f800000 for cell in bank for w in cell):
            raise ValueError("nonfinite BX 20 data")
        banks.append(bank)
        pos = end
    if stereo:
        stereo_pair(startup)
    return _Table(startup, banks, stereo=stereo)
