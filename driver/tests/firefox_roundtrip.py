# SPDX-License-Identifier: GPL-2.0-only
"""Opt-in real Firefox transport check on a private 48 kHz PipeWire graph."""
from array import array
import base64
import errno
from contextlib import ExitStack
import io
import json
import math
import os
from pathlib import Path
import shutil
import socket
import subprocess as sp
import sys
import tempfile
import time
import wave

from ardour_roundtrip import HERE, require, stop
import stereo_pcm as pcm
from test_twin_mkii_pcm import build_desktop

RATE = 48000
SINK = 'VirtualTwin'
PREFS = {
    'browser.dom.window.dump.enabled': True, 'browser.shell.checkDefaultBrowser': False,
    'browser.startup.page': 0, 'browser.startup.homepage': 'about:blank',
    'browser.newtabpage.enabled': False, 'browser.aboutwelcome.enabled': False,
    'browser.startup.firstrunSkipsHomepage': True, 'browser.tabs.warnOnClose': False,
    'media.cubeb.backend': 'pulse', 'media.autoplay.default': 0,
    'media.autoplay.block-webaudio': False, 'media.cubeb.force_sample_rate': RATE,
    'datareporting.healthreport.uploadEnabled': False, 'app.update.auto': False,
    'network.captive-portal-service.enabled': False, 'network.connectivity-service.enabled': False,
    'network.proxy.type': 1, 'network.proxy.http': '127.0.0.1', 'network.proxy.http_port': 1,
    'network.proxy.ssl': '127.0.0.1', 'network.proxy.ssl_port': 1,
    'network.dns.disablePrefetch': True, 'network.prefetch-next': False,
    'gfx.webrender.software': True, 'layers.acceleration.disabled': True,
    'dom.ipc.processPrelaunch.enabled': False, 'browser.newtab.preload': False,
}


def phrase():
    """Short stereo chords with a distinct envelope and notes on each side."""
    samples = array('h')
    for left, right in ((220, 329), (196, 293), (174, 261), (165, 247)):
        for n in range(RATE):
            amp = min(1., n/480, (RATE-n-1)/480) * (1 - .5*n/RATE)
            for hz in (left, right):
                t = math.tau * n * hz / RATE
                samples.append(round(amp * (8000 * math.sin(t) + 3000 * math.sin(2*t))))
    return samples.tobytes()


def page(folder, stereo):
    require(len(stereo) == RATE*4*4, 'expected a four-second stereo S16 phrase')
    stream = io.BytesIO()
    with wave.open(stream, 'wb') as wav:
        wav.setparams((2, 2, RATE, 0, 'NONE', ''))
        wav.writeframes(stereo * 3)
    (folder / 'audio.js').write_text('const pcm = Uint8Array.from(atob("' +
        base64.b64encode(stream.getvalue()).decode() + '"), c => c.charCodeAt(0));')
    shutil.copyfile(HERE.parent / 'firefox/play.html', folder / 'play.html')
    profile = folder / 'profile'
    profile.mkdir()
    (profile / 'user.js').write_text(''.join(f'user_pref("{k}", {json.dumps(v)});\n'
                                            for k, v in PREFS.items()))
    return profile


def private_env(folder):
    config = folder / 'desktop.conf'
    config.write_text((HERE / 'solo.conf').read_text().replace('context.modules = [', '''
stream.properties = {
    adapter.auto-port-config = { mode = dsp monitor = false position = preserve }
    node.autoconnect = false
}
context.modules = [
    { name = libpipewire-module-protocol-pulse args = {
        server.address = [ "unix:native" ]
    } }''').replace('context.objects = [', '''context.objects = [
    { factory = metadata args = { metadata.name = default } }'''))
    (folder / 'alsa.conf').touch()
    (folder / 'client.conf').write_text('autospawn = no\n')
    return dict(PATH='/usr/bin:/bin', HOME=str(folder), TMPDIR=str(folder),
                XDG_RUNTIME_DIR=str(folder), PIPEWIRE_RUNTIME_DIR=str(folder),
                PIPEWIRE_REMOTE='pipewire-0', PULSE_RUNTIME_PATH=str(folder / 'pulse'),
                PULSE_SERVER='unix:' + str(folder / 'pulse/native'), PULSE_SINK=SINK,
                PULSE_CLIENTCONFIG=str(folder / 'client.conf'), ALSA_CONFIG_PATH=str(folder / 'alsa.conf'),
                MOZ_HEADLESS='1', MOZ_CRASHREPORTER_DISABLE='1', LIBGL_ALWAYS_SOFTWARE='1')


