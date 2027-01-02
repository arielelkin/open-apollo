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
import time

import pytest

import panel_mute
import panel_readback
import panel_socket
import ua_mixer_daemon as daemon
from panel_mute import PanelMute
from test_panel_observer import observer  # noqa: F401
from test_panel_readback import TEXT, source  # noqa: F401


_BASE = TEXT.replace("phantom 1", "phantom 0").replace("link 1", "link 0") + "mute since 40\n"
_MUTED = _BASE.replace("mute 0", "mute 1")
_REAL_USER = pytest.mark.skipif(sys.platform != "linux" or not os.getuid(),
                                reason="requires ordinary Linux peer credentials")


def advance(observer, text=_BASE, *, real_time=False):
    n = observer.source.generation + 1
    if real_time:
        sample_ns = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
    else:
        sample_ns = panel_readback.time.now = n * 100_000_000
    observer.source.path.write_text(text.replace("generation 41", f"generation {n}")
                                    .replace("sample_ns 4100000000", f"sample_ns {sample_ns}"))
    assert observer.refresh_panel()


@asynccontextmanager
async def session(observer, write, *, engine=False, real_time=False):
    with tempfile.TemporaryDirectory(dir="/tmp") as name:
        path = Path(name).resolve() / "monitor"
        async with PanelMute(observer, path, write, engine=engine) as ctl:
            await observer._listen_engine()
            try:
                advance(observer, real_time=real_time)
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
    def now():
        return panel_readback.time.clock_gettime_ns(time.CLOCK_BOOTTIME)

    monkeypatch.setattr(panel_mute, "_now", now)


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
@pytest.mark.parametrize("client", ["cli", "console", "engine-cli", "engine-panel", "engine-console"])
def test_client_confirms_real_published_readback(observer, monkeypatch, client):
    if client == "console" and not os.getenv("OA_TEST_PANEL_COMPAT"):
        pytest.skip("set OA_TEST_PANEL_COMPAT to a Console built with panel-compat")
    engine = client.startswith("engine-")
    if engine and client != "engine-cli" and not os.getenv("OA_TEST_PANEL_LOCAL"):
        pytest.skip("set OA_TEST_PANEL_LOCAL to a Console with local engine socket support")
    repo = Path(__file__).resolve().parents[2]
    tool = repo / "tools/oa-daemon-client.py"
    mute = observer.profile.mon + "/Mute/value"
    commands = []
    requests = []
    if engine:
        # A subprocess timestamps its guarded request with the OS clock.
        monkeypatch.setattr(panel_readback, "time", time)
        dispatch = observer._dispatch_cmd

        def capture(peer, cmd):
            if cmd.verb == "set" and cmd.path.removesuffix("/value") == mute.removesuffix("/value"):
                requests.append(cmd.value)
            return dispatch(peer, cmd)

        monkeypatch.setattr(observer, "_dispatch_cmd", capture)

    def write(generation, expiry):
        commands.append(generation)
        return True

    async def run():
        async with session(observer, write, engine=engine, real_time=engine) as ctl:
            gen = observer.source.generation
            port = observer.server.sockets[0].getsockname()[1]
            env = None
            if client == "cli":
                cmd = [sys.executable, "-B", str(tool), "--host", "127.0.0.1", "--port", str(port),
                       "panel", "--mute-on", str(ctl.path), "--json"]
            elif client == "engine-cli":
                cmd = [sys.executable, "-B", str(tool), "--engine-socket", ctl.path,
                       "panel", "--mute", "--json"]
            elif engine:
                layout = client.removeprefix("engine-")
                script = ctl.path.with_suffix(".drive")
                # Click the same spot after the revision-bound hit disappears.
                if layout == "panel":
                    before, after = "text MON MUTE", "text MON MUTED"
                    x, y = 750, 321
                    label = ""
                else:
                    before, after = "monitor false true -INF", "monitor true true -INF"
                    x, y = 1892, 882
                    label = "text MUTE\n"
                script.write_text(f"await {before}\nawait text MON mute only\n"
                                  "await hits panel:Mute 1\nclick panel:Mute\n"
                                  f"await {after}\nawait hits panel:Mute 0\n"
                                  f"click @{x},{y}\nwait 100\n{after}\n{label}")
                assets = repo / "console-rs/tools/drive/fixtures/panel"
                env = dict(os.environ, XDG_CONFIG_HOME=str(ctl.path.parent / "config"),
                           CONSOLE_RESOURCES=str(assets))
                cmd = [os.environ["OA_TEST_PANEL_LOCAL"], "--engine-socket", ctl.path,
                       "--writes", "--layout", layout, "--drive", script]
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
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env)
            result = asyncio.create_task(proc.communicate())

            async def drive():
                muted = False
                while not result.done():
                    await asyncio.sleep(.02)
                    if engine:
                        muted |= ctl.pending is not None
                        sample = _MUTED.replace("since 40", "since 0") if muted else _BASE
                    else:
                        sample = _MUTED if commands else _BASE
                    advance(observer, sample, real_time=engine)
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
                                              snapshot={mute: True})
            elif client == "engine-cli":
                assert json.loads(out) == dict(device="0", result="confirmed", snapshot={})
            elif engine:
                # The repeated click must land within the original button.
                hit, = set(line for line in out.decode().splitlines() if line.startswith("hit panel:Mute ["))
                left, top, width, height = map(int, hit.removeprefix("hit panel:Mute [").rstrip("]").split(","))
                assert left <= x < left + width and top <= y < top + height, hit
                if layout == "console":
                    assert f"resources: {assets}".encode() in err
            if engine:
                assert len(requests) == 1 and requests[0] is True
                assert observer.state.get_value(mute) is True
            assert not ctl.invalid and not ctl.offer and commands == [gen]
    asyncio.run(run())


