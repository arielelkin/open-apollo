# SPDX-License-Identifier: GPL-2.0-only
"""Opt-in, private PipeWire/JACK and Ardour 8 record/replay test on Linux."""
from array import array
from contextlib import ExitStack
from pathlib import Path
import os
import struct
import subprocess as sp
import sys
import tempfile
import time

import csrc
from test_twin_mkii_pcm import program

HERE = Path(__file__).resolve().parent / 'ardour'
FRAMES = 48000 * 20


def require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def render(folder):
    src = folder / 'ring.c'
    exe = folder / 'ring'
    src.write_text(program())
    sp.run([csrc.CC, '-std=gnu11', '-pthread', str(src), '-o', str(exe)],
           check=True, timeout=30)
    raw = sp.check_output([exe, 'raw'], timeout=30)
    require(len(raw) == FRAMES * 16 * 4, 'short simulated capture')
    source = array('i', raw)
    stereo = array('i', [0]) * (2 * FRAMES)
    for side in range(2):
        stereo[side::2] = source[side::16]
    require(max(stereo) < 2**25 and min(stereo) >= -2**25, 'signal outside cap')
    return stereo


def check_take(folder, stereo):
    offsets = []
    for side, name in enumerate('LR'):
        path, = (folder / 'Twin').rglob('*%' + name + '.wav')
        wav = path.read_bytes()
        require(wav[:4] == b'RIFF' and wav[8:12] == b'WAVE', 'not WAV')
        pos = 12
        fmt = None
        while pos + 8 <= len(wav):
            kind, length = struct.unpack_from('<4sI', wav, pos)
            pos += 8
            if kind == b'fmt ':
                fmt = struct.unpack_from('<HHI', wav, pos)
            if kind == b'data':
                break
            pos += length + length % 2
        require(fmt == (3, 1, 48000) and kind == b'data' and pos + length <= len(wav),
                'expected complete mono float WAV at 48 kHz')
        expected = array('f', (x / 2**31 for x in stereo[side::2])).tobytes()
        offsets.append(wav[pos:pos+length].find(expected))
    require(offsets[0] == offsets[1] and offsets[0] >= 0 and offsets[0] % 4 == 0,
            f'record mismatch at byte offsets {offsets}')
    print('Exact stereo take, start frame', offsets[0] // 4, flush=True)


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=4)
        except sp.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=4)


def run(folder, jack, stack, stereo=None):
    if stereo is None:
        stereo = render(folder)
    require(stereo.typecode == 'i' and stereo.itemsize == 4 and len(stereo) == 2*FRAMES,
            'need a 20 second stereo S32 take')
    env = dict(PATH='/usr/bin:/bin', HOME=str(folder), XDG_RUNTIME_DIR=str(folder),
               PIPEWIRE_RUNTIME_DIR=str(folder), PIPEWIRE_REMOTE='pipewire-0',
               JACK_DEFAULT_SERVER='pipewire-0', JACK_NO_START_SERVER='1',
               PIPEWIRE_LATENCY='1024/48000', LD_LIBRARY_PATH=str(jack))
    log = folder / 'session.log'
    output = stack.enter_context(log.open('wb'))
    procs = []

    def launch(*args, stdin=sp.DEVNULL, stdout=output):
        p = sp.Popen(args, cwd=folder, env=env, stdin=stdin, stdout=stdout, stderr=output)
        stack.callback(stop, p)
        procs.append(p)
        return p

    def read(*args):
        return sp.check_output(args, cwd=folder, env=env, timeout=4, text=True)

    def wait(check, timeout=15):
        deadline = time.monotonic() + timeout
        while not check():
            require(all(p.poll() is None for p in procs), 'child exited')
            require(time.monotonic() < deadline, 'timeout waiting for ' + str(check))
            time.sleep(.15)

    launch('pipewire', '-c', HERE / 'solo.conf')
    wait(lambda: (folder / 'pipewire-0').is_socket())
    nodes = read('pw-cli', 'ls', 'Node')
    require(nodes.count('node.name') == 1 and 'Dummy-Driver' in nodes, nodes)
    daw = launch('stdbuf', '-oL', 'ardour8-lua', '-X', HERE / 'roundtrip.lua', folder)
    track = 'Ardour:Twin test/audio_'
    wait(lambda: track + 'in 2' in read('pw-link', '-i'), 35)
    opts = ['--target=0', '--rate=48000', '--channels=2', '--channel-map=FL,FR',
            '--properties={ node.name = TestIO node.autoconnect = false '
            'adapter.auto-port-config = { mode = dsp monitor = false position = preserve } }']

    def connect(record):
        wait(lambda: ('TestIO:input_FR' if record else 'TestIO:output_FR')
             in read('pw-link', '-i' if record else '-o'))
        for i, label in enumerate(('FL', 'FR'), 1):
            if record:
                read('pw-link', track + 'out ' + str(i), 'TestIO:input_' + label)
            else:
                read('pw-link', 'TestIO:output_' + label, track + 'in ' + str(i))
        links = read('pw-link', '-l')
        require(links.count('TestIO:') == 4 and 'alsa.' not in read('pw-cli', 'ls', 'Node'),
                links)

    player = launch('pw-play', *opts, '--format=s32', '-', stdin=sp.PIPE)
    connect(False)
    (folder / 'start').touch()
    wait(lambda: 'TAKE_ACTIVE' in log.read_text())
    player.communicate(bytes(48000*8) + stereo.tobytes() + bytes(48000*8), timeout=35)
    require(player.returncode == 0, 'pw-play failed')
    procs.remove(player)
    (folder / 'stop').touch()
    wait(lambda: 'TAKE_SAVED' in log.read_text())
    check_take(folder, stereo)
    replay = folder / 'replay.f32'
    recorder = launch('pw-record', *opts, '--format=f32', '-',
                      stdout=stack.enter_context(replay.open('wb')))
    connect(True)
    (folder / 'play').touch()
    require(daw.wait(timeout=45) == 0 and 'REPLAY_COMPLETE' in log.read_text(),
            'replay failed')
    require(recorder.poll() is None, 'pw-record failed')
    stop(recorder)
    expected = array('f', (x / 2**31 for x in stereo)).tobytes()
    offset = replay.read_bytes().find(expected)
    require(offset >= 0 and offset % 8 == 0, 'replay differs from source')
    print('Exact stereo replay, start frame', offset // 8)


if __name__ == '__main__':
    require(len(sys.argv) == 2 and sys.byteorder == 'little' and os.getuid() != 0,
            'run unprivileged with the PipeWire JACK library directory')
    jack = Path(sys.argv[1]).resolve(strict=True)
    require((jack / 'libjack.so.0').is_file() and 'pipewire' in str(jack),
            'expected PipeWire JACK')
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        try:
            with ExitStack() as stack:
                run(folder, jack, stack)
        except Exception:
            if (folder / 'session.log').exists():
                print((folder / 'session.log').read_text()[-2000:], file=sys.stderr)
            raise
