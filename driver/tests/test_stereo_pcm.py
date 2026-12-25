# SPDX-License-Identifier: GPL-2.0-only
from array import array
import os
import tempfile
import time

import pytest

import stereo_pcm as pcm


def test_capture_and_playback_maps():
    raw = array("i", [0x12345678, -1, 0x7fffffff, -4] + [1048576]*12 +
                [-(1 << 31), (1 << 31)-1] + [8192]*14)
    pair = pcm.line_pair(raw.tobytes())
    assert array("i", pair) == array("i", [0x12345600, -256, -(1 << 31), 0x7fffff00])
    mapped = array("i", pcm.playback(pair))
    assert mapped[0::10] == array("i", [0x0048d100, -pcm.LIMIT])
    assert mapped[1::10] == array("i", [-256, pcm.LIMIT-256])
    assert all(not any(mapped[c::10]) for c in range(2, 10))
    with pytest.raises(RuntimeError, match="ceiling"):
        pcm.playback(pair, 5)
    for size in (0, 1, 63, 65, 64*(pcm.BLOCK+1)):
        with pytest.raises(RuntimeError):
            pcm.line_pair(bytes(size))
    for size in (0, 1, 7, 9, 8*(pcm.BLOCK+1)):
        with pytest.raises(RuntimeError):
            pcm.playback(bytes(size))


