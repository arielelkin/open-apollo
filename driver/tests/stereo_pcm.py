# SPDX-License-Identifier: GPL-2.0-only
"""48 kHz stereo blocks for the Twin MkII application tests. Opens no devices."""
from array import array
import os
import select
import sys
import time

RATE = 48000
BLOCK = 1920
LIMIT = 1 << 25


def require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def line_pair(raw):
    """S32_LE 16-channel capture to LINE 1/2, preserving the top 24 bits."""
    require(sys.byteorder == "little" and array("i").itemsize == 4 and
            0 < len(raw) <= 64 * BLOCK and not len(raw) % 64, "invalid LINE block")
    stereo = bytearray(len(raw) // 8)
    for side in range(2):
        for byte in range(1, 4):
            i = side * 4 + byte
            stereo[i::8] = raw[i::64]
    return bytes(stereo)


def playback(stereo, shift=6):
    """Map two S32_LE channels to the first two of ten, rounding down to 24 bits.

    Six bits of attenuation keeps any source at or below 1/64 of full scale.
    A quieter verified take can use less attenuation with the same ceiling.
    """
    require(sys.byteorder == "little" and array("i").itemsize == 4 and
            0 < len(stereo) <= 8 * BLOCK and not len(stereo) % 8 and
            type(shift) is int and 0 <= shift <= 6, "invalid stereo block")
    pair = array("i", ((x >> shift) & ~255 for x in array("i", stereo)))
    require(max(pair) <= LIMIT and min(pair) >= -LIMIT, "playback over ceiling")
    out = array("i", [0]) * (len(pair) * 5)
    out[0::10], out[1::10] = pair[::2], pair[1::2]
    return out.tobytes()


def write_pipe(pipe, data, deadline):
    """Write all frames to a nonblocking pipe, including a partial final block."""
    fd = pipe.fileno()
    require(not os.get_blocking(fd), "expected a nonblocking pipe")
    view = memoryview(data).cast("B")
    while view:
        left = deadline - time.monotonic()
        require(left > 0 and select.select([], [fd], [], left)[1], "pipe stalled")
        try:
            sent = os.write(fd, view)
        except BlockingIOError:
            continue
        require(sent > 0, "short pipe write")
        view = view[sent:]


def _live(path, frames, send, *, timeout=4, block_timeout=1):
    """Tail a fresh regular file. Its producer drains capture independently."""
    prefill = min(frames, RATE)
    start = time.monotonic()
    size = 0
    while size < 64*prefill:
        require(time.monotonic() - start < timeout, "capture did not start")
        send(bytes(BLOCK * 8))
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            pass
    with path.open("rb", buffering=0) as f:
        for i in range(0, frames, BLOCK):
            needed = 64 * min(frames - i, BLOCK)
            deadline = time.monotonic() + block_timeout
            while True:
                size = os.fstat(f.fileno()).st_size
                require(size <= frames * 64 and size - f.tell() <= 4 * RATE * 64,
                        "capture overflow")
                if size - f.tell() >= needed:
                    break
                require(time.monotonic() < deadline, "capture stalled")
                time.sleep(.005)
            raw = f.read(needed)
            require(len(raw) == needed, "short capture block")
            yield line_pair(raw)


def feed(player, frames, *, stereo=None, capture=None):
    """Start after Ardour confirms record. Return the stereo S32 take.

    The capture context starts an independent writer and immediately yields
    its new regular file, even if it hasn't been created yet. On exit it
    joins the writer and checks the length and transport. Keep the file
    available after context exit for the final length check. No hardware
    ring is held up by a blocked PipeWire write.
    """
    require(frames > 0 and (stereo is None) != (capture is None), "choose one source")
    deadline = time.monotonic() + frames / RATE + 12
    os.set_blocking(player.stdin.fileno(), False)

    def send(data):
        write_pipe(player.stdin, data, min(deadline, time.monotonic() + 2))

    pad = bytes(RATE * 8)
    if capture is None:
        require(len(stereo) == frames*2 and stereo.typecode == "i" and stereo.itemsize == 4,
                "invalid recording length")
        send(pad)
        for i in range(0, frames*2, 2*BLOCK):
            send(stereo[i:i+2*BLOCK].tobytes())
        send(pad)
    else:
        send(bytes(BLOCK * 8))
        stereo = array("i")
        with capture() as path:
            for pair in _live(path, frames, send):
                send(pair)
                stereo.frombytes(pair)
            # The writer has already delivered its finite take. Queue
            # silence before joining the worker and checking transport.
            send(pad)
        require(len(stereo) == frames*2 and path.stat().st_size == frames*64,
                "incorrect capture length")
    player.stdin.close()
    require(player.wait(timeout=4) == 0, "recording bridge failed")
    return stereo


def matching_replay(path, expected, *, timeout=10, max_start=7*RATE, block_timeout=1):
    """Yield only fresh, sample-matched stereo float blocks from the reopened DAW.

    Ardour can record silence before the first LINE sample. Establish the
    alignment from the first second, then check every frame in order before
    releasing it. The caller also checks the entire completed file.
    """
    require(len(expected) >= RATE*8 and len(expected) % 8 == 0, "short reference")
    marker = expected[:RATE*8]
    require(any(memoryview(marker).cast("f")), "silent replay marker")
    deadline = time.monotonic() + timeout
    with path.open("rb", buffering=0) as f:
        def read(size, *, partial=False):
            data = bytearray()
            while len(data) < size:
                part = f.read(size - len(data))
                if not part:
                    require(time.monotonic() < deadline, "replay stalled")
                    time.sleep(.01)
                    continue
                data.extend(part)
                if partial:
                    break
            return bytes(data)

        prefix = bytearray()
        while True:
            # The marker may end in a partial block at the end of the file.
            prefix.extend(read(BLOCK*8, partial=True))
            if len(prefix) < len(marker):
                continue
            start = prefix.find(marker, max(0, len(prefix) - len(marker) - BLOCK*8))
            if start >= 0:
                require(start <= max_start*8 and start % 8 == 0 and not any(memoryview(prefix)[:start].cast("f")),
                        "unexpected audio before replay")
                break
            require(len(prefix) < (max_start+RATE)*8, "replay marker not found")
        f.seek(start)
        for offset in range(0, len(expected), BLOCK*8):
            deadline = time.monotonic() + block_timeout
            ref = expected[offset:offset+BLOCK*8]
            data = read(len(ref))
            require(data == ref, f"replay mismatch at frame {offset // 8}")
            yield data


def deliver(path, stereo, start, rolling, playback=None):
    """Release S32 only after matching the corresponding float32 replay."""
    require(stereo.itemsize == 4 and stereo.typecode == "i" and
            all(not (x & 255) for x in stereo), "expected aligned S32 capture")
    expected = array("f", (x / 2**31 for x in stereo)).tobytes()
    data = stereo.tobytes()
    released = 0

    def stream():
        nonlocal released
        blocks = matching_replay(path, expected, timeout=start/RATE + 10,
                                 max_start=start + 5*RATE)
        for chunk in blocks:
            offset = released
            if released + len(chunk) == len(data):
                require(rolling(), "replay stopped before final block")
            released += len(chunk)
            yield data[offset:released]

    if playback is not None:
        playback(stream())
    else:
        for _ in stream():
            pass
    require(released == len(data), "playback ended early")
    return expected