async def frame(reader):
    return json.loads((await asyncio.wait_for(reader.readuntil(b"\0"), 2))[:-1])


@asynccontextmanager
async def subscriber(ctl, tcp=False, *, muted=False):
    if tcp:
        address = ctl.observer.server.sockets[0].getsockname()
        reader, writer = await asyncio.open_connection(*address)
    else:
        reader, writer = await asyncio.open_unix_connection(str(ctl.path))
    try:
        mute = ctl.property + "/value"
        writer.write(f"subscribe {mute}\0".encode())
        while (initial := await frame(reader))["path"] != mute:
            pass  # Initial unsolicited engine status.
        assert initial["data"] is muted
        yield reader, writer
    finally:
        writer.close()
        await writer.wait_closed()


@_REAL_USER
@pytest.mark.parametrize("case", ["confirmed", "disconnect", "mismatch"])
def test_engine_mute_receipt_follows_shared_readback(observer, monkeypatch, case):
    monkeypatch.setattr(daemon, "time", panel_readback.time)
    calls = []

    def write(generation, deadline):
        calls.append((generation, deadline))
        return True

    async def run():
        async with session(observer, write, engine=True) as ctl, subscriber(ctl) as (r, w), \
                subscriber(ctl, tcp=True) as (public, tcp), subscriber(ctl) as (other, second):
            mute = ctl.property + "/value"
            controls = ctl.property_path + "/value"
            w.write(f"subscribe {controls}\0".encode())
            nonce, action = (await frame(r))["data"].split()
            assert action == "mute"
            deadline = panel_readback.time.now + 2_000_000_000
            params = dict(if_panel=nonce, expected="false", until_ns=str(deadline), func_id=1)
            request = (f"set {mute}?if_panel={nonce}&expected=false&until_ns={deadline}"
                       "&func_id=1 true\0").encode()
            tcp.write(request)
            assert "read-only" in (await frame(public))["error"]
            assert not calls and ctl.offer

            generation = observer.source.generation
            w.write(request)
            assert await frame(r) == dict(path=controls, data="")
            second.write(request.replace(b"func_id=1", b"func_id=2"))
            assert await frame(other) == dict(path=mute, parameters=dict(params, func_id=2),
                                              error="openapollo.panel_unknown")
            while not ctl.pending and ctl.busy:
                await asyncio.sleep(.001)
            assert calls == [(generation, deadline)]
            # A GET on the same stream fences earlier replies without a sleep.
            w.write(f"get {mute}?func_id=3\0".encode())
            assert await frame(r) == dict(path=mute, parameters=dict(func_id=3), data=False)
            if case == "disconnect":
                w.write_eof()
                assert await asyncio.wait_for(r.read(), 2) == b""
            sample = _MUTED.replace("since 40", "since 0")
            if case == "mismatch":
                sample = sample.replace("raw 44", "raw 45")
            advance(observer, sample)
            for reader in (public, other):
                assert await frame(reader) == dict(path=mute, data=True)
            if case != "disconnect":
                assert await frame(r) == dict(path=mute, data=True)
                result = dict(data=True) if case == "confirmed" else dict(error="openapollo.panel_unknown")
                assert await frame(r) == dict(path=mute, parameters=params, **result)
            await ctl.task
            assert ctl.invalid == (case == "mismatch")
            if case == "mismatch":
                # Ambiguous write disables edits, not passive readback on
                # subsequent connections to this same engine.
                async with subscriber(ctl, muted=True) as (fresh, new):
                    new.write(f"get {controls}?func_id=4\0".encode())
                    assert (await frame(fresh))["data"] == ""
                    new.write(request)
                    assert (await frame(fresh))["error"] in (
                        "openapollo.panel_declined", "openapollo.panel_unknown")
            assert calls == [(generation, deadline)]
    asyncio.run(asyncio.wait_for(run(), 6))


