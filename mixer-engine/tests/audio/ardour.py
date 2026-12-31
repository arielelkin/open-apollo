# SPDX-License-Identifier: GPL-2.0-only
"""Opt-in real Ardour 9.8 record, save, reopen and replay on clocked test PCMs."""
from array import array
import argparse
import asyncio
import cmath
import contextlib
import os
from pathlib import Path
import shutil
import socket
import subprocess as sp
import sys
import tempfile
from unittest.mock import patch

import jack_graph
import run
from run import CLI, ENGINE, HERE, RATE, audio

sys.path.insert(0, str(ENGINE.parent / "driver/tests"))
from ardour_roundtrip import match_take, mono_data, read_take, replay_check, pipewire_jack


async def record_or_replay(app, action, session):
    async for line in app.stdout:
        if line.strip() == ("DONE " + action).encode():
            break
        print(line.decode(errors="replace").strip())
        if session and line.strip() in (b"RECORDING", b"PLAYING"):
            status = await asyncio.to_thread(session.check)
            assert status["sink"]["volume"] == [32768, 32768], status
            assert not any(v["muted"] or v["elsewhere"] for v in status.values()), status
    else:
        raise AssertionError(f"Ardour did not finish {action}")
    assert await app.wait() == 0


def desktop_take(root):
    # Resampled float WAVs need not land on the private path's S32 grid.
    left, right = (array("f", mono_data(root, side)) for side in "LR")
    assert len(left) == len(right), "misaligned stereo take"
    take = array("f", [0]) * (len(left) * 2)
    take[::2], take[1::2] = left, right
    return take


