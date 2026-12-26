# SPDX-License-Identifier: GPL-2.0-only
"""Opt-in real Ardour 8 record, save, reopen and replay on clocked test PCMs."""
from array import array
import asyncio
import contextlib
import os
from pathlib import Path
import subprocess as sp
import sys
import tempfile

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


async def exercise(root, jack):
    # Exercise RESET, staged START and the mapped bus image under late
    # capture wakeups. No system devices or kernel module are involved.
    run.build(root, worker_lag=512)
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
                                          lambda path: ready.set(), plugins=root))
    try:
        await asyncio.wait_for(ready.wait(), 10)
        env = dict(run.client_env(root), LD_LIBRARY_PATH=str(jack), LANG="C")
        output = root / "monitor.raw"
        for action in ("record", "replay"):
            cmd = [sys.executable, "-B", CLI, "audio", root, "stdbuf", "-oL",
                   os.environ.get("ARDOUR_LUA", "ardour8-lua"), "-X", HERE / "ardour.lua",
                   root, action, ENGINE / "ardour/open_apollo_stereo.lua"]
            app = await asyncio.create_subprocess_exec(*cmd, env=env, cwd=root,
                                                       stdin=sp.DEVNULL, stdout=sp.PIPE)
            try:
                await asyncio.wait_for(record_or_replay(app, action), 22)
            finally:
                if app.returncode is None:
                    app.kill()
                    await app.wait()
            assert not task.done()
            if action == "record":
                data = await asyncio.to_thread(output.read_bytes)
                assert data.count(0) == len(data), "unexpected software monitoring"
                take = await asyncio.to_thread(read_take, root)
                assert 4*RATE < len(take)//2 < 6*RATE
                await asyncio.to_thread(match_take, take, source * 7)
        run.lifecycle(root, True)
        assert take == await asyncio.to_thread(read_take, root)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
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
    if not os.geteuid() or not __debug__ or len(sys.argv) != 2:
        sys.exit("Run unprivileged with the PipeWire JACK library directory")
    jack = pipewire_jack(sys.argv[1])
    with tempfile.TemporaryDirectory(prefix="oa-ardour-", dir="/tmp") as work:
        asyncio.run(exercise(Path(work), jack))
