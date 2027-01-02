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
async def session(observer, write, *, real_time=False):
    with tempfile.TemporaryDirectory(dir="/tmp") as name:
        path = Path(name).resolve() / "monitor"
        async with PanelMute(observer, path, write) as ctl:
            assert not ctl.server.is_serving()
            await observer._listen_engine()
            assert ctl.server.is_serving()
            try:
                advance(observer, real_time=real_time)
                assert ctl.offer
                yield ctl
            finally:
                observer.server.close()
                await observer.server.wait_closed()
        assert not path.exists()
        assert observer.monitor is None


def mute_request(ctl):
    deadline = panel_readback.time.now + 2_000_000_000
    return (f"set {ctl.property}/value?if_panel={ctl.offer[:32]}&expected=false"
            f"&until_ns={deadline}&func_id=1 true\0").encode()


@pytest.fixture(autouse=True)
def boottime(monkeypatch, source):
    def now():
        return panel_readback.time.clock_gettime_ns(time.CLOCK_BOOTTIME)

    monkeypatch.setattr(panel_mute, "_now", now)
    monkeypatch.setattr(daemon, "time", panel_readback.time)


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
        async with session(observer, decline) as ctl, subscriber(ctl) as (r, w):
            old = mute_request(ctl)
            advance(observer, _BASE.replace("raw 44", "raw 45"))
            w.write(old)
            assert (await frame(r))["error"] == "openapollo.panel_declined"
            assert not calls
            gen = observer.source.generation
            advance(observer, _BASE.replace("raw 44", "raw 45"))
            new = mute_request(ctl)
            w.write(new)
            assert (await frame(r))["error"] == "openapollo.panel_declined"
            assert calls == [(gen, panel_readback.time.now + 2_000_000_000)]
            assert not ctl.invalid and not ctl.offer
            advance(observer)
            w.write(new)
            assert (await frame(r))["error"] == "openapollo.panel_declined"
            assert len(calls) == 1
    asyncio.run(run())


@_REAL_USER
def test_hidden_baseline_change_and_stop(observer):
    seen = []

    def refuse(generation, expiry):
        seen.append(generation)
        return False

    async def run():
        async with session(observer, refuse) as ctl, subscriber(ctl) as (r, w):
            original = ctl.offer
            n = observer.source.generation + 1
            advance(observer, _BASE.replace("since 40", f"since {n}"))
            assert ctl.offer and ctl.offer != original
            w.write(mute_request(ctl))
            assert (await frame(r))["error"] == "openapollo.panel_declined"
            assert seen == [n]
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
        async with session(observer, write) as ctl, subscriber(ctl) as (r, w):
            old = mute_request(ctl)
            for attempt in range(2):
                n = observer.source.generation
                if attempt:
                    w.write(old)
                    assert (await frame(r))["error"] == "openapollo.panel_unknown"
                    assert len(seen) == 1
                nonce = ctl.offer[:32]
                w.write(mute_request(ctl))
                while not ctl.pending:
                    await asyncio.sleep(.005)
                advance(observer, _MUTED.replace("since 40", "since 0"))
                assert await frame(r) == dict(path=ctl.property + "/value", data=True)
                reply = await frame(r)
                assert reply["data"] is True and reply["parameters"]["if_panel"] == nonce
                assert seen[-1] == n and not ctl.offer
                advance(observer, _BASE.replace("since 40", f"since {n + 2}"))
                assert (await frame(r))["data"] is False
                assert ctl.offer and nonce != ctl.offer[:32]
            assert len(seen) == 2
    asyncio.run(asyncio.wait_for(run(), 5))


