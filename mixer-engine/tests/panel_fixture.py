# SPDX-License-Identifier: GPL-2.0-only
"""Synthetic panel and real daemon connections shared by pytest and Cargo."""
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import stat
import sys
import tempfile
import time

ENGINE_DIR = Path(__file__).resolve().parents[1]
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import panel_monitor as mon
from panel_control import PanelControls
from panel_readback import decode
from ua_mixer_daemon import PanelObserver

CLI = ENGINE_DIR.parent / "tools/oa-daemon-client.py"


class Panel:
    model = "apollo-twin-mkii"
    state = mon.STATES[0]
    stalled = False
    gain = 39
    direct = "off"
    generation = 0
    applied = None

    def write(self, change):
        self.applied = change.expected(self.current)
        assert self.applied is not None
        self.direct = self.applied["direct_monitor"]
        self.state = self.applied["monitor_level_raw"], self.applied["monitor_mute"]

    def poll(self):
        if self.stalled:
            return None
        self.generation += 1
        self.last = time.monotonic()
        raw, mute = self.state
        _, sample, meters = decode(f"""headphone_focus monitor
selected_input 0
altmon_select 0
readback generation 41
direct monitor {self.direct}
monitor raw {raw} mute {int(mute)} dim 0 mono 0
headphone raw 44 talk 0
meter words 80004000 04000200
switches 1 pad 0 lowcut 0 phase 0 link 0
input 1 line 1 phantom 0 gain {self.gain} hiz1 0
switches 2 pad 0 lowcut 1 phase 1 link 0
input 2 line 1 phantom 0 gain 39 hiz1 0
""")
        if self.applied:
            sample.update(self.applied)
        self.current = sample
        return sample, meters


async def wait(fn):
    async def until():
        while not fn():
            await asyncio.sleep(.01)
    await asyncio.wait_for(until(), 5)


@asynccontextmanager
async def running(*, direct=False, runtime=False, bench=False, bench_inputs=False, managed=False,
                  desktop3=False, source_switch=False, mic_controls=False, mic_gain=False,
                  preamp_edits=False, socket_path=None):
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp).resolve()
        source = Panel()
        if direct or runtime:
            source.state = (0, True)
        observer = PanelObserver(source, 0, folder)
        path = socket_path if socket_path is not None else folder / "mon.sock"
        control = (PanelControls(observer, path, bench=bench, bench_inputs=bench_inputs,
                                 desktop=managed, desktop3=desktop3) if runtime else
                   mon.MonitorSession(observer, path, direct=direct))
        async with control as session:
            if runtime:
                session.source_switch = desktop3 and source_switch
                session.mic_controls = desktop3 and mic_controls
                session.mic_gain = desktop3 and mic_gain
                session.preamp_edits = desktop3 and preamp_edits
                permission = None
                if managed:
                    source.line_ceiling = (39, 39)
                    permission = folder / "line-controls"
                    permission.touch()
                session.activate(source.write, line_permission=permission)
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
            task = asyncio.create_task(observer.observe())
            source.observer_task = task
            try:
                await wait(lambda: observer.server is not None)
                yield session, source, observer.server.sockets[0].getsockname()[1]
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        assert not path.exists()


async def cli(session, port, *args, verb="monitor"):
    cmd = [sys.executable, CLI, "--host", "127.0.0.1", "--port", str(port),
           "--timeout", "4", verb]
    if verb == "monitor":
        cmd += ["--socket", session.path]
    p = await asyncio.create_subprocess_exec(*cmd, *args,
                                             stdout=asyncio.subprocess.PIPE,
                                             stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(p.communicate(), 17)
        return p.returncode, out.decode(), err.decode()
    finally:
        if p.returncode is None:
            p.kill()
            await p.wait()
