# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the actual PCM callbacks against separate CPU and device ring images."""
from pathlib import Path
import re
import struct
import subprocess
import tempfile
import csrc
from test_period_timer_lifetime import PREFIX


def program():
    fixture = csrc.source('tests/twin_mkii_pcm.c')
    header, fields, main = fixture.split('/* split */')
    audio = csrc.source('ua_audio.c')
    functions = ['void ua_dma_ring_sync_frames', 'void ua_clear_playback',
                 'void ua_mkii_silence_work', 'void ua_mkii_reset_playback',
                 'int ua_pcm_hw_free',
                 'u64 ua_capture_slot_bits', 'bool ua_mkii_virtual_map', 'int ua_pcm_copy_mapped',
                 'int ua_pcm_copy', 'int ua_pcm_silence', 'int ua_pcm_prepare',
                 'int ua_pcm_trigger', 'snd_pcm_uframes_t ua_pcm_pointer',
                 'int ua_pcm_ioctl']
    layout = csrc.source('../configs/pipewire/tests/twin-mkii-io_map-48k.txt')
    # Use the captured Twin's complete IDs and slots, independent of the driver's table.
    channels = re.findall(r'^  ch +(\d+) +slot +(\d+) +(0x[0-9a-f]+)', layout, re.M)
    assert [int(ch) for ch, _, _ in channels] == list(range(16)) + list(range(10))
    slots = [slot for _, slot, _ in channels]
    ids = [cid for _, _, cid in channels]
    definitions = '\n'.join(csrc.extract(audio, 'static ' + f + '(')
                            for f in functions)
    return (header + PREFIX.replace('PCM_FIELDS', fields)
            + main.replace('/* callbacks */', definitions)
            .replace('/* record */', ','.join(slots[:16]))
            .replace('/* playback */', ','.join(slots[16:]))
            .replace('/* record IDs */', ','.join(ids[:16]))
            .replace('/* playback IDs */', ','.join(ids[16:])))


def test_twin_pcm():
    csrc.build_and_run(program(), threads=True, extra=('-Wno-unused-parameter',))


def build_desktop(folder):
    src, exe = folder / 'desktop.c', folder / 'desktop'
    src.write_text(program())
    subprocess.run([csrc.CC, '-std=gnu11', '-pthread', '-O2', str(src),
                    '-o', str(exe)], check=True, timeout=60)
    return exe


def test_desktop(tmp_path):
    exe = build_desktop(tmp_path)

    def send(frames, data):
        return subprocess.run([exe, 'desktop', str(frames)], input=data, timeout=10).returncode

    def frame(l, r, other=0):
        return struct.pack('<iii28x', l, r, other)

    limit = 1 << 25
    pair = frame(limit, -limit)
    sequence = b''.join(frame((i+1)*256, -(i+2)*256) for i in range(12007))
    assert send(12008, pair + sequence) == 0
    assert send(0, b'') == send(-1, b'') == send('2x', b'') == 2
    assert send(1, pair[:-1]) == 3
    assert send(1, pair + b'0') == 5
    for bad in (frame(limit+256, 0), frame(0, -limit-256),
                frame(0, 0, 256), frame(1, 0)):
        assert send(1, bad) == 4


def test_desktop_insert(tmp_path):
    exe = build_desktop(tmp_path)
    for mode in ('insert', 'dual', 'four'):
        subprocess.run([exe, mode], check=True, timeout=10)


def test_abandoned_prefill():
    """hw_free must clear the ring even if playback START never arrived."""
    with tempfile.TemporaryDirectory() as temp:
        src = Path(temp) / 'prefill.c'
        exe = Path(temp) / 'prefill'
        src.write_text(program())
        subprocess.run([csrc.CC, '-std=gnu11', '-pthread', str(src),
                        '-o', str(exe)], check=True, timeout=60)
        result = subprocess.check_output([exe, 'prefill'], text=True, timeout=10)
        assert result == '0\n'


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as temp:
        src = Path(temp) / 'soak.c'
        exe = Path(temp) / 'soak'
        src.write_text(program())
        subprocess.run([csrc.CC, '-std=gnu11', '-pthread', '-O2', str(src),
                        '-o', str(exe)], check=True, timeout=60)
        subprocess.run([exe, 'soak'], check=True, timeout=600)
