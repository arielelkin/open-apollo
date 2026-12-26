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
import stereo_pcm as pcm
from test_twin_mkii_pcm import program

HERE = Path(__file__).resolve().parent / 'ardour'
FRAMES = 48000 * 20


def require(condition, detail):
    if not condition:
        raise RuntimeError(detail)


def pipewire_jack(directory):
    """Some distributions install PipeWire JACK directly in the system libdir."""
    jack = Path(directory).resolve(strict=True)
    lib = jack / 'libjack.so.0'
    require(lib.is_file(), f'missing {lib}')
    deps = sp.check_output(['readelf', '-d', lib], timeout=5,
                           env=dict(os.environ, LC_ALL='C'))
    require(any(b'(NEEDED)' in row and b'[libpipewire-0.3.so.' in row
                for row in deps.splitlines()), 'expected PipeWire JACK')
    return jack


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


def check_audio(actual, expected, stride):
    """Match the entire take once, with only digital silence around it."""
    offset = actual.find(expected)
    require(len(actual) % stride == 0 and offset >= 0 and offset % stride == 0,
            'sample mismatch or unaligned audio')
    # Ardour can produce IEEE -0.0 on stop. Both signed zeros are silent.
    audio = memoryview(actual)
    require(not any(audio[:offset].cast('f')) and not any(audio[offset+len(expected):].cast('f')),
            'unexpected audio outside take')
    return offset // stride, len(actual) // stride


def mono_data(folder, name):
    path, = (folder / 'Twin').rglob('*%' + name + '.wav')
    wav = path.read_bytes()
    require(wav[:4] == b'RIFF' and wav[8:12] == b'WAVE', 'not WAV')
    pos = 12
    fmt = None
    while pos + 8 <= len(wav):
        kind, length = struct.unpack_from('<4sI', wav, pos)
        pos += 8
        require(pos + length <= len(wav), 'truncated WAV chunk')
        if kind == b'fmt ':
            require(length >= 16, 'short WAV format')
            fmt = struct.unpack_from('<HHIIHH', wav, pos)
        if kind == b'data':
            break
        pos += length + length % 2
    else:
        raise RuntimeError('missing WAV data')
    require(fmt == (3, 1, 48000, 48000*4, 4, 32), 'expected mono float32 WAV at 48 kHz')
    require(length and length % 4 == 0, 'unaligned or empty WAV data')
    return wav[pos:pos+length]


def read_take(folder):
    """Read an entire S32-aligned stereo recording, including the quiet edges."""
    channels = [memoryview(mono_data(folder, name)).cast('f') for name in 'LR']
    require(len(channels[0]) == len(channels[1]), 'stereo timing mismatch')
    take = array('i')
    for pair in zip(*channels):
        for value in pair:
            scaled = value * 2**31
            require(-2**31 <= scaled < 2**31 and scaled.is_integer(), 'invalid S32 sample')
            take.append(int(scaled))
    require(any(take[::2]) and any(take[1::2]) and take[::2] != take[1::2],
            'need distinct, non-silent channels')
    return take


def match_take(take, tap):
    """Compare every stereo frame with an independent, longer S32 recording."""
    require(all(x.typecode == 'i' and x.itemsize == 4 and len(x) and len(x) % 2 == 0
                for x in (take, tap)), 'expected interleaved S32 stereo')
    index = tap.tobytes().find(take.tobytes())
    require(index >= 0 and index % 8 == 0, 'saved take differs from the independent stereo tap')
    return index // 8


