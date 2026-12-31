# SPDX-License-Identifier: GPL-2.0-only
"""Digest-bound FET coefficients for a verified mono or paired Virtual lease.

Each setter snaps to a captured grid point, keeping the exact factory value
in its nearest cell. The owner checks edit.before and submits edit.words as
one ordered batch, then commits only the observed edit.after spans.
"""
import hashlib
import struct

from classic_table import _encode, _observe, _startup_hash, stereo_pair
from legacy_1176_table import Edit


STEREO = {"1176sest": "1176se", "revast": "reva", "aest": "ae"}
_MAGIC = b"OAFETV01"
_HEADER = struct.Struct("<8s8s32s5I")
_STEPS = {"1176se": (64, 64, 64, 64, 1),
          "reva": (1024, 1024, 8192, 8192, 1),
          "reve": (1024, 1024, 8192, 8192, 1),
          "ae": (1024, 1024, 8192, 8192, 1)}
_SE_SPANS = ((6, 12, 4), (6, 17, 1), (6, 20, 16), (6, 36, 11), (6, 50, 3), (6, 54, 2))
_SE_GAIN = (54, 55, 52, 12, 13, 14, 15, 17)

# Original Rev E setup, resume and every setter supply 64 frames and 1/64.
# The Twin's 48 kHz low-latency synchronous strip uses a 32-frame block
# (driver/ua_strips.c). Only the running DSP can select that second pair.
REVE_SETUP = (64, 0x3c800000)
REVE_SYNCH = (32, 0x3d000000)


def _modern_spans(key):
    # Rev E observes two additional words at 6:160..161 on every edit.
    return (
        (6, 51, 1), (6, 59, 16), (6, 75, 16), (6, 91, 16), (6, 107, 16),
        (6, 123, 9), (6, 133, 1), (6, 138, 1), (6, 143, 6),
        (6, 153, 9 if key == "reve" else 7),
        (6, 163, 1), (6, 170, 3), (9, 3, 2),
    )


# Each modern edit writes this complete frame once or twice. Words 9:0..2
# are emitted but absent from the mapper readback for all three variants.
_MODERN_FRAME = (
    *((6, o, 1) for o in (59, 138, 69, 70, 73, 74, 75, 76, 77, 78, 143, 144, 145, 146,
                         160, 161, 147, 148, 153, 154, 155, 156, 157, 79, 80, 81, 71, 72)),
    (9, 0, 5), (6, 82, 30), (6, 112, 18),
    *((6, o, 1) for o in (60, 130, 131, 51, 62, 63, 64, 65, 66, 170, 171, 158, 159,
                         67, 68, 163, 172, 61, 133)),
)
# For each of 11 ratios and 5 × 5 Attack/Release positions, store one
# common body and independent 33-cell Input and Output banks. The remaining
# coefficient depends jointly on Input and Output, independent of timing.
_INPUT = ((6, 60), (6, 130), (6, 172))
_OUTPUT = ((6, 131), (6, 158), (6, 159))
_PAIR = ((6, 171),)
_TIMING = tuple((r, o+j) for r, o, n in _MODERN_FRAME for j in range(n)
                if (r, o+j) not in (*_INPUT, *_OUTPUT, *_PAIR, (6, 59), (6, 133)))


def _layout(key):
    if key == "1176se":
        # Independent Input, Output, ratio-dependent Attack and Release, Ratio.
        return ((513, 1), (513, 1), (5 * 513, 1), (5 * 513, 1), (5, 25))
    if key in ("reva", "ae", "reve"):
        return ((275, len(_TIMING)), (275 * 33, 3), (275 * 33, 3), (33 * 33, 1))
    raise ValueError("unsupported FET class")


