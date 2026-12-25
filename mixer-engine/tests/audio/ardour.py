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
from ardour_roundtrip import check_take


async def record_or_replay(app, action, root, source):
    output = root / "monitor.raw"
    async for line in app.stdout:
        if line.strip() == b"RECORDING":
            # Supply a single stereo marker well inside the take.
            # Only the test ALSA plugin reads this private file.
            frame = array("i", [0]) * (RATE*16)
            frame[::16], frame[1::16] = source[::2], source[1::2]
            with (root / "line.raw").open("r+b") as f:
                f.seek((output.stat().st_size//40 + RATE)*64)
                frame.tofile(f)
        elif line.strip() == ("DONE " + action).encode():
            break
        else:
            print(line.decode(errors="replace").strip())
    else:
        raise AssertionError(f"Ardour did not finish {action}")
    assert await app.wait() == 0


async def exercise(root, jack):
    run.build(root)
    ready = asyncio.Event()
    with (root / "line.raw").open("xb") as f:
        f.truncate(55*RATE*64)
    task = asyncio.create_task(audio.serve(root, lambda: run.PCM, lambda: None,
                                          lambda path: ready.set(), plugins=root))
    try:
        await asyncio.wait_for(ready.wait(), 10)
        env = dict(run.client_env(root), LD_LIBRARY_PATH=str(jack), LANG="C")
        source = run.waveform(RATE, 923)
        output = root / "monitor.raw"
        for action in ("record", "replay"):
            cmd = [sys.executable, "-B", CLI, "audio", root, "stdbuf", "-oL",
                   os.environ.get("ARDOUR_LUA", "ardour8-lua"), "-X", HERE / "ardour.lua",
                   root, action, ENGINE / "ardour/open_apollo_stereo.lua"]
            app = await asyncio.create_subprocess_exec(*cmd, env=env, cwd=root,
                                                       stdin=sp.DEVNULL, stdout=sp.PIPE)
            try:
                await asyncio.wait_for(record_or_replay(app, action, root, source), 22)
            finally:
                if app.returncode is None:
                    app.kill()
                    await app.wait()
            assert not task.done()
            if action == "record":
                data = await asyncio.to_thread(output.read_bytes)
                assert data.count(0) == len(data), "unexpected software monitoring"
                offset, length = await asyncio.to_thread(check_take, root, source)
                assert RATE < offset < length - RATE and 4*RATE < length < 6*RATE
        run.lifecycle(root, True)
        stereo = array("i", [0]) * (RATE*10)
        for side in range(2):
            stereo[side::10] = array("i", (v//64 for v in source[side::2]))
        data = await asyncio.to_thread(output.read_bytes)
        start = data.find(stereo.tobytes())
        assert start >= 0 and start % 40 == 0, "missing or altered replay"
        assert data.count(0, 0, start) == start, "unexpected output before replay"
        end = start + RATE*40
        assert data.count(0, end) == len(data) - end, "unexpected output after replay"
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    print("PASS Ardour stereo template, saved take and replay")


if __name__ == "__main__":
    if not os.geteuid() or not __debug__ or len(sys.argv) != 2:
        sys.exit("Run unprivileged with the PipeWire JACK library directory")
    jack = Path(sys.argv[1]).resolve(strict=True)
    assert (jack / "libjack.so.0").is_file()
    with tempfile.TemporaryDirectory(prefix="oa-ardour-", dir="/tmp") as work:
        asyncio.run(exercise(Path(work), jack))
