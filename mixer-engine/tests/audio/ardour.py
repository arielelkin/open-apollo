# SPDX-License-Identifier: GPL-2.0-only
"""Opt-in real Ardour 8 record, save, reopen and replay on clocked test PCMs."""
from array import array
import argparse
import asyncio
import contextlib
import os
from pathlib import Path
import shutil
import subprocess as sp
import sys
import tempfile

import jack_graph
import run
from run import CLI, ENGINE, HERE, RATE, audio

sys.path.insert(0, str(ENGINE.parent / "driver/tests"))
from ardour_roundtrip import match_take, read_take, replay_check, pipewire_jack


async def record_or_replay(app, action):
    async for line in app.stdout:
        if line.strip() == ("DONE " + action).encode():
            break
        else:
            print(line.decode(errors="replace").strip())
    else:
        raise AssertionError(f"Ardour did not finish {action}")
    assert await app.wait() == 0


async def exercise(root, jack, prefix=None):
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
    task = asyncio.create_task(audio.serve(root, lambda: run.DRIVER_PCM, lambda: None,
                                          lambda path: ready.set(), plugins=root,
                                          pipewire_prefix=prefix))
    physical = None
    try:
        await asyncio.wait_for(ready.wait(), 10)
        env = dict(run.client_env(root), LANG="C")
        options = []
        if prefix is None:
            env["LD_LIBRARY_PATH"] = str(jack)
        else:
            options = ["--jack-libdir", jack]
            # Use the same isolated fixed-rate profile as the GUI. A JACK
            # self-link to the master can otherwise leak audio before play.
            profile = root / "config"
            env["XDG_CONFIG_HOME"] = str(profile)
            settings = profile / "ardour8"
            settings.mkdir(parents=True)
            shutil.copyfile(ENGINE / "ardour/fixed-rate.xml", settings / "config")
            # Give Ardour a competing physical output, as on a laptop.
            physical = await asyncio.create_subprocess_exec(
                sys.executable, "-B", CLI, "audio", *options, root, root / "links", "physical",
                env=env, cwd=root, stdin=sp.PIPE, stdout=sp.PIPE)
            assert await asyncio.wait_for(physical.stdout.readline(), 4) == b"ready\n"
        output = root / "monitor.raw"
        for action in ("record", "replay"):
            cmd = [sys.executable, "-B", CLI, "audio", *options, root, "stdbuf", "-oL",
                   os.environ.get("ARDOUR_LUA", "ardour8-lua"), "-X", HERE / "ardour.lua",
                   root, action, ENGINE / "ardour/open_apollo_stereo.lua", "physical" if physical else "virtual"]
            app = await asyncio.create_subprocess_exec(*cmd, env=env, cwd=root,
                                                       stdin=sp.DEVNULL, stdout=sp.PIPE)
            try:
                await asyncio.wait_for(record_or_replay(app, action), 22)
            finally:
                if app.returncode is None:
                    app.kill()
                    await app.wait()
            assert not task.done()
            assert physical is None or physical.returncode is None
            if action == "record":
                data = await asyncio.to_thread(output.read_bytes)
                assert data.count(0) == len(data), "unexpected software monitoring"
                take = await asyncio.to_thread(read_take, root)
                assert 4*RATE < len(take)//2 < 6*RATE
                await asyncio.to_thread(match_take, take, source * 7)
        run.lifecycle(root, True)
        assert take == await asyncio.to_thread(read_take, root)
    finally:
        if physical is not None and physical.returncode is None:
            physical.stdin.close()
            try:
                await asyncio.wait_for(physical.wait(), 4)
            except asyncio.TimeoutError:
                physical.kill()
                await physical.wait()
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
    replay_check(stereo, take, divisor=64)
    print("PASS Ardour stereo template, saved take and replay")


if __name__ == "__main__":
    if not os.geteuid() or not __debug__:
        sys.exit("Run unprivileged with the PipeWire JACK library directory")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("jack_dir", type=Path)
    parser.add_argument("--pipewire-prefix", type=Path)
    args = parser.parse_args()
    jack = pipewire_jack(args.jack_dir)
    if args.pipewire_prefix:
        with tempfile.TemporaryDirectory(prefix="oa-stereo-", dir="/tmp") as work:
            asyncio.run(jack_graph.exercise(Path(work), jack, args.pipewire_prefix))
    with tempfile.TemporaryDirectory(prefix="oa-stereo-", dir="/tmp") as work:
        asyncio.run(exercise(Path(work), jack, args.pipewire_prefix))