def require_offline():
    """Require the caller to isolate the browser before launch."""
    for family in (socket.AF_INET, socket.AF_INET6):
        try:
            with socket.socket(family):
                raise RuntimeError('run in an offline service with only UNIX and NETLINK sockets')
        except OSError as err:
            require(err.errno in (errno.EPERM, errno.EAFNOSUPPORT, errno.EACCES), str(err))


def run(folder, browser, stack, stereo, linked=None):
    """Call linked() with the private stereo capture before starting media."""
    require(os.getuid() != 0 and sys.byteorder == 'little', 'run as a normal user on little endian Linux')
    require(folder.resolve() == folder and folder.stat().st_uid == os.getuid()
            and not folder.stat().st_mode & 0o077 and not any(folder.iterdir()),
            'use a private empty runtime directory')
    require_offline()
    profile = page(folder, stereo)
    env = private_env(folder)
    log = folder / 'session.log'
    output = stack.enter_context(log.open('wb'))
    procs = []

    def start(*args, stdout=output, stderr=output):
        p = sp.Popen(args, env=env, cwd=folder, stdin=sp.DEVNULL, stdout=stdout, stderr=stderr)
        procs.append(p)
        stack.callback(stop, p)
        return p

    def read(*args):
        return sp.check_output(args, cwd=folder, env=env, timeout=4, text=True, stderr=output)

    def wait(fn, what, timeout=20):
        end = time.monotonic() + timeout
        while not fn():
            require('OA failure' not in log.read_text(errors='replace'), 'browser reported failure')
            require(all(p.poll() is None for p in procs), 'lost a child during ' + what)
            require(time.monotonic() < end, 'timeout waiting for ' + what)
            time.sleep(.1)

    start('pipewire', '-c', folder / 'desktop.conf')
    wait(lambda: (folder / 'pipewire-0').is_socket() and
         (folder / 'pulse/native').is_socket(), 'private server')
    nodes = read('pw-cli', 'ls', 'Node')
    require(nodes.count('node.name') == 1 and 'Dummy-Driver' in nodes, nodes)
    capture = folder / 'stereo.s32'
    errors = folder / 'capture.log'
    recorder = start('pw-record', '--target=0', '--rate=48000', '--format=s32',
                     '--channels=2', '--channel-map=FL,FR',
                     '--properties={ media.class = Audio/Sink node.name = VirtualTwin '
                     'node.virtual = true node.always-process = true node.autoconnect = false '
                     'adapter.auto-port-config = { mode = dsp monitor = false position = preserve } }',
                     '-', stdout=stack.enter_context(capture.open('wb')),
                     stderr=stack.enter_context(errors.open('wb')))
    wait(lambda: SINK + ':playback_FR' in read('pw-link', '-i'), 'stereo sink')
    read('pw-metadata', '-n', 'default', '0', 'default.audio.sink',
         json.dumps({'name': SINK}), 'Spa:String:JSON')
    start(browser, '--headless', '--no-remote', '--profile', profile,
          (folder / 'play.html').as_uri())
    # A suspended stream cannot complete AudioContext.resume() until
    # the private sink is linked and pulling both ports.
    wait(lambda: ':output_FR' in read('pw-link', '-o'), 'browser output', 75)
    outlets = read('pw-link', '-o').splitlines()
    require(len(outlets) == 2 and not read('pw-link', '-l').strip(), outlets)
    for side in ('FL', 'FR'):
        port, = [name for name in outlets if name.endswith(':output_' + side)]
        read('pw-link', port, SINK + ':playback_' + side)
    links = read('pw-link', '-l')
    require(links.count('|->') == 2 and links.count(SINK + ':') == 4 and
            'alsa.' not in read('pw-cli', 'ls', 'Node'), links)
    print(links, flush=True)
    wait(lambda: 'OA ready' in log.read_text(errors='replace'), 'Firefox audio clock', 105)
    offset = capture.stat().st_size
    require(offset % 8 == 0 and offset >= RATE*8, 'no complete preroll')
    with capture.open('rb') as src:
        remaining = offset
        while remaining:
            block = src.read(min(remaining, 1 << 20))
            require(block and not any(block), 'unexpected audio before playback')
            remaining -= len(block)
    if linked is not None:
        linked(capture, offset)
    ready = folder / 'ready.js'
    ready.write_text('window.linked = true;')
    ready.rename(folder / 'linked.js')
    wait(lambda: 'OA complete' in log.read_text(errors='replace'), 'two resumes and completion', 60)
    require(read('pw-link', '-l') == links, 'browser or links changed')
    require(recorder.poll() is None, 'recorder exited')
    recorder.terminate()
    require(recorder.wait(timeout=4) in (0, 1) and not errors.stat().st_size,
            'recorder error ' + errors.read_text(errors='replace')[-1000:])
    events = [line for line in log.read_text(errors='replace').splitlines() if 'OA ' in line]
    print(events, flush=True)
    require(sum('OA paused ' in line for line in events) == 2, 'missing pause events')
    with capture.open('rb') as src:
        src.seek(offset)
        return src.read()


