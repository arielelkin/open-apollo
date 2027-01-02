# SPDX-License-Identifier: GPL-2.0-only
"""Use the real observer, local protocol and CLI. Only the ALSA write is fake."""
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading

import pytest

import panel_mute
import panel_readback
import panel_socket
from panel_mute import PanelMute
from test_panel_observer import observer  # noqa: F401
from test_panel_readback import TEXT, source  # noqa: F401


_BASE = TEXT.replace("phantom 1", "phantom 0").replace("link 1", "link 0") + "mute since 40\n"
_MUTED = _BASE.replace("mute 0", "mute 1")
_REAL_USER = pytest.mark.skipif(sys.platform != "linux" or not os.getuid(),
                                reason="requires ordinary Linux peer credentials")


def advance(observer, text=_BASE):
    n = observer.source.generation + 1
    panel_readback.time.now = n * 100_000_000
    observer.source.path.write_text(text.replace("41", str(n)))
    assert observer.refresh_panel()


@asynccontextmanager
async def session(observer, write):
    with tempfile.TemporaryDirectory(dir="/tmp") as name:
        path = Path(name).resolve() / "monitor"
        async with PanelMute(observer, path, write) as ctl:
            await observer._listen_engine()
            try:
                advance(observer)
                assert ctl.offer
                yield ctl
            finally:
                observer.server.close()
                await observer.server.wait_closed()
        assert not path.exists()
        assert observer.monitor is None


async def exchange(ctl, data=None):
    r, w = await asyncio.open_unix_connection(str(ctl.path))
    try:
        w.write(data if data is not None else (ctl.offer + " 1\n").encode())
        w.write_eof()
        return await asyncio.wait_for(r.read(), 2)
    except ConnectionResetError:
        return b""
    finally:
        w.close()


@pytest.fixture(autouse=True)
def boottime(monkeypatch, source):
    monkeypatch.setattr(panel_mute, "_now", lambda: panel_readback.time.now)


@pytest.mark.parametrize("field, value", [
    ("preamp_1_48v", True), ("preamp_0_link", True), ("preamp_0_hiz", True),
    ("talkback_active", True), ("monitor_mute", True), ("altmon_selection", 1),
    ("direct_monitor", "on"),
])
def test_no_offer(observer, field, value):
    _, values, _ = panel_readback.decode(_BASE)
    assert observer.profile.can_mute(values)
    values[field] = value
    assert not observer.profile.can_mute(values)


@_REAL_USER
def test_offer_generation_decline_and_replay(observer):
    calls = []

    def decline(generation, expiry):
        calls.append((generation, expiry))
        return False

    async def run():
        async with session(observer, decline) as ctl:
            old = (ctl.offer + " 1\n").encode()
            advance(observer, _BASE.replace("raw 44", "raw 45"))
            assert await exchange(ctl, old) == b"declined " + old
            new = (ctl.offer + " 1\n").encode()
            assert old != new
            gen = observer.source.generation
            advance(observer, _BASE.replace("raw 44", "raw 45"))
            assert await exchange(ctl, new) == b"declined " + new
            assert calls == [(gen, panel_readback.time.now + 2_000_000_000)]
            assert not ctl.invalid and not ctl.offer
            advance(observer)
            assert await exchange(ctl, new) == b"declined " + new
            assert len(calls) == 1
    asyncio.run(run())


@_REAL_USER
def test_hidden_baseline_change_and_stop(observer):
    seen = []

    def refuse(generation, expiry):
        seen.append(generation)
        return False

    async def run():
        async with session(observer, refuse) as ctl:
            original = ctl.offer
            n = observer.source.generation + 1
            advance(observer, _BASE.replace("since 40", f"since {n}"))
            assert ctl.offer and ctl.offer != original
            receipt = await exchange(ctl)
            assert receipt.startswith(b"declined ") and seen == [n]
            advance(observer, _BASE.replace("since 40", f"since {n}"))
            assert ctl.offer
            path = observer.source.path
            path.write_text(path.read_text().replace(f"since {n}", "since 0"))
            assert not observer.refresh_panel()
            assert not ctl.offer
            advance(observer, _BASE.replace("mute since 40\n", ""))
            assert not ctl.offer
            with pytest.raises(ValueError, match="baseline generation"):
                advance(observer, _BASE.replace("since 40", "since 999"))
    asyncio.run(run())


