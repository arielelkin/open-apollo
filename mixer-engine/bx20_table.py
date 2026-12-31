# SPDX-License-Identifier: GPL-2.0-only
"""BX 20 mono and paired Virtual data and two-step dry / wet calibration transitions.

Only private data from the pinned offline mapper fills the fixed payloads.
The owner must confirm both calibration transitions on this same lease.
"""
import hashlib
import struct

from classic_table import Edit, _encode, _observe, _startup_hash


_MAGIC = b"OABX20V1"
_STEREO_MAGIC = b"OABX20S2"
_HEADER = struct.Struct("<8s32s")
_LAYOUT = ((4, 4), (2, 1), (33, 1), (33, 1), (33 * 33, 17), (513, 2), (513, 2))
_STEREO_LAYOUT = _LAYOUT + ((2, 8),)  # Center and Wide, both linked matrices in order
SENTINELS = (94, 317026, 632929)
_STAGE_PAGES = 1145
_SELECTOR = 37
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
    def __init__(self, startup, banks, *, stereo):
        if startup[0][0] != "create" or startup[0][1]["render_id"] != 2181:
            raise ValueError("wrong BX 20 startup family")
        self._banks = banks
        self._stereo = stereo
        self.values = (*_INITIAL, 0) if stereo else _INITIAL
        self._sequence = _SELECTOR + 3 if stereo else 23
        self._phase = 0
        self._retired = False
        self._pending = None
        self._memory = {(r, o + i): w for call in startup if call[0] == "read"
                        for _, r, o, words in (call,) for i, w in enumerate(words)}
        self.observations = _observe(self._memory, _SPANS)
        if stereo and tuple(self._memory[33, i] for i in range(22, 26)) != banks[7][0][4:]:
            raise ValueError("BX 20 centered pan differs from cold preset")

    def quantize(self, values):
        if not self._stereo:
            return quantize(values)
        if (type(values) is not tuple or len(values) != 6
                or type(values[5]) is not int or values[5] not in (0, 1)):
            raise ValueError("expected five BX 20 positions and a linked pan choice")
        return (*quantize(values[:5]), values[5])

    def _available(self):
        if self._retired or self._pending is not None:
            raise RuntimeError("retired or unconfirmed BX 20 table")

    def _prepare(self, values, blocks, reads, groups=0):
        self._available()
        if groups and self._sequence + groups - 1 >= 0x7f800000:
            raise RuntimeError("BX 20 sequence exhausted")
        words = []
        memory = self._memory.copy()
        for row, offset, data in blocks:
            words.extend(_encode(row, offset, data))
            memory.update(((row, offset + i), w) for i, w in enumerate(data))
        self._pending = Edit(values, tuple(words), self.observations, _observe(memory, reads))
        self._proposed = memory
        self._advance = 3 * groups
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
            yield self._prepare(self.values, blocks, reads, groups=1)
            if self._phase != phase + 1:
                raise RuntimeError("unconfirmed BX 20 transition")

    def plan(self, requested):
        self._available()
        if self._phase != 4:
            raise RuntimeError("BX 20 calibration incomplete")
        target = self.quantize(requested)
        if target == self.values:
            return None
        changed = [i for i, value in enumerate(target) if self.values[i] != value]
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
            return self._prepare(target, blocks, reads, groups=1)
        if index == 5:
            # Linked Ch1 Pan sets the first channel, then mirrors Ch2. Keep
            # both native groups in one publication and confirm the final one.
            pan = self._banks[7][target[5]]
            blocks = []
            for seq, matrix in enumerate((pan[:4], pan[4:]), self._sequence):
                offsets = (1, 9, 22, 23, 24, 25, 26, 633954)
                data = (seq, seq, *matrix, seq, seq)
                blocks.extend((33, offset, (w,)) for offset, w in zip(offsets, data))
            reads = ((33, 9, 1), (33, 22, 5), (33, 633954, 1))
            return self._prepare(target, blocks, reads, groups=2)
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
        self._sequence += self._advance