def _cell(value, step=64):
    return (value + step // 2) // step


def _position(value, default, step):
    cell = _cell(value, step)
    return default if cell == _cell(default, step) else cell * step


def _modern_cells(values):
    x, y, a, r, ratio = values
    x, y = _cell(x, 1024), _cell(y, 1024)
    timing = 25 * ratio + 5 * _cell(a, 8192) + _cell(r, 8192)
    return ((timing, _TIMING), (timing * 33 + x, _INPUT),
            (timing * 33 + y, _OUTPUT), (33 * x + y, _PAIR))


def _modern_words(banks, index, values, memory, sequence):
    for bank, (cell, offsets) in zip(banks, _modern_cells(values)):
        memory.update(zip(offsets, bank[cell]))
    frames = 2 if index in (2, 3) else 1
    words = []
    for frame in range(frames):
        memory[6, 59] = memory[6, 133] = sequence + frame
        for row, offset, payload in _observe(memory, _MODERN_FRAME):
            words.extend(_encode(row, offset, payload))
    return tuple(words), frames


class _Table:
    def __init__(self, key, startup, initial, banks):
        self._steps = _STEPS[key]
        self._reve = key == "reve"
        self._running_pair = None
        self._legacy = key == "1176se"
        self._maxima = (32768,) * 4 + (4 if self._legacy else 10,)
        if startup[0][0] != "create" or startup[0][1]["render_id"] != (2070 if self._legacy else 2120):
            raise ValueError("unexpected FET startup family")
        self._initial = self.values = initial
        self._banks = banks
        self._pending = None
        self._retired = False
        self._next = 14 if self._legacy else 12
        self._spans = _SE_SPANS if self._legacy else _modern_spans(key)
        self._memory = {(r, o + i): w for call in startup if call[0] == "read"
                        for _, r, o, words in (call,) for i, w in enumerate(words)}
        self.observations = _observe(self._memory, self._spans)
        self.quantize(initial)

    def bind_reve(self, pair):
        """Bind once, following two matching full-span reads on this lease."""
        if (not self._reve or self._running_pair is not None or self._retired
                or self._pending is not None or self._next != 12
                or type(pair) is not tuple or any(type(v) is not int for v in pair)
                or pair not in (REVE_SETUP, REVE_SYNCH)):
            raise RuntimeError("invalid Rev E running block")
        self._running_pair = pair
        self.observations = self._expected(self._memory, self._spans)

    def _expected(self, memory, spans):
        # Model only the expected readback. The mapper shadow and all outgoing
        # frames retain the original pair. Never transform a SERVICE response.
        if self._running_pair is not None:
            if (memory[6, 160], memory[6, 161]) != REVE_SETUP:
                raise RuntimeError("unexpected Rev E mapped block")
            memory = {**memory, (6, 160): self._running_pair[0], (6, 161): self._running_pair[1]}
        return _observe(memory, spans)

    def quantize(self, values):
        if (type(values) is not tuple or len(values) != 5
                or any(type(x) is not int or not 0 <= x <= top for x, top in zip(values, self._maxima))):
            raise ValueError("expected five bounded FET positions")
        return tuple(_position(x, d, step) for x, d, step in zip(values, self._initial, self._steps))

    def _se(self, index, values, memory):
        ratio = values[4]
        seq = self._next
        # Standalone timing edits use no sequence. Ratio rewrites both
        # timing words, then gain and the complete ratio block in that order.
        if index in (2, 3):
            offset = 53 - index
            payload = self._banks[index][ratio * 513 + _cell(values[index])]
            memory[6, offset], = payload
            return _encode(6, offset, payload), ((6, offset, 1),), 0
        writes = []
        if index == 4:
            for i in (2, 3):
                memory[6, 53 - i], = self._banks[i][ratio * 513 + _cell(values[i])]
                writes.append((53 - i, 1))
        memory[6, 12] = memory[6, 17] = seq
        for i in (0, 1):
            memory[6, 13+i], = self._banks[i][_cell(values[i])]
        writes.extend((offset, 1) for offset in _SE_GAIN)
        reads = ((6, 12, 4), (6, 17, 1), (6, 52, 1), (6, 54, 2))
        if index == 4:
            memory[6, 20] = memory[6, 46] = seq + 1
            for offset, word in enumerate(self._banks[4][ratio], 21):
                memory[6, offset] = word
            writes.extend((offset, 1) for offset in range(20, 30))
            writes.extend(((30, 16), (46, 1)))
            reads = self._spans
        spans = _observe(memory, ((6, o, n) for o, n in writes))
        words = tuple(w for span in spans for w in _encode(*span))
        return words, reads, 6 if index == 4 else 3

    def _modern(self, index, values, memory):
        words, frames = _modern_words(self._banks, index, values, memory, self._next)
        return words, self._spans, 3 * frames

    def plan(self, requested):
        if self._retired or self._pending is not None:
            raise RuntimeError("retired or unconfirmed FET table")
        target = self.quantize(requested)
        if target == self.values:
            return None
        changed = [i for i in range(5) if self.values[i] != target[i]]
        if len(changed) != 1:
            raise ValueError("exactly one control per setter call")
        if self._next >= 0x7f7fffff:
            raise RuntimeError("FET sequence exhausted")
        memory = self._memory.copy()
        build = self._se if self._legacy else self._modern
        words, reads, delta = build(changed[0], target, memory)
        self._proposed = memory, self._next + delta
        self._pending = Edit(target, words, self.observations, self._expected(memory, reads))
        return self._pending

    def commit(self, edit, observed):
        if (edit is None or edit is not self._pending or type(observed) is not tuple
                or observed != edit.after or any(type(r) is not int or type(o) is not int
                    or any(type(w) is not int for w in words) for r, o, words in observed)):
            self._retired = True
            self._pending = None
            raise ValueError("unconfirmed FET edit, table retired")
        self._memory, self._next = self._proposed
        self.observations = self._expected(self._memory, self._spans)
        self.values = edit.values
        self._pending = None


def load_table(raw_bytes, expected_sha256, *, key, startup):
    variant = STEREO.get(key, key)
    layout = _layout(variant)
    size = _HEADER.size + 4 * sum(n * width for n, width in layout)
    if (type(raw_bytes) is not bytes or len(raw_bytes) != size
            or hashlib.sha256(raw_bytes).hexdigest() != expected_sha256):
        raise ValueError("unexpected FET table")
    magic, tag, digest, *initial = _HEADER.unpack_from(raw_bytes)
    if magic != _MAGIC or tag != key.encode().ljust(8, b"\0") or digest != _startup_hash(startup):
        raise ValueError("FET class or startup mismatch")
    banks = []
    pos = _HEADER.size
    for n, width in layout:
        end = pos + 4 * n * width
        bank = tuple(struct.iter_unpack(f"<{width}I", raw_bytes[pos:end]))
        if any(w & 0x7f800000 == 0x7f800000 for cell in bank for w in cell):
            raise ValueError("nonfinite FET data")
        banks.append(bank)
        pos = end
    if key in STEREO:
        stereo_pair(startup, 2070 if variant == "1176se" else 2120)
    return _Table(variant, startup, tuple(initial), banks)