@_REAL_USER
def test_physical_unmute_renews_only_for_a_fresh_action(observer):
    seen = []

    def write(generation, expiry):
        seen.append(generation)
        return True

    async def run():
        async with session(observer, write) as ctl:
            old = (ctl.offer + " 1\n").encode()
            for attempt in range(2):
                n = observer.source.generation
                if attempt:
                    assert not await exchange(ctl, old)
                    assert len(seen) == 1
                line = (ctl.offer + " 1\n").encode()
                request = asyncio.create_task(exchange(ctl, line))
                while not ctl.pending and not request.done():
                    await asyncio.sleep(.005)
                advance(observer, _MUTED.replace("since 40", "since 0"))
                assert await request == b"applied " + line
                assert seen[-1] == n and not ctl.offer
                advance(observer, _BASE.replace("since 40", f"since {n + 2}"))
                assert ctl.offer and (ctl.offer + " 1\n").encode() != line
            assert len(seen) == 2
    asyncio.run(run())


@_REAL_USER
@pytest.mark.parametrize("in_flight", [False, True])
def test_termination_releases_owned_socket(in_flight):
    # Keep signals and test-only threads isolated from the pytest process.
    code = """
import asyncio, sys, time
from pathlib import Path
from types import SimpleNamespace
from panel_mute import run_with_mute, _now
from panel_twin_mkii import TwinMkII
from state_tree import StateTree
from panel_readback import decode

def write(*args):
    print("issued", flush=True)
    time.sleep(.15)
    print("drained", flush=True)
    return False

class Fixture:
    server, monitor, _closing = None, None, False
    source = SimpleNamespace(model=TwinMkII.model, generation=43, mute_since=42)
    profile = object.__new__(TwinMkII)
    state = StateTree()

    def _publish(self, path, text):
        pass

    async def start(self):
        self.server = SimpleNamespace(is_serving=lambda: True)
        self.source.sample_ns = _now()
        self.monitor.sample(decode(sys.argv[2])[1])
        if int(sys.argv[3]):
            _, sender = await asyncio.open_unix_connection(str(self.monitor.path))
            sender.write((self.monitor.offer + " 1\\n").encode())
            sender.write_eof()
        else:
            print("idle", flush=True)
        await asyncio.Event().wait()

asyncio.run(run_with_mute(Fixture(), Path(sys.argv[1]), write))
"""
    import selectors
    with tempfile.TemporaryDirectory(dir="/tmp") as name:
        path = Path(name).resolve() / "monitor"
        with subprocess.Popen([sys.executable, "-B", "-c", code, str(path), _BASE, str(int(in_flight))],
                              cwd=Path(__file__).resolve().parents[1], stdout=subprocess.PIPE,
                              text=True, start_new_session=True) as proc:
            try:
                with selectors.DefaultSelector() as sel:
                    sel.register(proc.stdout, selectors.EVENT_READ)
                    assert sel.select(timeout=5)
                assert proc.stdout.readline().strip() == ("issued" if in_flight else "idle")
                assert path.is_socket()
                proc.send_signal(signal.SIGTERM)
                out, _ = proc.communicate(timeout=5)
                assert proc.returncode == 0 and not path.exists()
                if in_flight:
                    assert "drained" in out
            finally:
                if proc.poll() is None:
                    proc.kill()