def _cold_checks(pages):
    """Derive the small read set from ordered writes. The digest covers all words."""
    markers = []
    memory = {}
    uploads = {24: [], 25: [], 29: []}
    for action, page in pages:
        if action != "write" or not 0 < len(page) <= 1016:
            raise ValueError("unexpected BX 20 page")
        pos = 0
        while pos < len(page):
            length = page[pos] & 0xffff
            if (page[pos] >> 16 != 0x14 or length not in (4, 20, 515)
                    or pos + length > len(page) or page[pos + 2]):
                raise ValueError("invalid BX 20 write")
            row, offset = divmod(page[pos + 1], 1 << 24)
            if (row, offset) < (6, 5) or row > 33:
                raise ValueError("BX 20 write targets a route")
            if length == 515:
                if (row != 33 or not markers or markers[-1][0] != 1
                        or markers[-1][1] not in uploads):
                    raise ValueError("invalid BX 20 tank upload")
                uploads[markers[-1][1]].append(offset)
                if offset in SENTINELS:
                    memory[33, offset] = page[pos + 3]
            else:
                for i, value in enumerate(page[pos + 3:pos + length], offset):
                    if row == 33 and i in (1, 633954):
                        markers.append((i, value))
                    if row in (6, 33):
                        memory[row, i] = value
            pos += length
    expected = [(i, n) for n in range(22, _SELECTOR) for i in (1, 633954)
                if (i, n) != (633954, 24)]
    # The first 88 slots have one upload. The remaining 528 each receive
    # two different uploads, in the same address order under 25 and 29.
    slots = [94 + 1029 * n for n in range(616)]
    if (markers != expected or uploads[24] != slots[:88]
            or uploads[25] != uploads[29] or sorted(uploads[25]) != slots[88:]
            or any(memory.get((33, i), 0) in (0, 0xffcccccc) for i in SENTINELS)):
        raise ValueError("incomplete BX 20 cold startup")
    try:
        controls = [["read", r, o, list(values)] for r, o, values in _observe(memory, _SPANS)]
    except KeyError as error:
        raise ValueError("missing BX 20 control word") from error
    sentinels = [["read", 33, i, [memory[33, i]]] for i in SENTINELS]
    return controls, sentinels


def stereo_pair(startup):
    """Require the mapped Stereo setter and its full post-START confirmation."""
    action, recipe = startup[0]
    pair = tuple(recipe["input_pair"])
    if (action != "create" or recipe["render_id"] != 2181 or recipe["dsp"] != 1
            or recipe["stage"] is not True or recipe["chain"] is not True
            or pair not in ((24, 25), (26, 27))):
        raise ValueError("unexpected BX 20 stereo route")
    split = 1 + _STAGE_PAGES
    controls, sentinels = _cold_checks(startup[1:split])
    head = [["read", 0, 0, [0x40000000, 2, 2]], ["read", 0, 4, [0x22, 2]]]
    strip = [["read", 1, 1, [2, 2]], ["read", 1, 5, [2048]],
             ["read", 1, 8, [0]], ["read", 1, 16, [26]]]
    taps = [["read", 0, 1, [2, 2]], ["read", 6, 1, [2, 2]], ["read", 6, 4, [4]],
            ["read", 0, 9, [2181]], ["read", 1, 4, [0]]]
    carrier = ["read", 0, 7, [2110]]
    staged = [*head, *strip, *controls, *taps, *sentinels, carrier]
    running = [*head, *taps, carrier, *controls]
    if startup[split:-4] != [*staged, ["start"], *running]:
        raise ValueError("unconfirmed BX 20 cold startup or routing")
    marker = _SELECTOR
    identity = [0x3f800000, 0, 0, 0x3f800000]
    values = [marker, marker, *identity, marker, marker]
    offsets = (1, 9, 10, 11, 12, 13, 26, 633954)
    edit = [w for offset, value in zip(offsets, values) for w in _encode(33, offset, (value,))]
    if startup[-4:] != [["write", edit], ["read", 33, 9, [marker, *identity]],
                        ["read", 33, 26, [marker]], ["read", 33, 633954, [marker]]]:
        raise ValueError("unconfirmed BX 20 stereo input")
    return pair


def load_table(raw_bytes, expected_sha256, *, key, startup):
    stereo = key == "bx20st"
    layout = _STEREO_LAYOUT if stereo else _LAYOUT
    size = _HEADER.size + 4 * sum(n * width for n, width in layout)
    magic = _STEREO_MAGIC if stereo else _MAGIC
    if (key not in ("bx20", "bx20st") or type(raw_bytes) is not bytes or len(raw_bytes) != size
            or hashlib.sha256(raw_bytes).hexdigest() != expected_sha256
            or _HEADER.unpack_from(raw_bytes) != (magic, _startup_hash(startup))):
        raise ValueError("unexpected BX 20 table or startup")
    banks = []
    pos = _HEADER.size
    for n, width in layout:
        end = pos + 4 * n * width
        bank = tuple(struct.iter_unpack(f"<{width}I", raw_bytes[pos:end]))
        if any(w & 0x7f800000 == 0x7f800000 for cell in bank for w in cell):
            raise ValueError("nonfinite BX 20 data")
        banks.append(bank)
        pos = end
    if stereo:
        stereo_pair(startup)
    return _Table(startup, banks, stereo=stereo)