def replay_check(output, take, gain=1, divisor=1):
    """Match continuous audio through Ardour's normal start and end fades."""
    # The transport's startup ramp lasts about
    # 60 ms and the region's end fade lasts 64 frames. Check each edge.
    require(len(output) % 2 == 0, 'unaligned output')
    require(gain in (1, 2, 4, 8, 16) and divisor in (1, 64), 'unexpected gain')
    ref = array('i', (int(i * gain / divisor) for i in take))
    margin = 4800
    require(len(ref) > 4 * margin and len(ref) % 2 == 0, 'short or unaligned reference')
    body = ref[margin * 2 : -margin * 2]
    off = output.tobytes().find(body.tobytes(), margin * 8)
    require(off >= 0 and off % 8 == 0, 'replay differs from saved take')
    start = off // 8 - margin
    end = start + len(take) // 2
    require(0 <= start < end <= len(output) // 2, 'incomplete replay')
    require(not any(output[: start * 2]) and not any(output[end * 2 :]), 'extra playback')
    got = output[start * 2 : end * 2]

    def distance(x, y):
        return max([i // 2 + 1 for i, (a, b) in enumerate(zip(x, y)) if a != b], default=0)

    n = 2 * margin
    lead = distance(got[:n], ref[:n])
    tail = distance(got[: -n - 1 : -1], ref[: -n - 1 : -1])
    require(tail <= 128 and lead < margin, 'unusually long gain ramp')
    require(
        all(
            abs(a) <= abs(b) + 1 and a * b >= 0
            for x, y in ((got[:n], ref[:n]), (got[-n:], ref[-n:]))
            for a, b in zip(x, y)
        ),
        'unexpected region edge',
    )
    # The leading edge must rise to unity. Reject inserted gaps even in
    # the low-level background before the active passage.
    last = 0.0
    for i in range(0, n, 480):
        a, b = ref[i : i + 480], got[i : i + 480]
        ratio = sum(x * y for x, y in zip(a, b)) / max(1, sum(x * x for x in a))
        require(ratio >= max(0.08, last - 0.01), 'interrupted start of take')
        last = ratio
    require(last > 0.99, 'start of take never reaches unity')
    result = dict(
        first=start,
        last=end,
        leading_fade=lead,
        trailing_fade=tail,
        exact_frames=len(take) // 2 - lead - tail,
    )
    print('Replay compared to original', result, flush=True)
    return result


def check_take(folder, stereo):
    left, right = stereo[::2], stereo[1::2]
    require(any(left) and any(right) and left != right, 'need distinct, non-silent channels')
    timings = []
    for side, name in enumerate('LR'):
        expected = array('f', (x / 2**31 for x in stereo[side::2])).tobytes()
        timings.append(check_audio(mono_data(folder, name), expected, 4))
    require(timings[0] == timings[1], f'stereo timing mismatch {timings}')
    print('Exact stereo take, start frame', timings[0][0], flush=True)
    return timings[0]


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=4)
        except sp.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=4)


def run(folder, jack, stack, stereo=None, *, capture=None, playback=None, idle_check=None):
    """Run a complete save, close, reopen and replay in a private graph.

    An optional capture context yields a growing 16-channel file after record
    has started. The optional playback consumer receives the sample-checked
    stereo S32 blocks while Ardour rolls. A supervisor can check its idle
    endpoints during DAW startup, save and reopen. Check active endpoints
    in the capture and playback callbacks. No direct hardware discovery.
    """
    if capture is None:
        if stereo is None:
            stereo = render(folder)
        require(stereo.typecode == 'i' and stereo.itemsize == 4 and len(stereo) == 2*FRAMES,
                'need a 20 second stereo S32 take')
        require(all(not (x & 255) for x in stereo), 'expected aligned S32 capture')
    else:
        require(stereo is None, 'choose one recording source')
    env = dict(PATH='/usr/bin:/bin', HOME=str(folder), XDG_RUNTIME_DIR=str(folder),
               PIPEWIRE_RUNTIME_DIR=str(folder), PIPEWIRE_REMOTE='pipewire-0',
               JACK_DEFAULT_SERVER='pipewire-0', JACK_NO_START_SERVER='1',
               PIPEWIRE_LATENCY='1024/48000', LD_LIBRARY_PATH=str(jack))
    log = folder / 'session.log'
    output = stack.enter_context(log.open('wb'))
    procs = []

    def launch(*args, stdin=sp.DEVNULL, stdout=output, stderr=output):
        p = sp.Popen(args, cwd=folder, env=env, stdin=stdin, stdout=stdout, stderr=stderr)
        stack.callback(stop, p)
        procs.append(p)
        return p

    def read(*args):
        return sp.check_output(args, cwd=folder, env=env, timeout=4, text=True)

    def wait(check, timeout=15, exiting=None):
        deadline = time.monotonic() + timeout
        while not check():
            require(all(p.poll() is None for p in procs if p is not exiting), 'child exited')
            require(time.monotonic() < deadline, 'timeout waiting for ' + str(check))
            if idle_check is not None:
                idle_check()
            time.sleep(.15)

    def check_log():
        messages = log.read_text()
        require('[ERROR]' not in messages and 'Failed to register port' not in messages,
                'Ardour reported a session or port registration error')

    launch('pipewire', '-c', HERE / 'solo.conf')
    wait(lambda: (folder / 'pipewire-0').is_socket())
    nodes = read('pw-cli', 'ls', 'Node')
    require(nodes.count('node.name') == 1 and 'Dummy-Driver' in nodes, nodes)
    ardour = ['stdbuf', '-oL', os.environ.get('ARDOUR_LUA', 'ardour8-lua'),
              '-X', HERE / 'roundtrip.lua', folder]
    daw = launch(*ardour, 'record')
    track = 'Ardour:Twin test/audio_'
    # Avoid attaching a succession of transient PipeWire clients while
    # Ardour is still registering its transport and track ports.
    wait(lambda: 'TRACK_READY' in log.read_text(), 35)
    wait(lambda: track + 'in 2' in read('pw-link', '-i'))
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
        require(links.count('|->') == 2 and links.count('TestIO:') == 4 and
                'alsa.' not in read('pw-cli', 'ls', 'Node'), links)

    player = launch('pw-play', *opts, '--format=s32', '-', stdin=sp.PIPE)
    connect(False)
    (folder / 'start').touch()
    wait(lambda: 'TAKE_ACTIVE' in log.read_text())
    check_log()
    stereo = pcm.feed(player, FRAMES, stereo=stereo, capture=capture)
    procs.remove(player)
    (folder / 'stop').touch()
    wait(lambda: daw.poll() is not None, exiting=daw)
    require(daw.returncode == 0 and 'TAKE_SAVED' in log.read_text(),
            'failed to save and close recording')
    procs.remove(daw)
    start, length = check_take(folder, stereo)
    # A live consumer starts its measurement and output after alignment.
    seconds = (length + 47999) // 48000 + (7 if playback is not None else 2)
    require(seconds <= 45, 'unexpected take length')
    daw = launch(*ardour, 'replay', str(seconds))
    wait(lambda: 'TAKE_REOPENED' in log.read_text(), 35)
    replay = folder / 'replay.f32'
    diagnostics = folder / 'recorder.log'
    recorder = None

    def begin_replay():
        nonlocal recorder
        # Reference conversion can take seconds on a constrained CPU.
        # Start recording the replay only once that preparation is done.
        recorder = launch('pw-record', *opts, '--format=f32', '-',
                          stdout=stack.enter_context(replay.open('wb')),
                          stderr=stack.enter_context(diagnostics.open('wb')))
        connect(True)
        check_log()
        (folder / 'play').touch()

    expected = pcm.deliver(replay, stereo, start,
                           lambda: daw.poll() is None and 'REPLAY_STOPPED' not in log.read_text(),
                           playback, begin=begin_replay)
    wait(lambda: 'REPLAY_STOPPED' in log.read_text(), seconds+10)
    require(recorder.poll() is None, 'pw-record failed')
    # pw-record on Ubuntu 24.04 exits with 1 on a requested SIGTERM.
    # Only accept that after the complete transport, with no diagnostics.
    recorder.terminate()
    procs.remove(recorder)
    require(recorder.wait(timeout=4) in (0, 1) and diagnostics.stat().st_size == 0,
            'pw-record did not close cleanly: ' + diagnostics.read_text(errors='replace')[-500:])
    wait(lambda: 'TestIO:' not in read('pw-link', '-l'))
    (folder / 'disconnected').touch()
    wait(lambda: daw.poll() is not None, timeout=10, exiting=daw)
    require(daw.returncode == 0 and 'REPLAY_COMPLETE' in log.read_text(),
            'replay failed')
    check_log()
    offset, _ = check_audio(replay.read_bytes(), expected, 8)
    print('Exact stereo replay from reopened session, start frame', offset)


if __name__ == '__main__':
    require(len(sys.argv) == 2 and sys.byteorder == 'little' and os.getuid() != 0,
            'run unprivileged with the PipeWire JACK library directory')
    jack = pipewire_jack(sys.argv[1])
    # Keep both the private JACK server and session in a fresh directory
    # under the user's home. Keep the server path short enough for AF_UNIX.
    with tempfile.TemporaryDirectory(prefix='oa-ardour-', dir=Path.home()) as tmp:
        folder = Path(tmp)
        require(len(os.fsencode(folder / 'pipewire-0-manager')) < 108, 'runtime socket path too long')
        try:
            with ExitStack() as stack:
                run(folder, jack, stack)
        except Exception:
            if (folder / 'session.log').exists():
                print((folder / 'session.log').read_text()[-2000:], file=sys.stderr)
            raise