@_REAL_USER
@pytest.mark.parametrize("in_flight", [False, True])
def test_termination_releases_owned_socket(in_flight):
    # Keep signals and test-only threads isolated from the pytest process.
    code = """
import asyncio, sys, time
from pathlib import Path
from types import SimpleNamespace
from panel_mute import PanelMute, _now
from panel_socket import run_with_monitor
from ua_mixer_daemon import PanelObserver
from panel_twin_mkii import TwinMkII
from panel_readback import decode

def write(*args):
    print("issued", flush=True)
    time.sleep(.15)
    assert path.is_socket()
    print("drained", flush=True)
    return False

class Fixture(PanelObserver):
    async def _listen_engine(self):
        assert self.state.get_value("/initialized") is True
        assert not self.monitor.server.is_serving()
        await super()._listen_engine()
        assert self.server.is_serving() and self.monitor.server.is_serving()
        if int(sys.argv[3]):
            reader, sender = await asyncio.open_unix_connection(str(self.monitor.path))
            await reader.readuntil(b"\\0")
            sender.write((f"set {self.monitor.property}/value?if_panel={self.monitor.offer[:32]}"
                          f"&expected=false&until_ns={_now() + 2_000_000_000}&func_id=1 true\\0").encode())
            await reader.read()
        else:
            print("idle", flush=True)

path = Path(sys.argv[1])
samples = iter([decode(sys.argv[2])[1:]])
source = SimpleNamespace(model=TwinMkII.model, generation=43, mute_since=42,
                         poll=lambda: next(samples, None))
observer = Fixture(source, 0, path.parent)
source.sample_ns = _now()
asyncio.run(run_with_monitor(PanelMute(observer, path, write)))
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
def test_expired_sample_blocks_mute(observer):
    calls = []

    async def run():
        async with session(observer, lambda *args: calls.append(args)) as ctl, subscriber(ctl) as (r, w):
            panel_readback.time.now += panel_readback.PANEL_TIMEOUT_NS
            w.write(mute_request(ctl))
            assert (await frame(r))["error"] == "openapollo.panel_declined"
            assert not calls
    asyncio.run(run())


@_REAL_USER
@pytest.mark.parametrize("problem", ["io", "stale", "changed"])
def test_unknown_is_terminal_but_observer_keeps_running(observer, problem):
    def write(*_):
        if problem == "io":
            raise OSError("no receipt")
        return True

    async def run():
        async with session(observer, write) as ctl, subscriber(ctl) as (r, w):
            w.write(mute_request(ctl))
            if problem == "changed":
                while not ctl.pending:
                    await asyncio.sleep(.005)
                advance(observer, _MUTED.replace("raw 44", "raw 45"))
                assert (await frame(r))["data"] is True
            assert (await frame(r))["error"] == "openapollo.panel_unknown"
            advance(observer)
            assert ctl.invalid and not ctl.offer
            assert observer.state.get_value("/devices/0/DeviceOnline")
    asyncio.run(asyncio.wait_for(run(), 5))


@_REAL_USER
@pytest.mark.parametrize("client", ["engine-cli", "engine-panel", "engine-console"])
def test_client_confirms_real_published_readback(observer, monkeypatch, client):
    if client != "engine-cli" and not os.getenv("OA_TEST_PANEL_LOCAL"):
        pytest.skip("set OA_TEST_PANEL_LOCAL to a Console with local engine socket support")
    repo = Path(__file__).resolve().parents[2]
    tool = repo / "tools/oa-daemon-client.py"
    mute = observer.profile.mon + "/Mute/value"
    commands = []
    requests = []
    # A subprocess timestamps its guarded request with the OS clock.
    monkeypatch.setattr(panel_readback, "time", time)
    monkeypatch.setattr(daemon, "time", time)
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
        async with session(observer, write, real_time=True) as ctl:
            gen = observer.source.generation
            env = None
            if client == "engine-cli":
                cmd = [sys.executable, "-B", str(tool), "--engine-socket", ctl.path,
                       "panel", "--mute", "--json"]
            else:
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
                                  "await hits panel:Mute 1\nhits panel:Headphones(1) 0\nclick panel:Mute\n"
                                  f"await {after}\nawait hits panel:Mute 0\n"
                                  f"click @{x},{y}\nwait 100\n{after}\n{label}")
                assets = repo / "console-rs/tools/drive/fixtures/panel"
                env = dict(os.environ, XDG_CONFIG_HOME=str(ctl.path.parent / "config"),
                           CONSOLE_RESOURCES=str(assets))
                cmd = [os.environ["OA_TEST_PANEL_LOCAL"], "--engine-socket", ctl.path,
                       "--writes", "--layout", layout, "--drive", script]
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env)
            result = asyncio.create_task(proc.communicate())

            async def drive():
                muted = False
                while not result.done():
                    await asyncio.sleep(.02)
                    muted |= ctl.pending is not None
                    sample = _MUTED.replace("since 40", "since 0") if muted else _BASE
                    advance(observer, sample, real_time=True)
                return await result

            try:
                out, err = await asyncio.wait_for(drive(), 20)
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
            assert proc.returncode == 0, (out[-400:], err[-400:])
            if client == "engine-cli":
                assert json.loads(out) == dict(device="0", result="confirmed", snapshot={})
            else:
                # The repeated click must land within the original button.
                hit, = set(line for line in out.decode().splitlines() if line.startswith("hit panel:Mute ["))
                left, top, width, height = map(int, hit.removeprefix("hit panel:Mute [").rstrip("]").split(","))
                assert left <= x < left + width and top <= y < top + height, hit
                if layout == "console":
                    assert f"resources: {assets}".encode() in err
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
    calls = []

    def write(generation, deadline):
        calls.append((generation, deadline))
        return True

    async def run():
        async with session(observer, write) as ctl, subscriber(ctl) as (r, w), \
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
    calls = []

    async def run():
        async with session(observer, lambda *args: calls.append(args)) as ctl:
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
