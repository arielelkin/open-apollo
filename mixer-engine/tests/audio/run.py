# SPDX-License-Identifier: GPL-2.0-only
"""Run the foreground audio path on simulated ALSA devices only."""
from array import array
import argparse
import asyncio
from collections import Counter
import contextlib
import errno
import fcntl
import json
import math
import os
from pathlib import Path
import select
import shlex
import shutil
import signal
import socket
import subprocess as sp
import sys
import tempfile
import time
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ENGINE = HERE.parents[1]
sys.path.insert(0, str(ENGINE))
import panel_audio as audio

CLI = ENGINE.parent / "tools/oa-daemon-client.py"
RATE = 48000
FREQUENCIES = (221, -331)
# No hw, default, system ALSA configuration, udev monitor or network access.
# The file plugin wraps a local clocked PCM matching the driver's constraints.
PCM = """
pcm.fixture { type oafixture }
pcm.oa_input {
    type file
    slave.pcm fixture
    infile "line.raw"
    file "/dev/null"
    format raw
}
pcm.oa_output {
    type file
    slave.pcm fixture
    file "monitor.raw"
    format raw
}
"""


def waveform(rate, seed):
    # Whole cycles keep phase continuous across the one-second fixture loop.
    # Both frequencies are coprime to each sample rate, so each 24-bit
    # channel has a distinct value at every frame within the second.
    return array("i", (((i * hz * 8388608 // rate + seed) % 8388608 - 4194304) * 256
                       for i in range(rate) for hz in FREQUENCIES))


def converted(samples, rate, scale):
    """Track both independent sawtooth fundamentals through rate conversion."""
    for channel in range(2):
        x = samples[channel::2]
        assert len(x) >= rate * .9, "short converted audio"
        size = int(rate * .8)
        first = (len(x) - size) // 2
        x = x[first:first + size]
        for side, hz in enumerate(FREQUENCIES):
            w = math.tau * hz / rate
            a = sum(v * math.sin(i*w) for i, v in enumerate(x))
            b = sum(v * math.cos(i*w) for i, v in enumerate(x))
            level = 2 * math.hypot(a, b) / (size * scale)
            assert (.59 < level < .68 if side == channel else level < .04), (side, level)


def lifecycle(folder, ready):
    log = (folder / "pcm.calls").read_text().splitlines()
    calls = Counter(log)
    for direction in ("P", "C"):
        for event in ("open", "params", "prepare", "start"):
            n = calls[f"{direction} {event}"]
            assert n == 1 if ready else n <= 1, calls
    if ready:
        late = (folder / "late-playback").exists()
        assert (log.index("C prepare") < log.index("P prepare")) == late, log
        spent = int((folder / "prefill.frames").read_text())
        assert 0 <= spent < 8192 - 2048, f"late playback START at {spent} frames"


def client_env(folder):
    # Start on a different, empty runtime. The CLI must actually route us.
    client = folder / "client"
    client.mkdir(mode=0o700, exist_ok=True)
    return dict(PATH="/usr/bin:/bin", HOME=str(client), XDG_RUNTIME_DIR=str(client),
                PIPEWIRE_RUNTIME_DIR=str(client), ALSA_CONFIG_PATH=str(folder / "no-alsa.conf"))


def client_command(folder, operation, rate):
    # New pw-cat versions try to decode stdin and encode stdout by default.
    # Older versions accept raw pipes directly and reject --raw.
    help_text = sp.check_output([operation, "--help"], env=client_env(folder),
                                stderr=sp.STDOUT, timeout=3)
    raw = ["--raw"] if b"--raw" in help_text else []
    return [sys.executable, "-B", CLI, "audio", folder, operation, *raw,
            "--format=s32", "--rate=" + str(rate), "--channels=2", "--channel-map=FL,FR", "-"]


async def run_client(folder, operation, rate, count):
    env = client_env(folder)
    command = await asyncio.to_thread(client_command, folder, operation, rate)
    record = operation == "pw-record"
    with (folder / f"capture-{count}").open("wb") as out:
        p = await asyncio.create_subprocess_exec(*command, env=env, cwd=folder,
            stdin=sp.DEVNULL if record else sp.PIPE, stdout=out if record else sp.DEVNULL)
        try:
            if record:
                await asyncio.sleep(.2)
                await run_client(folder, "pw-play", rate, f"play-{count}")
                assert p.returncode is None
                p.terminate()
                assert await asyncio.wait_for(p.wait(), 3) in (0, 1)
            else:
                test = waveform(rate, 137)
                # Give pw-play a complete quiet graph period to drain after the
                # last active frame, including a non-period-aligned final write.
                await asyncio.wait_for(p.communicate(test.tobytes() + bytes(4096*8)), 6)
                assert p.returncode == 0
        finally:
            if p.returncode is None:
                p.kill()
                await p.wait()


async def lose_client(folder, task, stall):
    # Kill only our test stream. A stalled graph may stop the session,
    # while a clean client disconnect must leave it running on silence.
    output = folder / "monitor.raw"
    initial = output.stat().st_size
    with tempfile.TemporaryFile(dir=folder) as source:
        source.write(waveform(RATE, 137).tobytes() * 5)
        source.seek(0)
        command = await asyncio.to_thread(client_command, folder, "pw-play", RATE)
        p = await asyncio.create_subprocess_exec(
            *command, stdin=source,
            cwd=folder, env=client_env(folder))
        try:
            with output.open("rb") as sink:
                sink.seek(initial)
                until = time.monotonic() + 3
                while not any(sink.read()):
                    assert not task.done() and p.returncode is None and time.monotonic() < until
                    await asyncio.sleep(.075)
            if stall:
                p.send_signal(signal.SIGSTOP)
                await asyncio.sleep(.85)
        finally:
            if p.returncode is None:
                p.kill()
            await p.wait()
    await asyncio.sleep(.7)
    if stall and task.done():
        assert isinstance(task.exception(), (ValueError, BrokenPipeError, ConnectionResetError))
        return
    assert not task.done(), "losing one client ended the audio session"
    with output.open("rb") as sink:
        sink.seek(-81920 * 4, os.SEEK_END)
        assert not any(sink.read()), "non-silent output after client loss"


async def batched_capture(folder):
    """A second LINE client must get both periods after each late wakeup."""
    command = await asyncio.to_thread(client_command, folder, "pw-record", RATE)
    await asyncio.sleep(.8)
    child = await asyncio.create_subprocess_exec(*command, env=client_env(folder), cwd=folder,
        stdin=sp.DEVNULL, stdout=sp.PIPE)
    try:
        blocks, stamps = [], []
        for _ in range(48):
            blocks.append(await asyncio.wait_for(child.stdout.readexactly(2048 * 8), 3))
            stamps.append(time.monotonic())
            if len(blocks) == 1 and (folder / "late-pair").exists():
                assert "C late-pair" not in (folder / "pcm.calls").read_text().splitlines(), (
                    "recording started after the delayed pair")
    finally:
        if child.returncode is None:
            child.terminate()
        await asyncio.wait_for(child.communicate(), 3)
    # Expect ~21 ms within a pair and ~64 ms between pairs. Allow for
    # scheduler jitter at the observer. An ordinary 43 ms stream must
    # fail too, otherwise a broken fixture could hide the regression.
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    assert sum(g < .008 for g in gaps) < 12, "unpaced capture bursts"
    assert sum(g > .053 for g in gaps) >= 12, "capture did not arrive in pairs"
    expected = waveform(RATE, 923).tobytes() * 4
    offset = expected.find(b"".join(blocks))
    assert offset >= 0 and offset % 8 == 0, "lost batched LINE data"


async def steady(folder, task):
    for i, rate in enumerate((RATE, 44100, RATE)):
        await run_client(folder, "pw-record", rate, i)
        if i == 1:
            # Exercise a gap longer than the usual desktop idle timeout.
            before = (folder / "monitor.raw").stat().st_size
            await asyncio.sleep(7)
            assert (folder / "monitor.raw").stat().st_size > before + 6*RATE*40
        if task.done():
            task.result()
            raise AssertionError("session ended during a client change")
        lifecycle(folder, True)


def check_recording(data):
    # Recording can begin at any point in the repeating one-second input.
    expected = waveform(RATE, 923).tobytes()
    assert len(data) >= len(expected) and len(data) % 8 == 0, "short stereo recording"
    index = (expected * 2).find(data[:256])
    assert 0 <= index < len(expected) and index % 8 == 0, "remixed LINE channels"
    want = (expected * (len(data)//len(expected) + 2))[index:index+len(data)]
    assert data == want, "LINE discontinuity during recording"


def marker(divisor=64):
    playback = waveform(RATE, 137)
    frame = array("i", [0]) * (10 * RATE)
    for side in (0, 1):
        frame[side::10] = array("i", (sample // divisor for sample in playback[side::2]))
    return frame.tobytes()


async def unlink_playback(folder, task):
    """Disconnect both playback links during silence while LINE is rolling."""
    output = folder / "monitor.raw"
    recorded = folder / "capture-unlink"
    env = client_env(folder)

    def cli(*args):
        return sp.check_output([sys.executable, "-B", CLI, "audio", folder, *args], env=env,
                               cwd=folder, stdin=sp.DEVNULL, timeout=3)

    def disconnect():
        graph = json.loads(cli("pw-dump"))
        sink, = [o["id"] for o in graph if o["type"].endswith(":Node")
                 and o["info"]["props"].get("node.name") == "oa_monitor"]
        links = [o["id"] for o in graph if o["type"].endswith(":Link")
                 and o["info"]["input-node-id"] == sink]
        assert len(links) == 2, "expected a stereo playback client"
        for link in links:
            cli("pw-link", "-d", str(link))

    with tempfile.TemporaryFile(dir=folder) as source, recorded.open("xb") as dest:
        source.write(waveform(RATE, 137).tobytes() + bytes(8 * RATE * 9))
        source.seek(0)
        clients = []

        async def advance(path, size):
            until = time.monotonic() + 6
            while path.stat().st_size < size:
                assert not task.done() and time.monotonic() < until, "stream stalled during unlink"
                assert all(p.returncode is None for p in clients)
                await asyncio.sleep(.04)

        try:
            for name, stdin, stdout in (("pw-record", sp.DEVNULL, dest),
                                        ("pw-play", source, sp.DEVNULL)):
                cmd = await asyncio.to_thread(client_command, folder, name, RATE)
                clients.append(await asyncio.create_subprocess_exec(*cmd, env=env, cwd=folder,
                                                                    stdin=stdin, stdout=stdout))
                if name == "pw-record":
                    await advance(recorded, RATE * 8 // 2)
            pattern = marker()
            until = time.monotonic() + 6
            while (begin := (await asyncio.to_thread(output.read_bytes)).find(pattern)) < 0:
                assert time.monotonic() < until and not task.done(), "missing MON marker"
                await asyncio.sleep(.1)
            assert begin % 40 == 0
            end = begin + len(pattern)
            await advance(output, end + 40 * RATE * 3)
            await asyncio.to_thread(disconnect)
            await advance(output, output.stat().st_size + 40 * 16384)
            await advance(recorded, recorded.stat().st_size + 8 * 16384)
            assert all(p.returncode is None for p in clients)
            assert not task.done() and (folder / "ready").exists()
        finally:
            for child in clients:
                if child.returncode is None:
                    child.kill()
                await child.wait()
    check_recording(await asyncio.to_thread(recorded.read_bytes))
    data = await asyncio.to_thread(output.read_bytes)
    assert data.count(0, 0, begin) == begin and data.count(0, end) == len(data) - end


def samples(folder, *, unity=False):
    for i in (0, 2):
        check_recording((folder / f"capture-{i}").read_bytes())
    converted(array("i", (folder / "capture-1").read_bytes()), 44100, 2**30)
    output = array("i", (folder / "monitor.raw").read_bytes())
    # Termination can interrupt the last pipe write. Verify every full frame.
    assert len(output) >= RATE*10*10
    assert all(not any(output[i::10]) for i in range(2, 10)), "unexpected playback lane"
    if not unity:
        assert min(output) >= -(1 << 25) and max(output) <= 1 << 25
    pattern = marker(1 if unity else 64)
    data = output.tobytes()
    first, last = data.find(pattern), data.rfind(pattern)
    assert first >= 0 and last-first > 7*RATE*40, "missing or remixed MON L/R"
    assert first % 40 == last % 40 == 0 and data.count(pattern) == 2, "MON timing"
    assert not any(data[:first]) and not any(data[last+len(pattern):]), "unexpected MON tail"
    middle = array("i", data[first+len(pattern):last])
    start = next(i for i, value in enumerate(middle) if value) // 10
    end = len(middle)//10 - next(i for i, value in enumerate(reversed(middle)) if value)//10
    assert len(middle)//10 - end >= 6*RATE, "expected silence across idle"
    stereo = array("i", [0]) * (2*(end-start))
    for side in (0, 1):
        stereo[side::2] = middle[start*10+side:end*10:10]
    converted(stereo, RATE, 2**30 if unity else 2**24)


async def trial(folder, plugins, fault, *, unity=False):
    ready = asyncio.Event()
    frame = array("i", [2**28]) * (16 * RATE)
    source = waveform(RATE, 923)
    frame[0::16], frame[1::16] = source[0::2], source[1::2]
    block = frame.tobytes()
    with (folder / "line.raw").open("wb") as line:
        for _ in range(30 if fault in (None, "unlink") else 10):
            line.write(block)

    pcm = PCM
    if fault in ("unlink", "late-pair"):
        plugins = folder
        build_clock(folder, worker_lag=512)
        pcm = DRIVER_PCM

    def check():
        if (folder / "fault-panel").exists():
            raise ValueError("injected panel change")

    if fault == "start":
        (folder / "fault-start").touch()
    if fault == "late-pair":
        (folder / "late-pair").touch()
    if fault in ("batched", "unlink", "late-pair"):
        (folder / "batch-capture").touch()
    if fault in (None, "batched", "playback", "bridge", "panel"):
        (folder / "late-playback").touch()
    jobs = []
    launch = audio.Supervisor.launch

    def role(name, args):
        if name != audio.BRIDGE:
            return name
        return args[0][2:] if args[0].startswith("--") else "bridge"

    def track(owner, name, *args, **kw):
        if role(name, args) == "bridge":
            # Exercise partial transfer of both 128 KiB and 80 KiB periods.
            for f in (kw["stdin"], kw["stdout"]):
                fcntl.fcntl(f, fcntl.F_SETPIPE_SZ, 4096)
        process = launch(owner, name, *args, **kw)
        process.role = role(name, args)
        jobs.append(process)
        return process

    async def session():
        with patch.object(audio.Supervisor, "launch", track):
            await audio.serve(folder, lambda: pcm, check, lambda path: ready.set(), plugins=plugins,
                              unity=unity)

    task = asyncio.create_task(session())
    try:
        until = time.monotonic() + 10
        while not ready.is_set() and not task.done():
            assert time.monotonic() < until, "startup timeout"
            await asyncio.sleep(.1)
        if fault != "start":
            if task.done():
                task.result()
            assert ready.is_set()
        if fault is None:
            await steady(folder, task)
            # Newer pw-play can exit while queued periods are still in flight.
            # Observe a full playback buffer after exit before stopping the test.
            output = folder / "monitor.raw"
            end = output.stat().st_size + 8192*40
            deadline = time.monotonic() + 2
            while output.stat().st_size < end:
                assert not task.done() and time.monotonic() < deadline, "playback drain"
                await asyncio.sleep(.05)
        elif fault == "unlink":
            await unlink_playback(folder, task)
            assert not task.done()
        elif fault in ("batched", "late-pair"):
            await batched_capture(folder)
            if fault == "late-pair":
                assert (folder / "pcm.calls").read_text().splitlines().count("C late-pair") == 1
            assert not task.done()
        elif fault in ("client-kill", "client-stall"):
            await lose_client(folder, task, fault == "client-stall")
        else:
            if fault == "watchdog":
                # Deliberately stall only this test process. Check progress
                # stopped before returning control to the supervisor.
                time.sleep(1.3)
                f = folder / "monitor.raw"
                end = f.stat().st_size
                time.sleep(.25)
                assert end == f.stat().st_size, "bridge ran beyond its deadline"
                bridge, = [p for p in jobs if p.role == "bridge"]
                assert bridge.poll() is not None, "supervisor was required to stop the bridge"
            elif fault in ("playback", "capture", "pipewire", "wireplumber", "bridge"):
                child, = [p for p in jobs if p.role == fault and p.poll() is None]
                child.terminate()
            elif fault != "start":
                (folder / f"fault-{fault}").touch()
            try:
                await asyncio.wait_for(asyncio.shield(task), 4)
            except (BrokenPipeError, ConnectionResetError, ValueError) as exc:
                if not task.done():
                    raise
                if fault == "panel":
                    assert str(exc) == "injected panel change", exc
                elif isinstance(exc, ValueError):
                    assert ("exited during the session" in str(exc)
                            or str(exc) in ("lost stereo bridge", "stalled playback")), exc
                if fault in ("start", "stall", "xrun", "gone"):
                    assert "P injected-" + fault in (folder / "pcm.calls").read_text().splitlines()
                if fault.startswith("suspend-"):
                    expected = fault[-1].upper() + " injected-suspend"
                    assert expected in (folder / "pcm.calls").read_text().splitlines()
            else:
                raise AssertionError("missing fault report")
            assert ready.is_set() == (fault != "start")
    finally:
        if not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
    assert all(p.returncode is not None for p in jobs), "session child left behind"
    assert not (folder / "ready").exists()
    lifecycle(folder, ready.is_set())
    if fault is None:
        samples(folder, unity=unity)
    print("PASS", fault or "duplex across idle and rate changes", "unity" if unity else "/64", flush=True)


def reject_invalid_playback(root):
    """Malformed pipe data must stop before even a partial PCM transfer."""
    for label, lane, value, args in (
        ("loud", 0, 2**25+1, ()), ("negative", 1, -(2**31), ()),
        ("extra", 9, 1, ()), ("partial", 0, 0, ()),
        ("unity-extra", 2, -1, ("--unity",)), ("unity-partial", 0, 0, ("--unity",)),
    ):
        folder = root / label
        folder.mkdir(mode=0o700)
        config = folder / "alsa.conf"
        config.write_text("pcm.oa_output { type oafixture }\n")
        (folder / "no-transfer").touch()
        block = array("i", [0]) * (2048*10)
        block[-10+lane] = value
        data = block.tobytes()
        if label.endswith("partial"):
            data = data[:-1]
        result = sp.run([audio.BRIDGE, "--playback", *args], input=data, timeout=4, cwd=folder,
                        env=dict(HOME=str(folder), ALSA_CONFIG_PATH=str(config),
                                 ALSA_PLUGIN_DIR=str(root)), stderr=sp.PIPE)
        assert result.returncode == 1, result
        expected = (f"stage=stdin err={-errno.EPROTO}".encode() if label.endswith("partial")
                    else b"stage=validate")
        assert expected in result.stderr, result.stderr
        calls = (folder / "pcm.calls").read_text().splitlines()
        assert "P prepare" in calls and "P unexpected-transfer" not in calls, calls
        assert "P start" not in calls
        print("PASS reject", label, flush=True)


DRIVER_PCM = """
pcm.oa_input { type oafixture }
pcm.oa_output { type oafixture }
"""


def adapter_stops(root):
    """Distinguish a lost pipe from an ALSA failure without starting a graph."""
    def fixture(label):
        folder = root / f"adapter-{label}"
        folder.mkdir(mode=0o700)
        config = folder / "alsa.conf"
        config.write_text("" if label == "open" else DRIVER_PCM)
        return dict(cwd=folder, stderr=sp.PIPE,
                    env=dict(HOME=str(folder), ALSA_CONFIG_PATH=str(config),
                             ALSA_PLUGIN_DIR=str(root)))

    before = time.monotonic_ns()

    def stopped(result, stage, err, completed=0):
        assert result.returncode == 1, result
        assert result.stderr, result
        line = result.stderr.decode().splitlines()[-1]
        fields, stamp = line.rsplit(" mono_ns=", 1)
        assert before <= int(stamp) <= time.monotonic_ns(), line
        prefix, state, periods = fields.rsplit(" ", 2)
        assert prefix.endswith(f"stage={stage} err={err}"), line
        assert state.startswith("pcm_state=") and periods == f"completed_periods={completed}", line
        assert (state == "pcm_state=unopened") == (stage == "alsa-open"), line
        if stage == "stdin":
            assert state == "pcm_state=PREPARED", line

    for label, stage, err in (("open", "alsa-open", -errno.ENOENT),
                              ("params", "alsa-configure", -errno.EINVAL),
                              ("eof", "stdin", 0), ("xrun", "alsa-write", -errno.EPIPE)):
        options = fixture(label)
        folder = options["cwd"]
        if label in ("params", "xrun"):
            (folder / f"fault-{label}").touch()
        result = sp.run([audio.BRIDGE, "--playback"], input=bytes(2048 * 40), timeout=4,
                        **options)
        stopped(result, stage, err, int(label == "eof"))
        if label == "open":
            continue
        calls = Counter((folder / "pcm.calls").read_text().splitlines())
        assert calls["P open"] == calls["P params"] == calls["P close"] == 1, calls
        assert calls["P prepare"] == (label != "params") and not calls["P start"], calls
        if label == "xrun":
            assert calls["P injected-xrun"] == 1 and b"(XRUN)" in result.stderr, result
        elif label == "eof":
            assert b"(EOF)" in result.stderr, result

    # Fail the second write after the silent desktop prefill. The final PCM
    # worker must distinguish time waiting for samples from time in ALSA.
    options = fixture("pull-xrun")
    folder = options["cwd"]
    (folder / "desktop-pcm").touch()
    parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with parent, child, sp.Popen([audio.BRIDGE, "--desktop-playback"], stdin=child, **options) as p:
        child.close()
        try:
            parent.settimeout(4)
            assert parent.recv(16) == bytes(8)
            released = time.monotonic_ns()
            parent.sendall(bytes(256 * 40))
            assert parent.recv(16) == (1).to_bytes(8, sys.byteorder)
            pulled = time.monotonic_ns()
            (folder / "fault-xrun").touch()
            parent.sendall(bytes(256 * 40))
            _, errors = p.communicate(timeout=4)
        finally:
            if p.poll() is None:
                p.kill()
    stopped(sp.CompletedProcess(p.args, p.returncode, stderr=errors), "alsa-write", -errno.EPIPE, 1)
    pull, stop = errors.decode().splitlines()[-2:]
    assert pull.startswith("oa_output pull "), pull
    timing = dict(field.split("=") for field in pull.split()[2:])
    assert 8192 - 1536 <= int(timing["writable"]) < 8192, pull
    assert (released <= int(timing["prev_write_ns"]) <= int(timing["request_ns"]) <= pulled
            <= int(timing["reply_ns"]) <= int(timing["submit_ns"])
            <= int(stop.rsplit("=", 1)[1])), (pull, stop)
    calls = Counter((folder / "pcm.calls").read_text().splitlines())
    assert calls["P prepare"] == calls["P start"] == calls["P injected-xrun"] == calls["P close"] == 1

    block = array("i", [-(2**31), 2**31 - 1] + [0] * 8) * 2048
    result = sp.run([audio.BRIDGE, "--playback", "--unity"], input=block.tobytes(), timeout=4,
                    **fixture("unity"))
    stopped(result, "stdin", 0, completed=1)
    for role, flag in (("--capture", "--unity"), ("--playback", "--unknown")):
        options = fixture(role)
        result = sp.run([audio.BRIDGE, role, flag], input=b"", stdout=sp.PIPE, timeout=4, **options)
        assert result.returncode == 1 and not (options["cwd"] / "pcm.calls").exists()

    options = fixture("suspend-c")
    (options["cwd"] / "fault-suspend-c").touch()
    result = sp.run([audio.BRIDGE, "--capture"], stdout=sp.PIPE, timeout=4, **options)
    stopped(result, "alsa-read", -errno.ESTRPIPE)
    calls = (options["cwd"] / "pcm.calls").read_text().splitlines()
    assert calls.count("C injected-suspend") == calls.count("C prepare") == 1, calls

    reader, writer = os.pipe()
    os.close(reader)
    with os.fdopen(writer, "wb") as stream:
        result = sp.run([audio.BRIDGE, "--capture"], stdout=stream, timeout=4,
                        **fixture("stdout"))
    stopped(result, "stdout", -errno.EPIPE)
    assert b"XRUN" not in result.stderr, result

    # The supervisor's ordinary SIGTERM must still end a healthy worker quietly.
    with sp.Popen([audio.BRIDGE, "--capture"], stdout=sp.PIPE, **fixture("stop")) as p:
        try:
            assert select.select([p.stdout], [], [], 4)[0] and p.stdout.read(1) == b"\0"
            p.terminate()
            _, errors = p.communicate(timeout=4)
            assert p.returncode == -signal.SIGTERM and not errors, (p.returncode, errors)
        finally:
            if p.poll() is None:
                p.kill()
    print("PASS adapter stops", flush=True)


def build_clock(root, *, worker_lag=None):
    """Optionally exercise the actual driver callbacks in the ALSA test plugin."""
    extra = []
    if worker_lag is not None:
        assert 0 <= worker_lag < 8192
        sys.path.insert(0, str(ENGINE.parent / "driver/tests"))
        from test_twin_mkii_pcm import program
        callbacks = root / "callbacks.c"
        callbacks.write_text(program() + "\n" + (HERE / "driver_pcm.c").read_text())
        extra = ["-DPCM_CLOCK_PLUGIN", f"-DWORKER_LAG={worker_lag}",
                 "-pthread", "-Wno-unused-parameter", "-Wno-unused-function", callbacks]
    so = root / "libasound_module_pcm_oafixture.so"
    flags = shlex.split(sp.check_output(["pkg-config", "--cflags", "--libs", "alsa"], text=True))
    sp.run(["cc", "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror", "-fPIC", "-DPIC",
            "-shared", *extra, HERE / "clock.c", *flags, "-o", so], check=True)
    return so


def build(root, *, worker_lag=None):
    # Exercise the checked-out sources even if a stale bridge is installed.
    audio.BRIDGE = root / "oa-pw-duplex"
    flags = shlex.split(sp.check_output(
        ["pkg-config", "--cflags", "--libs", "libpipewire-0.3 >= 0.3.68", "alsa"], text=True))
    sp.run(["cc", "-O2", "-Wall", "-Wextra", "-Werror", "-std=gnu11",
            ENGINE / "audio/duplex.c", ENGINE / "audio/pcm.c", ENGINE / "audio/desktop.c",
            *flags, "-lm", "-o", audio.BRIDGE],
           check=True)
    build_clock(root, worker_lag=worker_lag)


def desktop_resume(root):
    flags = shlex.split(sp.check_output(
        ["pkg-config", "--cflags", "--libs", "libpipewire-0.3"], text=True))
    test = root / "desktop-freewheel"
    sp.run(["cc", "-O2", "-Wall", "-Wextra", "-Werror", "-std=gnu11",
            HERE / "desktop_freewheel.c", *flags, "-lm", "-o", test], check=True)
    sp.run([test], env=client_env(root), timeout=5, check=True)


def desktop_server():
    """Use the stock timer group and let clients negotiate the quantum."""
    server = audio.SERVER.replace("clock.quantum = 2048", "clock.quantum = 1024")
    server = server.replace("clock.min-quantum = 2048", "clock.min-quantum = 32")
    server = server.replace("node.name = Dummy-Driver",
                            "node.name = Dummy-Driver node.group = pipewire.dummy")
    assert server.count("node.group = pipewire.dummy") == 1
    return server.replace("context.objects = [", """context.objects = [
    { factory = spa-node-factory args = {
        factory.name = support.node.driver
        node.name = Freewheel-Driver node.group = pipewire.freewheel
        priority.driver = 19000 node.freewheel = true
    } }""")


async def desktop_latency(root, mode, prefix, jack=None):
    """Measure LINE to MON through two PipeWire links or a JACK client."""
    import oa_desktop as desktop

    backend = root / mode
    backend.mkdir(mode=0o700)
    line = backend / "line.raw"
    with line.open("xb") as f:
        f.truncate(40 * RATE * 64)
    direct = mode == "direct"
    user = audio.Supervisor(backend if direct else backend / "desktop", lambda: None)
    owner, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    resize = mode == "native-resize"
    freewheel = mode == "native-freewheel"
    native = mode in ("native", "native-late", "native-resize", "native-freewheel")
    if native:
        (backend / "desktop-pcm").touch()
        if mode == "native-late":
            (backend / "late-playback").touch()
            (backend / "batch-capture").touch()
            (backend / "late-pair").touch()
        if jack:
            import jack_graph
            jack_graph.build(backend, jack, prefix / "include")

    def measure():
        session = desktop.Desktop(backend, env=user.env, pactl=shutil.which("pactl"), normal=True,
                                  pipewire_prefix=prefix, native=owner if native else None)
        with contextlib.ExitStack() as cleanup:
            if not direct:
                cleanup.enter_context(session)
            if native:
                session.activate()
            if native and jack:
                env = dict(user.env, LD_LIBRARY_PATH=str(jack), JACK_NO_START_SERVER="1")
                if resize:
                    # Let one client observe ordinary negotiation like a
                    # native app. JACK normally locks the current quantum.
                    env["PIPEWIRE_PROPS"] = "{ node.lock-quantum = false }"
                client = cleanup.enter_context(sp.Popen([backend / "links", "roundtrip"], env=env,
                                                       cwd=backend, stdin=sp.PIPE, stdout=sp.PIPE))
                cleanup.callback(client.kill)
                assert select.select([client.stdout], [], [], 5)[0]
                assert client.stdout.readline().strip() == b"ready"
            else:
                names = desktop.TARGETS if direct else desktop.NAMES
                for side in ("FL", "FR"):
                    session.pipewire("pw-link", f"{names['source']}:capture_{side}",
                                     f"{names['sink']}:playback_{side}")

            # Schedule short stereo pulses after startup. Measure sample
            # indices on the common mock clock, independent of file buffering.
            log = (backend / "pcm.calls").read_text().splitlines()
            origin = {row[0]: int(row.split()[2]) for row in log if " origin " in row}
            assert origin.keys() == {"C", "P"}, "missing PREPARE clock"
            if mode == "native-late":
                assert log.count("C late-pair") == 1, "late wakeup not exercised"
            start = time.monotonic_ns() * RATE // 10**9 - origin["C"] + RATE
            sent = [start + n * RATE for n in range(12 if resize else 3)]
            # Keep both channels active between markers to catch silent gaps.
            # A smooth pulse avoids threshold crossings from resampler ringing.
            # Keep even the peak below the driver fixture's 1/64 limit.
            base = 2**23 if native else 2**25
            pulse = array("i", [base, -base] + [0] * 14) * RATE
            for i in range(128):
                peak = base + round(2 * base * math.sin(math.pi * i / 128)**2)
                pulse[i * 16], pulse[i * 16 + 1] = peak, -peak

            def schedule(frames):
                with line.open("r+b") as f:
                    for frame in frames:
                        f.seek(frame * 64)
                        pulse.tofile(f)

            schedule(sent)
            output = backend / "monitor.raw"
            deadline = time.monotonic() + len(sent) + 4

            def wait_until(frame):
                while output.stat().st_size < frame * 40:
                    assert (backend / "ready").exists() and time.monotonic() < deadline
                    time.sleep(.025)

            if native and jack:
                # Switch clocks in a quiet gap. Inject other events
                # well inside the continuous stereo signal.
                wait_until(start + (3 * RATE + RATE // 4 if freewheel else RATE // 2))
                if freewheel:
                    # Preserve every connection through the JACK clock switch.
                    def switch(op, expected):
                        client.stdin.write(op)
                        client.stdin.flush()
                        # PipeWire 1.0 can wait for its 10-second freewheel
                        # timer before completing the first cycle.
                        assert select.select([client.stdout], [], [], 13)[0], expected
                        assert client.stdout.readline().strip() == expected

                    links = set(session.desktop_links())
                    switch(b"f", b"freewheel")
                    assert set(session.desktop_links()) == links
                    # Supply real PCM data during the pause. It must not be
                    # queued for playback after returning to wall time.
                    during = output.stat().st_size // 40 + RATE // 2
                    schedule([during])
                    deadline = time.monotonic() + 4
                    wait_until(during + RATE + RATE // 4)
                    switch(b"r", b"realtime")
                    assert set(session.desktop_links()) == links
                    after = output.stat().st_size // 40 + RATE
                    sent.extend(after + n * RATE for n in range(3))
                    schedule(sent[3:])
                    deadline = time.monotonic() + 7
                elif resize:
                    # A second app plays silence and exits. Forcing the
                    # server quantum would instead restart the whole graph.
                    sp.run(["pw-play", "--latency", "512", "--target", desktop.NAMES["sink"],
                            "--format", "s16", "--rate", str(RATE), "--channels", "2", "-"],
                           input=bytes(4 * RATE * 7), cwd=backend, env=user.env,
                           timeout=10, check=True)
                else:
                    (backend / ("delay-active" if mode == "native-late" else "delay-output")).touch()
            wait_until(sent[-1] + 2 * RATE)
            if not direct:
                session.check()
            if native and jack and not resize and not freewheel:
                marker = "C late-active" if mode == "native-late" else "P late-output"
                assert (backend / "pcm.calls").read_text().splitlines().count(marker) == 1
            if native and jack:
                response, _ = client.communicate(b"q", timeout=5)
                assert client.returncode == 0
                quantum, *ranges, smallest, largest = map(int, response.split())
                print("JACK", quantum, ranges, "block sizes", smallest, largest)
                if resize:
                    assert (smallest, largest, quantum) == (512, 1024, 1024)
                else:
                    assert smallest == largest == quantum
                assert len(ranges) == 8 and ranges[:4] == ranges[4:] and min(ranges) > 0
            with output.open("rb") as f:
                data = array("i", f.read((sent[-1] + 2 * RATE) * 40))
            assert not any(data[:8192 * 10]), "audible startup ring"
            assert all(not any(data[lane::10]) for lane in range(2, 10)), "unexpected output"
            if freewheel:
                quiet = start + 3 * RATE + RATE // 5
                assert not any(data[quiet * 10:sent[3] * 10]), (
                    "freewheel output or stale input reached MON")
            received = []
            for i, sample in enumerate(data[::10]):
                if sample > 2 * base and (not received or i - received[-1] > 2048):
                    assert data[i * 10 + 1] < -2 * base, "missing right channel"
                    received.append(i)
            assert len(received) == len(sent), (mode, sent, received)
            rising = next(i for i, sample in enumerate(pulse[::16]) if sample > 2 * base)
            delay = [b + origin["P"] - a - rising - origin["C"] for a, b in zip(sent, received)]
            assert min(delay) > 0
            trains = [received[:3], received[3:]] if freewheel else [received]
            gaps = [i for train in trains for i in range(train[0] * 10, train[-1] * 10, 10)
                    if data[i] < base // 8 or data[i + 1] > -(base // 8)]
            silent = sum(data[i] == data[i + 1] == 0 for i in gaps)
            print(mode, delay, "frames", [round(n * 1000 / RATE, 1) for n in delay], "ms",
                  len(gaps), "low-level frames,", silent, "silent", flush=True)
            assert not gaps, (mode, "stereo gaps", len(gaps))
            if native and jack:
                # The fixture can batch two capture periods and wake
                # playback on either side of a period boundary. A whole
                # extra 1,024-frame graph cycle must not go unnoticed.
                tolerance = 3 * audio.DESKTOP_FRAMES
                lo, hi = ranges[0] + ranges[2], ranges[1] + ranges[3]
                assert lo - tolerance <= min(delay) <= max(delay) <= hi + tolerance, (
                    "JACK latency disagrees with marker positions", delay, ranges)

    try:
        if not direct:
            user.folder.mkdir(mode=0o700)
            server = desktop_server() if native else audio.SERVER.replace("2048", "1024")
            with patch.object(audio, "SERVER", server):
                await user.prepare()
        ready = asyncio.Event()
        task = asyncio.create_task(audio.serve(backend, lambda: DRIVER_PCM if native else PCM, lambda: None,
                                               lambda _: ready.set(), plugins=root,
                                               desktop=(user.folder, peer) if native else None,
                                               pipewire_prefix=prefix, unity=True))
        try:
            await user.wait(lambda: ready.is_set() or task.done(), "fake duplex", timeout=10)
            if task.done():
                task.result()
            await asyncio.to_thread(measure)
            assert not task.done()
            lifecycle(backend, True)
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
    finally:
        user.stop()
        owner.close()
        peer.close()


def main():
    if os.geteuid() == 0 or not __debug__:
        sys.exit("Run unprivileged with Python checks enabled")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--desktop-latency", action="store_true",
                        help="measure the direct and desktop LINE to MON delay with mock PCMs")
    parser.add_argument("--pipewire-prefix", type=Path)
    parser.add_argument("--desktop-jack", type=Path,
                        help="exercise the Console route through this PipeWire JACK library")
    args = parser.parse_args()
    if args.pipewire_prefix and not args.desktop_latency:
        parser.error("--pipewire-prefix requires --desktop-latency")
    if args.desktop_latency and not shutil.which("pactl"):
        parser.error("--desktop-latency requires pactl")
    if args.desktop_jack and not args.desktop_latency:
        parser.error("--desktop-jack requires --desktop-latency")
    with tempfile.TemporaryDirectory(prefix="oa-stereo-" if args.desktop_jack else "oa-test-",
                                     dir="/tmp") as work:
        root = Path(work)
        build(root, worker_lag=512 if args.desktop_jack else None)
        if args.desktop_latency:
            sys.path.insert(0, str(CLI.parent))
            if args.desktop_jack:
                sys.path.insert(0, str(ENGINE.parent / "driver/tests"))
                from ardour_roundtrip import pipewire_jack
                args.desktop_jack = pipewire_jack(args.desktop_jack)
                desktop_resume(root)
                modes = ("native", "native-late", "native-resize", "native-freewheel")
                args.pipewire_prefix = args.pipewire_prefix or Path("/usr")
            else:
                modes = ("direct", "desktop")
            for mode in modes:
                asyncio.run(desktop_latency(root, mode, args.pipewire_prefix, args.desktop_jack))
            return
        reject_invalid_playback(root)
        adapter_stops(root)
        (root / "unity").mkdir(mode=0o700)
        asyncio.run(trial(root / "unity", root, None, unity=True))
        for fault in (None, "batched", "late-pair", "unlink", "start", "stall", "xrun", "gone", "panel", "watchdog",
                      "playback", "capture", "wireplumber", "pipewire", "bridge",
                      "suspend-p", "suspend-c", "client-kill", "client-stall"):
            path = root / (fault or "steady")
            path.mkdir(mode=0o700)
            asyncio.run(trial(path, root, fault))


if __name__ == "__main__":
    main()
