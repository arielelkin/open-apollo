# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the sample checks without requiring a JACK server or Ardour."""
from array import array
import struct

import pytest

from ardour_roundtrip import check_audio, check_take, match_take, read_take, replay_check


def test_stereo_replay():
    stereo = array('f', [.25, -.5, .125, -.0625]).tobytes()
    silence = bytes(8)
    assert check_audio(silence + stereo + silence, stereo, 8) == (1, 4)
    assert check_audio(stereo + struct.pack('<ff', -0.0, 0.0), stereo, 8) == (0, 3)
    for noise in (1e-35, float('nan'), float('inf')):
        with pytest.raises(RuntimeError):
            check_audio(stereo + struct.pack('<ff', noise, 0.0), stereo, 8)
    for bad in (stereo[:-8], bytes(4) + stereo + bytes(4), stereo + stereo,
                stereo + silence + stereo[:8], stereo[4:] + stereo[:4]):
        with pytest.raises(RuntimeError):
            check_audio(bad, stereo, 8)


def test_stereo_recording(tmp_path):
    session = tmp_path / 'Twin'
    session.mkdir()
    stereo = array('i', [2**24, -2**25, 2**23, -2**22])

    def write(side, before, after):
        samples = array('f', [x / 2**31 for x in stereo[side::2]])
        data = bytes(before*4) + samples.tobytes() + bytes(after*4)
        name = session / ('take%' + 'LR'[side] + '.wav')
        name.write_bytes(struct.pack('<4sI4s4sIHHIIHH4sI', b'RIFF', 36 + len(data),
                                     b'WAVE', b'fmt ', 16, 3, 1, 48000, 192000, 4, 32,
                                     b'data', len(data)) + data)

    write(0, 1, 2)
    write(1, 1, 2)
    assert check_take(tmp_path, stereo) == (1, 5)
    assert read_take(tmp_path) == array('i', [0, 0]) + stereo + array('i', [0]*4)
    for source in ([1, 1, 2, 2], [0, 1, 0, 2], [2, 0, 1, 0]):
        with pytest.raises(RuntimeError, match='distinct'):
            check_take(tmp_path, array('i', source))
    for padding in ((2, 1), (1, 3)):
        write(1, *padding)
        with pytest.raises(RuntimeError, match='timing'):
            check_take(tmp_path, stereo)


def test_missing_recording_period():
    # A gap can leave both the file length and stereo alignment intact.
    frames = array('i', (value * 256 for value in range(1, 2 * 8192 + 1)))
    tap = array('i', [3, 5]) * 32 + frames + array('i', [7, 9]) * 32
    assert match_take(frames, tap) == 32
    for damaged in (array('i', [0]) * 4096, frames[:4096]):
        take = frames[:]
        take[4096:8192] = damaged
        with pytest.raises(RuntimeError, match='independent stereo tap'):
            match_take(take, tap)
    with pytest.raises(RuntimeError, match='independent stereo tap'):
        match_take(frames, array('i', [0]) + tap + array('i', [0]))


def test_replay_edges():
    take = array('i', (value * 256 for value in range(1, 48001)))
    scaled = array('i', (x // 64 for x in take))
    output = array('i', [0, 0]) * 128 + scaled + array('i', [0, 0]) * 128
    result = replay_check(output, take, divisor=64)
    assert result['first'] == 128 and result['exact_frames'] == 24000
    for start in (128, 128 + 8000, 128 + 24000 - 2048):
        broken = output[:]
        broken[2*start:2*(start+2048)] = array('i', [0]) * 4096
        with pytest.raises(RuntimeError):
            replay_check(broken, take, divisor=64)
    with pytest.raises(RuntimeError, match='extra playback'):
        replay_check(output + array('i', [1, -2]), take, divisor=64)
