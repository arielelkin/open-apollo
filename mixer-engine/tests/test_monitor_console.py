# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the real Console, local supervisor and CLI on a synthetic panel."""
import asyncio
import json
import os
from pathlib import Path
import sys
import unittest

from panel_fixture import cli, running

CONSOLE = os.environ.get("OA_TEST_UACONSOLE")
CONTROLS = [
    ("Set MON to −28 dB", False, -28),
    ("Mute MON", True, -28),
    ("Unmute MON", False, -28),
    ("Restore MON to −22 dB", False, -22),
]


def exercise(refuse, disconnect=False, idle=False, direct=False):
    async def run():
        async with running(direct=direct) as (session, source, port):
            folder = session.path.parent
            script = folder / "test.drive"
            lines = ["await text SUPERVISED", "await text Direct monitoring", "await text OFF"]
            if not direct:
                lines.append("await monitor false false -22.0 dB")
            lines += ["hits panel- 0", "echo connected"]
            controls = ([("Enable direct monitoring", True, -96), ("Disable direct monitoring", True, -96)]
                        if direct else CONTROLS)
            count = 0 if idle else 1 if refuse else len(controls)
            for label, mute, level in controls[:count]:
                lines += ["await text " + label, "click @750,524", "text Checking",
                          "click @750,524"]
                if refuse:
                    lines += ["await text Do not retry", "notext Verified on the panel",
                              "hits panel- 0"]
                elif direct:
                    lines += ["await text Driver confirmed", "notext Verified on the panel"]
                else:
                    lines += ["await text Verified on the panel",
                              f"await monitor {str(mute).lower()} false {level:.1f} dB"]
            if idle:
                lines += ["await text Supervised session ended", "notext Do not retry",
                          "hits panel- 0"]
            elif not refuse and not direct:
                lines += ["echo finished", "await monitor true false -22.0 dB",
                          "echo muted", "await monitor false false -22.0 dB",
                          "notext Verified on the panel", "hits panel- 0", "echo restored",
                          "await text Supervised session ended", "notext Do not retry",
                          "hits panel- 0"]
            script.write_text("\n".join(lines) + "\n")
            env = dict(PATH="/usr/bin:/bin", HOME=str(folder), XDG_RUNTIME_DIR=str(folder),
                       XDG_CONFIG_HOME=str(folder), XDG_CACHE_HOME=str(folder),
                       CONSOLE_RESOURCES=str(folder / "absent"))
            gui = await asyncio.create_subprocess_exec(
                Path(CONSOLE).resolve(strict=True), "--panel", "--engine", f"127.0.0.1:{port}",
                "--monitor-socket", session.path, "--drive", script, env=env, cwd=folder,
                stdout=asyncio.subprocess.PIPE)
            calls = []

            async def accept(index, authorize):
                authorize()
                calls.append(index)
                _, mute, level = controls[index]
                if direct:
                    source.direct = ("on", "off")[index]
                source.state = (192 + 2 * level, mute)
                await asyncio.sleep(.2)
                if disconnect:
                    source.observer_task.cancel()
                    await asyncio.sleep(2)
                return not refuse

            try:
                # The connection predates the offer. Even a re-rendered or
                # repeated click must only consume that single offer.
                async def wait_for(message):
                    while True:
                        line = await asyncio.wait_for(gui.stdout.readline(), 15)
                        assert line, f"Console exited before {message!r}"
                        if message in line:
                            return

                await wait_for(b"connected")
                for index in range(count):
                    if refuse:
                        try:
                            await session.step(accept, timeout=6)
                        except RuntimeError as err:
                            assert ("observer lost" if disconnect else "missing independent") in str(err)
                        else:
                            raise AssertionError("verified a failed operation")
                    else:
                        await session.step(accept, timeout=6)
                        code, out, err = await cli(session, port, "--observer", "--json", verb="panel")
                        assert code == 0, (out, err)
                        values = json.loads(out)
                        base = "/devices/0/outputs/4/"
                        _, muted, level = controls[index]
                        if direct:
                            assert values["/devices/0/DirectMonitor/value"] == source.direct
                        assert values[base + "Mute/value"] is muted
                        assert values[base + "CRMonitorLevel/value"] == level
                    assert calls == list(range(index + 1))
                if idle:
                    source.observer_task.cancel()
                elif not refuse and not direct:
                    await wait_for(b"finished")
                    source.state = (148, True)
                    await wait_for(b"muted")
                    source.state = (148, False)
                    await wait_for(b"restored")
                    source.observer_task.cancel()
                assert await asyncio.wait_for(gui.wait(), 8) == 0
            finally:
                if gui.returncode is None:
                    gui.terminate()
                    await gui.wait()
            assert not list(folder.rglob("uaconsole.toml"))
    asyncio.run(run())

