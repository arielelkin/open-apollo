# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the real Console, local supervisor and CLI on a synthetic panel."""
import asyncio
import json
import os
from pathlib import Path
import sys
import unittest

from panel_fixture import cli, running
from panel_monitor import DIRECT_STEPS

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
            lines = ["await text SUPERVISED", "await text Monitor OFF",
                     "notext Direct monitoring", "notext Enable direct"]
            if not direct:
                lines.append("await monitor false false -22.0 dB")
            lines += ["hits panel- 0", "echo connected"]
            controls = ([(f"Input {ch} monitor", True, -96) for ch, _, _ in DIRECT_STEPS]
                        if direct else CONTROLS)
            count = 0 if idle else 1 if refuse else len(controls)
            for index, (label, mute, level) in enumerate(controls[:count]):
                lines += ["await text " + label]
                click = "click @750,524"
                if direct:
                    # The other strip and the old global hit area are inert.
                    left = DIRECT_STEPS[index][0] == 1
                    click = "click @130,442" if left else "click @350,442"
                    lines += ["hits panel- 1", "click @750,524",
                              "click @350,442" if left else "click @130,442", "text " + label]
                lines += [click, "text Checking", click]
                if refuse:
                    lines += ["await text Change unconfirmed", "notext Verified on the panel",
                              "hits panel- 0"]
                elif direct:
                    lines += ["await text Driver confirmed", "notext Verified on the panel",
                              f"echo confirmed-{index}"]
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
                    source.direct = DIRECT_STEPS[index][2]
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
                            # The next offer replaces this transient status.
                            await wait_for(f"confirmed-{index}".encode())
                            assert values["/devices/0/DirectMonitor/value"] == source.direct
                            for i in (0, 1):
                                armed = source.direct in ("on", f"input{i + 1}")
                                path = f"/devices/0/inputs/{i}/DirectMonitor/value"
                                assert values[path] == ("on" if armed else "off")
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

async def desktop(record, *, interrupted=False):
    """Drive the existing panel while a fake local owner reads its commands."""
    async with running() as (session, source, port):
        source.state = (0, True)
        folder = session.path.parent
        script = folder / "desktop.drive"
        script.write_text("\n".join([
            # The observer is already running. A local connection alone must
            # never expose a device, live meters or switch states while idle.
            "await text No Apollo connected", "notext Offline", "notext Beta",
            "notext INPUT", "notext MONITOR", "notext Direct monitoring",
            "notext Twin", "notext kHz", "notext Test instruction",
            "notext Sound Settings", "notext Connect", "hits desktop- 0", "echo absent",
            "await text Apollo detected", "notext INPUT", "notext MONITOR", "notext Twin",
            "notext Sound Settings", "notext Connect", "hits desktop- 0", "echo detected",
            "await text Connected", "text INPUT", "text MONITOR", "text Monitor OFF",
            "notext Beta", "hits desktop- 0", "echo observing",
            "await text No Apollo connected", "notext Twin", "notext MUTED", "echo unplugged",
            "await text System input unassigned", "notext Sound Settings", "echo selecting",
            "await text Connected", "notext Direct monitoring", "text Monitor OFF", "text 48 kHz",
            "notext Sound Settings", "notext Beta",
            *(["notext Desktop 70%"] if record else [
                "await text Desktop 70%", "click @295,524", "await text Unmute",
                "click @220,524", "await text Desktop 75%",
            ]),
            *([
                "echo active", "await text Audio interrupted", "text MUTED",
                "click @180,524", "click @650,524", "click @455,524",
                "await text Disconnecting", "text MUTED", "echo stopping",
                "await text Closing audio", "notext MUTED", "notext kHz", "echo expired",
            ] if interrupted else [
                "click @801,524", "await text Disconnect pending", "hits desktop- 0",
                "click @455,524", "echo pending", "await text Confirmation pending", "click @801,524",
                "text MONITOR", "notext Test instruction", "click @180,524", "click @455,524",
            ]),
            "await text Disconnected", "notext INPUT", "notext MONITOR", "notext UNKNOWN",
            "notext MUTED", "notext Twin", "notext Test instruction", "hits desktop- 0",
        ]) + "\n")
        env = dict(PATH="/usr/bin:/bin", HOME=str(folder), XDG_RUNTIME_DIR=str(folder),
                   XDG_CONFIG_HOME=str(folder), XDG_CACHE_HOME=str(folder),
                   CONSOLE_RESOURCES=str(folder / "absent"))
        gui = await asyncio.create_subprocess_exec(
            Path(CONSOLE).resolve(strict=True), "--panel", "--desktop-session",
            "--engine", f"127.0.0.1:{port}", "--drive", script, env=env, cwd=folder,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        revision = 0

        async def expect(event):
            while True:
                line = await asyncio.wait_for(gui.stdout.readline(), 10)
                assert line, f"Console exited before {event}"
                if not line.startswith(b"hit "):
                    assert line == f"{event}\n".encode(), line
                    return

        async def send(phase, response=None, **fields):
            nonlocal revision
            revision += 1
            status = dict(id=revision, phase=phase, rate=48000, record=record,
                          message="Test instruction", **fields)
            gui.stdin.write((json.dumps(status) + "\n").encode())
            await gui.stdin.drain()
            if response:
                await expect(f"desktop-{revision} {response}")

        try:
            for phase, reply in [("absent", "absent"), ("detected", "detected"),
                                 ("observer", "observing"), ("absent", "unplugged")]:
                await send(phase)
                await expect(reply)
            await send("select", input_selected=False, output_selected=True)
            await expect("selecting")
            if record:
                await send("ready", "stop")
            else:
                await send("ready", "mute", volume=70, muted=False)
                await send("ready", "up", volume=70, muted=True)
                await send("ready", None if interrupted else "stop", volume=75, muted=True)
            if interrupted:
                await expect("active")
                await send("interrupt", "off")
                await send("stopping")
                await expect("stopping")
                source.stalled = True
                await expect("expired")
            else:
                await send("finish", parked=False)
                await expect("pending")
                await send("finish", "off", parked=True)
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

    def test_desktop_interruption_and_stalled_observer(self):
        asyncio.run(desktop(False, interrupted=True))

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