def verify(data, stereo):
    """Match every playing frame, allowing one render quantum at each resume.

    Firefox produces float audio. Recover the original S16 precision after
    the private server converts to S32. The two gaps must be digital zero.
    The host PCM fixture below uses the actual S32 recording unmodified.
    """
    require(len(data) % 8 == 0 and 16*RATE <= len(data)//8 <= 23*RATE,
            'unexpected browser recording length')
    require(len(stereo) == RATE*4*4 and any(stereo), 'invalid stereo phrase')
    rendered = array('h', ((x+32768) >> 16 for x in memoryview(data).cast('i'))).tobytes()
    # Split on at least 250 ms of exact digital silence. Use both raw lanes.
    spans = []
    first = last = None
    for frame, pair in enumerate(memoryview(data).cast('Q')):
        if pair:
            if first is None or frame-last > RATE//4:
                if first is not None:
                    spans.append((first, last+1))
                first = frame
            last = frame
    if first is not None:
        spans.append((first, last+1))
    require(len(spans) == 3, 'missing pause or unexpected audio')
    reference = stereo * 3
    previous = 0
    jumps = []
    for i, (beg, end) in enumerate(spans):
        require(end-beg >= 2*RATE, 'truncated playback interval')
        if i:
            gap = beg - spans[i-1][1]
            require(1.75*RATE <= gap <= 2.25*RATE,
                    f'wrong pause duration at resume {i}: {gap} frames at {RATE} Hz')
        # Locate a central quarter-second, then compare the entire interval.
        # The source repeats every four seconds, so restrict the search to
        # the neighborhood of the previous stop in the original recording.
        middle = (end-beg)//2
        marker = rendered[4*(beg+middle):4*(beg+middle+RATE//4)]
        lo = max(0, previous + middle - 128)
        hi = previous + middle + 128 + RATE//4
        found = reference.find(marker, lo*4, hi*4)
        require(found >= 0 and found % 4 == 0, 'missing stereo marker')
        begin = found//4 - middle
        stop = begin + end - beg
        require(0 <= begin < stop <= 12*RATE and
                rendered[4*beg:4*end] == reference[4*begin:4*stop],
                'dropped, repeated or altered music frame')
        if i:
            jumps.append(begin - previous)
            require(abs(jumps[-1]) <= 128, 'resume discontinuity')
        else:
            require(not any(reference[:4*begin]), 'lost beginning')
        if i < 2:
            require(abs(stop - (3+4*i)*RATE) <= .6*RATE, 'pause at wrong point')
        previous = stop
    require(not any(reference[4*previous:]), 'lost end')
    print('Exact playing intervals', spans, 'resume offsets in frames', jumps, flush=True)
    return spans, jumps


def desktop(folder, data):
    """Exercise the production PCM callbacks with every mapped browser frame."""
    exe = build_desktop(folder)
    size = pcm.BLOCK*8
    mapped = b''.join(pcm.playback(data[i:i+size]) for i in range(0, len(data), size))
    sp.run([exe, 'desktop', str(len(data)//8)], input=mapped, timeout=60, check=True)
    print('Verified', len(data)//8, 'frames across both pauses and final ring clear')


if __name__ == '__main__':
    require(len(sys.argv) == 2, 'pass the path to the standalone Firefox executable')
    browser = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        folder = Path(tmp)
        try:
            audio = phrase()
            captured = run(folder, browser, stack, audio)
            verify(captured, audio)
            desktop(folder, captured)
        except Exception:
            if (folder / 'session.log').exists():
                log = (folder / 'session.log').read_text(errors='replace')
                print([line for line in log.splitlines() if 'OA ' in line], file=sys.stderr)
                print(log[-1200:], file=sys.stderr)
            raise