async def desktop(record):
    """Drive the existing panel while a fake local owner reads its commands."""
    async with running() as (session, source, port):
        source.state = (0, True)
        folder = session.path.parent
        script = folder / "desktop.drive"
        script.write_text("\n".join([
            "await text Set up recording", f"click @{700 if record else 170},400",
            "await text Check your", "click @700,512",
            "await text Select input", "click @650,524",
            "await text Direct monitoring", "await text OFF", "await text Audio ready",
            *(["notext Desktop 70%"] if record else [
                "await text Desktop 70%", "click @295,524", "await text Unmute",
                "click @220,524", "await text Desktop 75%",
            ]),
            "click @801,524", "await text Finish now", "click @801,524",
            "text Finish now", "click @160,524",
            "await text Apollo disconnected", "hits desktop- 0",
        ]) + "\n")
        env = dict(PATH="/usr/bin:/bin", HOME=str(folder), XDG_RUNTIME_DIR=str(folder),
                   XDG_CONFIG_HOME=str(folder), XDG_CACHE_HOME=str(folder),
                   CONSOLE_RESOURCES=str(folder / "absent"))
        gui = await asyncio.create_subprocess_exec(
            Path(CONSOLE).resolve(strict=True), "--panel", "--desktop-session",
            "--engine", f"127.0.0.1:{port}", "--drive", script, env=env, cwd=folder,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        revision = 0

        async def send(phase, response=None, message="", **fields):
            nonlocal revision
            revision += 1
            status = dict(id=revision, phase=phase, record=record, message=message, **fields)
            gui.stdin.write((json.dumps(status) + "\n").encode())
            await gui.stdin.drain()
            if response:
                while True:
                    line = await asyncio.wait_for(gui.stdout.readline(), 10)
                    assert line, f"Console exited before {response}"
                    if line.startswith(b"desktop-"):
                        assert line == f"desktop-{revision} {response}\n".encode(), line
                        break

        try:
            await send("idle", "record" if record else "play")
            await send("setup", "connect")
            await send("select", "sound", "Select input")
            if record:
                await send("ready", "stop", "Audio ready")
            else:
                await send("ready", "mute", "Audio ready", volume=70, muted=False)
                await send("ready", "up", "Audio ready", volume=70, muted=True)
                await send("ready", "stop", "Audio ready", volume=75, muted=True)
            await send("finish", "off", "Finish now")
            await send("closed")
            assert await asyncio.wait_for(gui.wait(), 8) == 0
        finally:
            if gui.returncode is None:
                gui.terminate()
                await gui.wait()


@unittest.skipUnless(sys.platform.startswith("linux") and CONSOLE and os.getuid() != 0,
                     "set OA_TEST_UACONSOLE to the built Linux Console as a desktop user")
class MonitorConsole(unittest.TestCase):
    def test_desktop_playback(self):
        asyncio.run(desktop(False))

    def test_desktop_recording(self):
        asyncio.run(desktop(True))

    def test_direct_on_then_off(self):
        exercise(False, direct=True)

    def test_success_and_session_end(self):
        exercise(False)

    def test_refused(self):
        exercise(True)

    def test_interrupted(self):
        exercise(True, disconnect=True)

    def test_idle_end(self):
        exercise(False, idle=True)


if __name__ == "__main__":
    result = unittest.main(exit=False).result
    if os.environ.get("OA_REQUIRE_MONITOR_TEST") == "1" and (result.skipped or not result.testsRun):
        raise SystemExit("the monitor tests require an unprivileged Linux user")
    sys.exit(0 if result.wasSuccessful() else 1)
