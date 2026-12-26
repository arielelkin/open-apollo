# SPDX-License-Identifier: GPL-2.0-only
"""Vary a silent JACK client while a second client sends a stereo counter."""
from array import array
import asyncio
from contextlib import ExitStack, suppress
import json
import select
import signal
import subprocess as sp
import sys
import time

import run

METHODS = ("per-link", "persistent", "close", "lost-client")


def build(root, jack, include):
    (root / "link-test-only").touch(exist_ok=False)
    sp.run(["cc", "-Wall", "-Wextra", "-Werror", "-O2", "-I" + str(include),
            run.HERE / "jack_graph.c", jack / "libjack.so.0",
            "-Wl,-rpath-link," + str(jack), "-o", root / "links"], check=True)


def check_links(snapshot):
    nodes = {o["id"]: o["info"]["props"] for o in snapshot if o["type"].endswith(":Node")}
    sink, = [k for k, v in nodes.items() if v.get("node.name") == "oa_monitor"]
    for name in ("qa_reference", "qa_silence"):
        sender, = [k for k, v in nodes.items() if v.get("node.name") == name]
        assert nodes[sender].get("node.async") is True, name
        links = [o["info"] for o in snapshot if o["type"].endswith(":Link")
                 and o["info"]["output-node-id"] == sender]
        assert len(links) == 2 and all(link["input-node-id"] == sink
                                       and link["props"].get("link.async") is True
                                       for link in links), (name, links)


def drive(root, jack, mark, method="lost-client", count=1, check=lambda: None):
    """Run on a worker thread. mark() counts observed stereo frames."""
    assert __debug__ and method in METHODS and 1 <= count <= 100
    assert (root / "link-test-only").is_file() and (root / "ready").is_file()
    cli = [sys.executable, "-B", run.CLI, "audio"]
    env = run.client_env(root)

    def command(*args):
        check()
        return sp.check_output([*cli, root, *args], env=env, cwd=root,
                               stdin=sp.DEVNULL, timeout=4)

    def send(child, key):
        check()
        child.stdin.write(key)
        child.stdin.flush()
        assert select.select([child.stdout], [], [], 4)[0] and child.stdout.read(1) == key, (
            key, child.poll())

    def progress(periods):
        target = mark() + periods * 2048
        limit = time.monotonic() + 4
        while mark() < target:
            check()
            assert (root / "ready").is_file() and time.monotonic() < limit, "playback stalled"
            time.sleep(.01)
        return mark()

    with ExitStack() as stack:
        def start(role):
            p = stack.enter_context(sp.Popen(
                [*cli, "--jack-libdir", jack, root, root / "links", role],
                cwd=root, stdin=sp.PIPE, stdout=sp.PIPE, env=env))
            stack.callback(p.kill)
            return p

        ref = start("reference")
        send(ref, b"c")
        begin = progress(12)
        child = start("silent")
        for i in range(1 if method == "lost-client" else count):
            send(child, b"c")
            if not i:
                check_links(json.loads(command("pw-dump")))
            # Sweep link removal across the hardware period in stress runs.
            if method == "lost-client":
                send(child, b"b")  # acknowledgement comes from inside process()
                child.kill()
                assert child.wait(4) == -signal.SIGKILL
                break
            time.sleep(.052 + (i * 17 % 43) / 1000)
            if method == "per-link":
                for port, side in zip("LR", ("FL", "FR")):
                    command("pw-link", "-d", f"qa_silence:{port}", f"oa_monitor:playback_{side}")
            else:
                send(child, b"d" if method == "persistent" else b"e")
            time.sleep(.06)
        if method in ("per-link", "persistent"):
            send(child, b"e")
        if method != "lost-client":
            child.stdin.close()
            assert child.wait(4) == 0
        end = progress(21)  # longer than the clock timeout and the hardware ring
        send(ref, b"d")
        send(ref, b"e")
        ref.stdin.close()
        assert ref.wait(4) == 0
        progress(12)
        return begin, end


async def exercise(root, jack, prefix):
    """No interface or module. Assert every frame in the fake ten-channel device."""
    run.build(root, worker_lag=512)
    build(root, jack, prefix / "include")
    (root / "batch-capture").touch()
    with (root / "line.raw").open("xb") as f:
        f.truncate(20 * run.RATE * 64)
    ready = asyncio.Event()
    task = asyncio.create_task(run.audio.serve(
        root, lambda: run.DRIVER_PCM, lambda: None, lambda _: ready.set(),
        plugins=root, pipewire_prefix=prefix))
    output = root / "monitor.raw"
    try:
        await asyncio.wait_for(ready.wait(), 10)
        begin, end = await asyncio.to_thread(drive, root, jack, lambda: output.stat().st_size // 40)
        assert not task.done()
        run.lifecycle(root, True)
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
    data = array("i", output.read_bytes()[40 * begin:40 * end])
    assert len(data) == (end - begin) * 10
    assert 0 < data[0] and data[0] % 4 == 0
    for side, sign in ((0, 1), (1, -1)):
        expected = array("i", (sign * (data[0] + 4 * i) for i in range(end - begin)))
        assert data[side::10] == expected, "missing or repeated playback after JACK exit"
    assert not any(any(data[i::10]) for i in range(2, 10))
    print("PASS mid-cycle JACK exit, continuous stereo and zero spare lanes")