@_REAL_USER
def test_engine_peer_and_request_guards(observer, monkeypatch):
    monkeypatch.setattr(daemon, "time", panel_readback.time)
    calls = []

    async def run():
        async with session(observer, lambda *args: calls.append(args), engine=True) as ctl:
            with monkeypatch.context() as patch:
                patch.setattr(panel_socket, "_peer_uid", lambda writer: os.getuid() + 1)
                r, w = await asyncio.open_unix_connection(str(ctl.path))
                assert await asyncio.wait_for(r.read(), 2) == b""
                w.close()
                await w.wait_closed()
            async with subscriber(ctl) as (r, w):
                nonce = ctl.offer.split()[0]
                deadline = panel_readback.time.now + 2_000_000_000
                request = (f"set {ctl.property}/value?if_panel={nonce}&expected=false"
                           f"&until_ns={deadline}&func_id=1 true")
                for bad in (request.replace(" true", " 1"), request.replace(" true", " false"),
                            request.replace("func_id=1", "func_id=%31"),
                            request.replace(" true", "& true"),
                            request.replace(" true", "&expected=false true"),
                            request.replace(" true", "&extra=1 true"),
                            request.replace(str(deadline), str(deadline - 1)),
                            request.replace(str(deadline), str(deadline + 1))):
                    w.write((bad + "\0").encode())
                    assert (await frame(r))["error"] == "openapollo.panel_declined"
                advance(observer, _BASE.replace("raw 44", "raw 45"))
                assert ctl.offer and nonce != ctl.offer.split()[0]
                w.write((request + "\0").encode())
                assert (await frame(r))["error"] == "openapollo.panel_declined"
                panel_readback.time.now += 400_000_000  # 500 ms since gesture, sample still fresh.
                w.write((request.replace(nonce, ctl.offer.split()[0]) + "\0").encode())
                assert (await frame(r))["error"] == "openapollo.panel_declined"
                assert not calls and ctl.offer
    asyncio.run(run())