def desktop_audio(samples, label, scale):
    # The desktop follows a separate clock. Check every 100 ms of both
    # sawtooth fundamentals, allowing for rate matching and unknown phase.
    size = RATE // 10
    refs = [[cmath.exp(1j * cmath.tau * hz * i / RATE) for i in range(size)]
            for hz in run.FREQUENCIES]
    for channel in range(2):
        data = samples[channel::2]
        assert bytes(4 * 16) not in data.tobytes(), (label, channel, "silent gap")
        # Include the last partial window by overlapping its predecessor.
        for i in range(0, len(data), size):
            start = min(i, len(data) - size)
            block = data[start:start + size]
            for side, ref in enumerate(refs):
                peak = abs(sum(x * w for x, w in zip(block, ref)))
                level = 2 * peak / (size * scale)
                assert (.56 < level < .71 if side == channel else level < .06), (
                    label, channel, i, side, level)
    print(label, len(samples) // 2, "frames with 221 Hz left, 331 Hz right")


async def desktop_test(root, jack, prefix):
    import oa_desktop

    run.build(root)
    (root / "desktop-pcm").touch()
    user = audio.Supervisor(root / "desktop", lambda: None)
    user.folder.mkdir(mode=0o700)
    owner, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with owner, peer, contextlib.ExitStack() as cleanup:
        cleanup.callback(user.stop)
        # Allow desktop clients to negotiate their own quantum at 48 kHz.
        with patch.object(audio, "SERVER", run.desktop_server()):
            await user.prepare()
        # Give the test policy its usual defaults, unrelated to Apollo.
        for kind, media in (("sink", "Sink"), ("source", "Source/Virtual")):
            await user.command("pw-cli", "create-node", "adapter",
                               "{ factory.name=support.null-audio-sink "
                               f"node.name={oa_desktop.TARGETS[kind]} media.class=Audio/{media} "
                               "audio.position=[FL FR] object.linger=true }")
        session = oa_desktop.Desktop(root, env=user.env, pactl=shutil.which("pactl"),
                                     normal=True, pipewire_prefix=prefix, native=owner)
        await exercise(root, jack, prefix, session, (user.folder, peer))


async def exercise(root, jack, prefix=None, session=None, desktop=None):
    if not session:
        # Exercise RESET, staged START and the mapped bus image under late
        # capture wakeups. No system devices or kernel module are involved.
        run.build(root, worker_lag=512)
        if prefix:
            jack_graph.build(root, jack, prefix / "include")
        (root / "batch-capture").touch()
        (root / "late-playback").touch()
    ready = asyncio.Event()
    # Exercise every recorded frame, including the edges. A silent
    # period outside a single short marker would otherwise go undetected.
    source = run.waveform(RATE, 923)
    frame = array("i", [0]) * (RATE*16)
    frame[::16], frame[1::16] = source[::2], source[1::2]
    with (root / "line.raw").open("xb") as f:
        for _ in range(55):
            frame.tofile(f)
    pcm = run.PCM if session else run.DRIVER_PCM
    task = asyncio.create_task(audio.serve(root, lambda: pcm, lambda: None,
                                          lambda path: ready.set(), plugins=root,
                                          pipewire_prefix=prefix, unity=bool(session), desktop=desktop))
    physical = None
    published = contextlib.ExitStack()
    try:
        await asyncio.wait_for(ready.wait(), 10)
        bus = f"unix:path={root}/bus"
        env = dict(run.client_env(root), LANG="C", DBUS_SYSTEM_BUS_ADDRESS=bus,
                   DBUS_SESSION_BUS_ADDRESS=bus)
        if session:
            await asyncio.to_thread(published.enter_context, session)
            assert {("sink", "oa_monitor"), ("source", "oa_line")} <= session.original.keys()
            await asyncio.to_thread(session.pact, "set-sink-volume", session.names["sink"], "50%")
            await asyncio.to_thread(session.activate)
            # Use only the temporary desktop sockets, bus and empty ALSA
            # configuration. Launch the normal JACK client directly.
            env = dict(session.env, HOME=env["HOME"], LANG="C", LD_LIBRARY_PATH=str(jack),
                       JACK_NO_START_SERVER="1")
            launcher = []
        else:
            launcher = [sys.executable, "-B", CLI, "audio"]
            if prefix:
                launcher.extend(["--jack-libdir", jack])
            else:
                env["LD_LIBRARY_PATH"] = str(jack)
            launcher.append(root)
        # Always keep the test separate from the user's preferences. Exercise
        # fresh defaults on the desktop and the fixed-rate private profile.
        profile = root / "config"
        env["XDG_CONFIG_HOME"] = str(profile)
        settings = profile / "ardour9"
        settings.mkdir(parents=True)
        if prefix and not session:
            shutil.copyfile(ENGINE / "ardour/fixed-rate.xml", settings / "config")
            # Give Ardour a competing physical output, as on a laptop.
            physical = await asyncio.create_subprocess_exec(
                *launcher, root / "links", "physical",
                env=env, cwd=root, stdin=sp.PIPE, stdout=sp.PIPE)
            assert await asyncio.wait_for(physical.stdout.readline(), 4) == b"ready\n"
        output = root / "monitor.raw"
        read = desktop_take if session else read_take
        actions = ("software", "record", "replay") if session else ("record", "replay")
        for action in actions:
            app_env = env
            if action == "software":
                # A profile with software monitoring must get Disk instead
                # of a live mic path. Only create and check this session.
                other = root / "software" / "ardour9"
                other.mkdir(parents=True)
                (other / "config").write_text(
                    '<Ardour><Config><Option name="monitoring-model" '
                    'value="SoftwareMonitoring"/></Config></Ardour>')
                app_env = dict(env, XDG_CONFIG_HOME=str(other.parent))
            cmd = [*launcher, "stdbuf", "-oL",
                   os.environ.get("ARDOUR_LUA", "ardour9-lua"), "-X", HERE / "ardour.lua",
                   root, action, ENGINE / "ardour/open_apollo_stereo.lua", "physical" if physical else "virtual"]
            app = await asyncio.create_subprocess_exec(*cmd, env=app_env, cwd=root,
                                                       stdin=sp.DEVNULL, stdout=sp.PIPE)
            try:
                await asyncio.wait_for(record_or_replay(app, action, session), 22)
            finally:
                if app.returncode is None:
                    app.kill()
                    await app.wait()
            assert not task.done()
            assert physical is None or physical.returncode is None
            if session:
                await asyncio.to_thread(session.check)
            if action == "record":
                data = await asyncio.to_thread(output.read_bytes)
                assert data.count(0) == len(data), "unexpected software monitoring"
                take = await asyncio.to_thread(read, root)
                assert 4*RATE < len(take)//2 < 6*RATE
                if session:
                    await asyncio.to_thread(desktop_audio, take, "Saved take", .5)
                else:
                    await asyncio.to_thread(match_take, take, source * 7)
        run.lifecycle(root, True)
        assert take == await asyncio.to_thread(read, root)
    finally:
        if physical is not None and physical.returncode is None:
            physical.stdin.close()
            try:
                await asyncio.wait_for(physical.wait(), 4)
            except asyncio.TimeoutError:
                physical.kill()
                await physical.wait()
        try:
            await asyncio.to_thread(published.close)
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
    if physical is not None:
        assert physical.returncode == 0, "Competing JACK output did not close cleanly"
    # Read after reaping the writer. A final interrupted idle write
    # can end mid-frame, but even those trailing bytes must be zero.
    raw = output.read_bytes()
    end = len(raw) // 40 * 40
    assert not any(raw[end:])
    data = array("i", raw[:end])
    assert not any(any(data[i::10]) for i in range(2, 10))
    stereo = array("i", [0]) * (len(data)//5)
    stereo[::2], stereo[1::2] = data[::10], data[1::10]
    if session:
        # A single passage, with nothing during recording or the muted
        # pass. Allow clock drift, then exclude Ardour's edge fades.
        assert any(stereo), "silent desktop replay"
        start = next(i for i, v in enumerate(stereo) if v) // 2
        end = len(stereo) // 2 - next(i for i, v in enumerate(reversed(stereo)) if v) // 2
        print("Desktop MON at 50% volume", end - start, "frames")
        assert abs(end - start - len(take) // 2) < 1024, "incomplete or extra playback"
        # Pulse 50% corresponds to 1/8 linear gain.
        desktop_audio(stereo[(start + RATE // 10) * 2:(end - 240) * 2], "MON interior", 2**30 / 8)
    else:
        replay_check(stereo, take, divisor=64)
    print("PASS Ardour stereo template, saved take and replay")


if __name__ == "__main__":
    if not os.geteuid() or not __debug__:
        sys.exit("Run unprivileged with the PipeWire JACK library directory")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("jack_dir", type=Path)
    parser.add_argument("--pipewire-prefix", type=Path)
    parser.add_argument("--desktop", action="store_true",
                        help="use system PipeWire JACK on an isolated desktop with native adapters")
    args = parser.parse_args()
    if args.desktop and not shutil.which("pactl"):
        parser.error("--desktop requires pactl")
    jack = pipewire_jack(args.jack_dir)
    if args.desktop:
        args.pipewire_prefix = args.pipewire_prefix or Path("/usr")
        sys.path.insert(0, str(CLI.parent))
    elif args.pipewire_prefix:
        with tempfile.TemporaryDirectory(prefix="oa-stereo-", dir="/tmp") as work:
            asyncio.run(jack_graph.exercise(Path(work), jack, args.pipewire_prefix))
    with tempfile.TemporaryDirectory(prefix="oa-stereo-", dir="/tmp") as work:
        test = desktop_test if args.desktop else exercise
        asyncio.run(test(Path(work), jack, args.pipewire_prefix))