@_REAL_USER
def test_malformed_wrong_user_expired_and_busy(observer, monkeypatch):
    started, resume = threading.Event(), threading.Event()

    def decline(generation, expiry):
        started.set()
        assert resume.wait(2)
        return False

    async def run():
        async with session(observer, decline) as ctl:
            line = (ctl.offer + " 1\n").encode()
            for bad in (line + line, line.replace(b" 1", b" 0"), b"x" * 100, b"wrong\n"):
                assert not await exchange(ctl, bad)
            with monkeypatch.context() as patch:
                patch.setattr(panel_socket, "_peer_uid", lambda writer: os.getuid() + 1)
                patch.setattr(panel_mute, "_peer_uid", panel_socket._peer_uid)
                assert not await exchange(ctl, line)
            panel_readback.time.now += panel_readback.PANEL_TIMEOUT_NS
            assert await exchange(ctl, line) == b"declined " + line
            assert not started.is_set()
            advance(observer)
            task = asyncio.create_task(exchange(ctl, line))
            try:
                assert await asyncio.to_thread(started.wait, 1)
                assert not ctl.offer
                assert not await exchange(ctl, line)
            finally:
                resume.set()
            assert await task == b"declined " + line
    asyncio.run(run())


@_REAL_USER
@pytest.mark.parametrize("problem", ["io", "stale", "changed"])
def test_unknown_is_terminal_but_observer_keeps_running(observer, problem):
    def write(*_):
        if problem == "io":
            raise OSError("no receipt")
        return True

    async def run():
        async with session(observer, write) as ctl:
            request = asyncio.create_task(exchange(ctl))
            while not ctl.pending and not request.done():
                await asyncio.sleep(.005)
            if problem == "changed":
                advance(observer, _MUTED.replace("raw 44", "raw 45"))
            assert not await request
            advance(observer)
            assert ctl.invalid and not ctl.offer
            assert observer.state.get_value("/devices/0/DeviceOnline")
    asyncio.run(run())


@_REAL_USER
@pytest.mark.parametrize("client", ["cli", "console"])
def test_client_confirms_real_published_readback(observer, client):
    if client == "console" and not os.getenv("OA_TEST_PANEL_COMPAT"):
        pytest.skip("set OA_TEST_PANEL_COMPAT to a Console built with panel-compat")
    commands = []

    def write(generation, expiry):
        commands.append(generation)
        return True

    async def run():
        async with session(observer, write) as ctl:
            gen = observer.source.generation
            port = observer.server.sockets[0].getsockname()[1]
            if client == "cli":
                tool = Path(__file__).resolve().parents[2] / "tools/oa-daemon-client.py"
                cmd = [sys.executable, "-B", str(tool), "--host", "127.0.0.1", "--port", str(port),
                       "panel", "--mute-on", str(ctl.path), "--json"]
            else:
                # The mute-only owner may show neither a gain nor an unmute hit.
                script = ctl.path.with_suffix(".drive")
                script.write_text("await text MON MUTE\nawait hits panel- 1\nclick @750,321\n"
                                  "await text MON MUTED\nawait hits panel- 0\n"
                                  "click @750,321\nsettle\ntext MON MUTED\n")
                cmd = [os.environ["OA_TEST_PANEL_COMPAT"], "--panel", "--engine",
                       f"127.0.0.1:{port}", "--monitor-socket", ctl.path, "--drive", script]
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            result = asyncio.create_task(proc.communicate())
            async def drive():
                while not result.done():
                    await asyncio.sleep(.02)
                    advance(observer, _MUTED if commands else _BASE)
                return await result

            try:
                out, err = await asyncio.wait_for(drive(), 20)
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
            assert proc.returncode == 0, (out[-400:], err[-400:])
            if client == "cli":
                assert json.loads(out) == dict(device="0", result="confirmed",
                                              snapshot={observer.profile.mon + "/Mute/value": True})
            assert not ctl.offer and commands == [gen]
    asyncio.run(run())