def test_replay_checks_each_block_before_release(tmp_path):
    path = tmp_path / "replay"
    stereo = array("f", [.25, -.25] * (pcm.RATE + 3)).tobytes()
    pad = bytes(43*8)
    path.write_bytes(pad + stereo + bytes(8))
    assert b"".join(pcm.matching_replay(path, stereo)) == stereo
    path.write_bytes(pad + stereo[:-8] + bytes(8))
    blocks = pcm.matching_replay(path, stereo)
    for _ in range(pcm.RATE // pcm.BLOCK):
        assert len(next(blocks)) == pcm.BLOCK * 8
    with pytest.raises(RuntimeError, match="mismatch"):
        next(blocks)
    path.write_bytes(array("f", [-.01, 0]).tobytes() + stereo)
    with pytest.raises(RuntimeError, match="unexpected"):
        next(pcm.matching_replay(path, stereo))
    path.write_bytes(pad)
    with pytest.raises(RuntimeError, match="stalled"):
        next(pcm.matching_replay(path, stereo, timeout=.01))


def test_leading_silence_and_marker_boundary(tmp_path):
    replay = tmp_path / "replay"
    pad = array("f", [-0., 0.] * 11).tobytes()
    silent = bytes(pcm.RATE*8)
    marker = silent[:-8] + array("f", [0., .125]).tobytes()
    replay.write_bytes(pad + marker)
    assert b"".join(pcm.matching_replay(replay, marker, max_start=11)) == marker
    with pytest.raises(RuntimeError, match="unexpected"):
        next(pcm.matching_replay(replay, marker, max_start=10))
    with pytest.raises(RuntimeError, match="silent replay marker"):
        next(pcm.matching_replay(replay, silent))
    replay.write_bytes(silent)
    with pytest.raises(RuntimeError, match="marker not found"):
        next(pcm.matching_replay(replay, marker, max_start=0))
    replay.write_bytes(pad + marker[:-4] + array("f", [.25]).tobytes())
    with pytest.raises(RuntimeError, match="mismatch"):
        next(pcm.matching_replay(replay, marker))


def test_pipe_failure():
    with tempfile.TemporaryFile() as output:
        with pytest.raises(RuntimeError, match="nonblocking"):
            pcm.write_pipe(output, bytes(4), time.monotonic() + 1)
    read, write = os.pipe()
    with os.fdopen(read, "rb"), os.fdopen(write, "wb") as target:
        os.set_blocking(write, False)
        with pytest.raises(RuntimeError, match="stalled"):
            pcm.write_pipe(target, bytes(2**21), time.monotonic() + .03)


def test_feed_live_file(tmp_path):
    import subprocess
    from contextlib import contextmanager

    raw = tmp_path / "line.raw"
    sink = tmp_path / "player.raw"
    data = array("i", [256, -257] + [4]*14).tobytes() * (pcm.BLOCK+7)
    closed = []

    @contextmanager
    def capture():
        try:
            yield raw
        finally:
            closed.append(sink.stat().st_size)

    def send():
        with sink.open("wb") as out, subprocess.Popen(
                ["cat"], stdin=subprocess.PIPE, stdout=out) as player:
            return pcm.feed(player, len(data)//64, capture=capture)

    raw.write_bytes(data)
    stereo = send()
    assert stereo == array("i", [256, -512]) * (pcm.BLOCK+7)
    assert closed[0] > 2*pcm.BLOCK*8 + len(stereo)*4
    assert sink.read_bytes() == bytes(2*pcm.BLOCK*8) + stereo.tobytes() + bytes(pcm.RATE*8)
    raw.write_bytes(data + bytes(1))
    with pytest.raises(RuntimeError, match="overflow"):
        send()
    assert len(closed) == 2
    raw.write_bytes(data)

    @contextmanager
    def failed_join():
        yield raw
        raise RuntimeError("join failed")

    with subprocess.Popen(["cat"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL) as player:
        with pytest.raises(RuntimeError, match="join failed"):
            pcm.feed(player, len(data)//64, capture=failed_join)
    raw.write_bytes(data[:-1])
    with pytest.raises(RuntimeError, match="did not start"):
        list(pcm._live(raw, len(data)//64, lambda data: time.sleep(.005), timeout=.02))
    with subprocess.Popen(["false"], stdin=subprocess.PIPE) as player:
        player.wait(timeout=2)
        with pytest.raises((BrokenPipeError, OSError)):
            pcm.feed(player, 1, stereo=array("i", [0, 0]))


def test_delayed_first_capture_and_partial_replay(tmp_path):
    import threading

    raw = tmp_path / "source.raw"
    silence = []
    data = array("i", [256, -512] + [0]*14).tobytes() * pcm.RATE

    def send(pad):
        silence.append(len(pad))
        assert not any(pad)
        if len(silence) == 2:
            raw.write_bytes(data[:-1])
        if len(silence) == 3:
            with raw.open("ab") as f:
                f.write(data[-1:])

    stereo = array("i", b"".join(pcm._live(raw, pcm.RATE, send)))
    assert len(silence) == 3 and stereo == array("i", [256, -512])*pcm.RATE
    expected = array("f", (x/2**31 for x in stereo)).tobytes()
    replay = tmp_path / "replay"
    replay.write_bytes(expected[:5])

    def append():
        time.sleep(.03)
        with replay.open("ab") as f:
            f.write(expected[5:])

    worker = threading.Thread(target=append)
    worker.start()
    try:
        output = []
        def release(stream):
            for block in stream:
                output.extend(array("i", pcm.playback(block, 0)))
        assert pcm.deliver(replay, stereo, 0, lambda: True, release) == expected
        assert output == ([256, -512] + [0]*8)*pcm.RATE
    finally:
        worker.join(timeout=3)
    with pytest.raises(RuntimeError, match="ended early"):
        pcm.deliver(replay, stereo, 0, lambda: True, next)
    with pytest.raises(RuntimeError, match="ended early"):
        pcm.deliver(replay, stereo, 0, lambda: True, lambda stream: stream.close())
    with pytest.raises(RuntimeError, match="stopped"):
        pcm.deliver(replay, stereo, 0, lambda: False)

    def failed(stream):
        raise ValueError("consumer")

    with pytest.raises(ValueError, match="consumer"):
        pcm.deliver(replay, stereo, 0, lambda: True, failed)
    stereo[-1] = 1
    with pytest.raises(RuntimeError, match="aligned"):
        pcm.deliver(replay, stereo, 0, lambda: True)


def test_replay_to_s32_extremes_and_partial_tail(tmp_path):
    # Signed, 24-bit aligned samples survive both conversions exactly.
    frames = pcm.RATE + 3
    pair = array("i", [-2**31, 2**31 - 256, -256, 0, 256, -512])
    stereo = pair * (frames // 3)
    replay = tmp_path / "saved-track"
    replay.write_bytes(array("f", (sample / 2**31 for sample in stereo)))
    output = []
    pcm.deliver(replay, stereo, 0, lambda: True, output.extend)
    assert len(output[-1]) == 3 * 8
    assert b"".join(output) == stereo.tobytes()


def test_output_comes_from_replay_reader(monkeypatch, tmp_path):
    # Give the reader a distinct signal so a copy from capture cannot pass.
    events = []

    def replay(*args, **kwargs):
        events.append("read")
        yield array("f", [.25, -.5]).tobytes()

    monkeypatch.setattr(pcm, "matching_replay", replay)
    output = []
    def deliver(stereo):
        pcm.deliver(tmp_path / "replay", stereo, 0, lambda: True, output.extend,
                    begin=lambda: events.append("play"))

    with pytest.raises(RuntimeError, match="aligned"):
        deliver(array("i", [0, 1]))
    assert not events
    deliver(array("i", [256, 512]))
    assert events == ["play", "read"]
    assert output == [array("i", [1 << 29, -(1 << 30)]).tobytes()]


def test_stalls_after_prefill(tmp_path):
    line = tmp_path / "line"
    with line.open("wb") as raw:
        raw.truncate(pcm.RATE*64)
    with pytest.raises(RuntimeError, match="capture stalled"):
        list(pcm._live(line, pcm.RATE+1, lambda data: None, block_timeout=.02))
    with line.open("wb") as raw:
        raw.truncate((4*pcm.RATE+1)*64)
    with pytest.raises(RuntimeError, match="overflow"):
        next(pcm._live(line, 5*pcm.RATE, lambda data: None))

    marker = array("f", [.25, -.25]*pcm.RATE).tobytes()
    line.write_bytes(marker)
    start = time.monotonic()
    with pytest.raises(RuntimeError, match="replay stalled"):
        list(pcm.matching_replay(line, marker + bytes(8), block_timeout=.02))
    assert time.monotonic() - start < 2
