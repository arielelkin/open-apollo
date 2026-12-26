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


def exercise(refuse, disconnect=False, idle=False):
    async def run():
        async with running() as (session, source, port):
            folder = session.path.parent
            script = folder / "test.drive"
            lines = ["await text SUPERVISED", "await text Direct monitoring", "await text OFF",
                     "await monitor false false -22.0 dB",
                     "hits panel- 0", "echo connected"]
            count = 0 if idle else 1 if refuse else len(CONTROLS)
            for label, mute, level in CONTROLS[:count]:
                lines += ["await text " + label, "click @750,524", "text Checking readback",
                          "click @750,524"]
                if refuse:
                    lines += ["await text Do not retry", "notext Verified on the panel",
                              "hits panel- 0"]
                else:
                    lines += ["await text Verified on the panel",
                              f"await monitor {str(mute).lower()} false {level:.1f} dB"]
            if idle:
                lines += ["await text Supervised session ended", "notext Do not retry",
                          "hits panel- 0"]
            elif not refuse:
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
                _, mute, level = CONTROLS[index]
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
                        _, muted, level = CONTROLS[index]
                        assert values[base + "Mute/value"] is muted
                        assert values[base + "CRMonitorLevel/value"] == level
                    assert calls == list(range(index + 1))
                if idle:
                    source.observer_task.cancel()
                elif not refuse:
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

@unittest.skipUnless(sys.platform.startswith("linux") and CONSOLE and os.getuid() != 0,
                     "set OA_TEST_UACONSOLE to the built Linux Console as a desktop user")
class MonitorConsole(unittest.TestCase):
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
