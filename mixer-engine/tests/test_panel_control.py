# SPDX-License-Identifier: GPL-2.0-only
"""Real loopback protocol and CLI against the existing simulated panel."""
import asyncio
import errno
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import panel_alsa
import panel_audio
import panel_control as control
from panel_fixture import Panel, cli, running, wait
from test_panel_monitor import request, unprivileged


@unprivileged
def test_desktop_controls_and_readback():
    async def run():
        async with running(runtime=True) as (session, source, port):
            assert session.options == ("mute", "direct1", "direct2")
            code, out, err = await cli(session, port, "--meters", verb="panel")
            assert code == 0 and "Local controls mute, direct1, direct2" in out, (code, out, err)
            for args in (("level", "-96"), ("mute", "on"), ("level", "-90"), ("dim", "on")):
                assert (await cli(session, port, *args))[0] == 1
            assert not source.applied
            for channel, setting, route in ((1, "on", "input1"), (2, "on", "on"),
                                            (1, "off", "input2"), (2, "off", "off")):
                await wait(lambda: session.nonce)
                code, out, err = await cli(session, port, "--socket", session.path, str(channel),
                                           "direct", setting, verb="input")
                assert not code and setting.upper() in out, (code, out, err)
                assert session.route == source.direct == route
                assert source.state == (0, True)
            for action, target, wanted in (("mute", "off", (0, False)), ("level", "-90", (12, False)),
                                            ("mute", "on", (12, True)), ("level", "-92.5", (7, True)),
                                            ("mute", "off", (7, False))):
                await wait(lambda: session.nonce)
                code, out, err = await cli(session, port, action, target)
                assert not code and "Panel confirmed" in out, (code, out, err)
                assert source.state == wanted
            assert not session.invalid
            assert (await cli(session, port, "level", "-86"))[0] == 1
            assert (await cli(session, port, "--socket", session.path, "--input", "1",
                              "on", verb="direct"))[0] == 1
            assert (await cli(session, port, control.PanelControls.property_path + "/value",
                              "true", verb="set"))[0] == 1
            assert source.state == (7, False) and source.direct == "off"
    asyncio.run(run())


@unprivileged
@pytest.mark.parametrize("bench", [True, False])
def test_live_monitor_effects(bench):
    async def run():
        async with running(runtime=True, bench=bench) as (session, source, port):
            async def change(key, target, *, ok=True):
                await wait(lambda: session.nonce)
                previous = source.applied
                result = await cli(session, port, key, target)
                assert result[0] == (0 if ok else 1), result
                if not ok:
                    assert source.applied is previous
                panel_audio.validate_panel(source.current, h5=bench, controls=session)

            await change("mute", "off")
            await change("level", "-90")
            for key, other in (("dim", "mono"), ("mono", "dim")):
                await change(key, "on")
                assert source.current[control.FIELDS[key]]
                assert set(session.options) == {"level", "mute", key}
                await change(other, "on", ok=False)
                await change("level", "-89.5", ok=False)
                await change(key, "off")
                assert not source.current[control.FIELDS[key]]
            await change("dim", "on")
            # A change made under DIM cannot authorize a louder restore.
            source.applied.update(monitor_level_raw=13)
            await wait(lambda: "dim" not in session.options)
            await change("dim", "off", ok=False)
            await change("mute", "on")
            await change("mute", "off", ok=False)
            await change("level", "-96")
            await change("dim", "off")
            assert source.state == (0, True) and not session.invalid
    asyncio.run(run())


def test_physical_effects_and_restore_ceiling():
    source = Panel()
    state = source.poll()[0]
    for level in (1, 136):
        state.update(monitor_level_raw=level, monitor_mute=False)
        assert control.capabilities(state, False, level) == ("level", "mute", "dim", "mono")
        for change in (dict(monitor_level_raw=137), dict(monitor_mute=True),
                       dict(direct_monitor="input2"), dict(monitor_level_raw=0)):
            assert "dim" not in control.capabilities(dict(state, **change), False, 148)
        dim = dict(state, monitor_dim=True)
        assert "dim" not in control.capabilities(dim, False, level - 1)
        both = dict(dim, monitor_mono=True)
        assert control.capabilities(both, False, level) == ("level", "mute")
        assert control.capabilities(dict(both, monitor_level_raw=0, monitor_mute=True),
                                    False, 0) == ("dim", "mono")


@unprivileged
def test_unrequested_effect_stops_bench_but_preserves_desktop_route():
    async def run():
        async with running(runtime=True, bench=True) as (session, source, port):
            source.applied = dict(source.current, monitor_dim=True)
            # Sampling (e.g. before the audio guard was attached) must
            # never turn a front-panel change into a confirmed write.
            session.sample(source.applied)
            assert session.previous["monitor_dim"]
            session.observer.audio_guard = lambda state: panel_audio.validate_panel(
                state, h5=True, controls=session)
            with pytest.raises(ValueError, match="effect"):
                session.observer.refresh_panel()
        async with running(runtime=True) as (session, source, port):
            session.observer.audio_guard = lambda state: panel_audio.validate_panel(
                state, controls=session)
            source.applied = dict(source.current, monitor_dim=True)
            assert session.observer.refresh_panel()
            assert "direct1" not in session.options
            source.applied = None
            assert session.observer.refresh_panel()
            assert (await cli(session, port, "--socket", session.path, "1", "direct", "on",
                              verb="input"))[0] == 0
            source.applied.update(monitor_dim=True, monitor_mono=True)
            assert session.observer.refresh_panel()
            assert session.route == "input1" and not session.options
            source.applied.update(monitor_level_raw=64, monitor_mute=False)
            assert session.observer.refresh_panel()
            assert set(session.options) == {"level", "mute"}
            assert not session.accepts_effects(dict(source.current, direct_monitor="changing"))
            assert not session.invalid
            with pytest.raises(ValueError, match="DIM"):
                panel_audio.validate_panel(dict(source.current, direct_monitor="off"))
    asyncio.run(run())


@unprivileged
def test_parked_bench_controls():
    async def run():
        async with running(runtime=True, bench=True) as (session, source, port):
            assert session.options == tuple(control.OPERATIONS)
            for ch in ("1", "2"):
                assert "pad" + ch not in session.options
                assert control.Change("pad" + ch, 1, 0, 0).expected(source.current) is None
                bad = await cli(session, port, "--socket", session.path, ch,
                                "pad", "on", verb="input")
                assert bad[0] == 2, bad
            for action, target in (("hp", "-80"), ("dim", "on"), ("mono", "on")):
                await wait(lambda: session.nonce)
                result = await cli(session, port, action, target)
                assert result[0] == 0, result
            await wait(lambda: session.nonce)
            assert "level" not in session.options and "mute" not in session.options
            assert (await cli(session, port, "hp", "-79"))[0] == 1
            for ch in ("1", "2"):
                for action, target in (("gain", "38"), ("hpf", "on" if ch == "1" else "off"),
                                       ("phase", "on" if ch == "1" else "off")):
                    await wait(lambda: session.nonce)
                    result = await cli(session, port, "--socket", session.path, ch,
                                       action, target, verb="input")
                    assert not result[0], result
                assert source.applied[f"preamp_{int(ch)-1}_gain"] == 38
            assert not session.invalid and source.state == (0, True) and source.direct == "off"
            assert source.applied["hp1_level_raw"] == 32
            assert source.applied["monitor_dim"] and source.applied["monitor_mono"]
    asyncio.run(run())


@unprivileged
def test_changed_and_replayed_clicks():
    async def run():
        async with running(runtime=True) as (session, source, port):
            line = f"{session.nonce} mute 0\n".encode()
            source.gain = 38
            await wait(lambda: session.nonce.encode() != line[:32])
            assert await request(session.path, line) == b"declined " + line
            line = f"{session.nonce} mute 0\n".encode()
            assert not await request(session.path, line + line)
            assert not source.applied
            replies = await asyncio.gather(request(session.path, line), request(session.path, line))
            assert sorted(replies) == [b"applied " + line, b"declined " + line]
            assert await request(session.path, line) == b"declined " + line
            assert not session.invalid and source.state == (0, False)
    asyncio.run(run())


def test_idle_nonce_pins_generation_but_expires_on_gap(monkeypatch):
    stamp = [1.]
    monkeypatch.setattr(control, "_now", lambda: stamp[0])
    source = Panel()
    source.state = (0, True)
    observer = SimpleNamespace(source=source, _push_to_clients=Mock())
    session = control.PanelControls(observer, None)
    session.activate(Mock())
    session.sample(source.poll()[0])
    first = session.nonce
    for _ in range(150):
        stamp[0] += .1
        session.sample(source.poll()[0])
    assert session.nonce == first and session.generation == 1 and source.generation == 151
    source.state = (1, True)
    session.sample(source.poll()[0])
    assert session.nonce != first and session.generation == 152
    assert "mute" not in session.options
    second = session.nonce
    stamp[0] += .6
    session.sample(source.poll()[0])
    assert session.nonce != second and session.generation == 153


@unprivileged
@pytest.mark.parametrize("failure", ["stale", "unknown", "missing", "collateral"])
def test_failed_dispatch(failure):
    async def run():
        async with running(runtime=True) as (session, source, port):
            old = session.nonce
            generation = session.generation

            def write(change):
                assert change.generation == generation
                if failure == "stale":
                    raise OSError(errno.ESTALE, "stale")
                if failure == "unknown":
                    raise OSError(errno.EIO, "unknown")
                if failure == "collateral":
                    source.write(change)
                    source.applied["preamp_1_gain"] = 38

            session.write = write
            await wait(lambda: source.generation > generation)
            result = await cli(session, port, "mute", "off")
            assert result[0] == 1 and "confirmed" not in result[1]
            if failure == "stale":
                assert not session.invalid and "declined" in result[2]
                await wait(lambda: session.nonce and session.nonce != old)
                session.write = source.write
                assert (await cli(session, port, "mute", "off"))[0] == 0
            else:
                assert session.invalid and not session.nonce and "Do not retry" in result[2]
                with pytest.raises(ValueError, match="unconfirmed"):
                    panel_audio.validate_panel(source.poll()[0], controls=session)
    asyncio.run(run())


def test_alsa_lease(monkeypatch):
    # Exercise the actual libasound opaque types and 64-bit value accessors.
    # Stand in only for operations which would open or ioctl a real card.
    import ctypes as c
    try:
        lib = c.CDLL("libasound.so.2")
    except OSError:
        pytest.skip("needs libasound")
    monkeypatch.setattr(panel_alsa.c, "CDLL", lambda name: lib)
    source = SimpleNamespace(binding=lambda: 1, identity=1)
    # Resolve each real symbol first so the mocks cannot hide a missing API.
    def replace(name, value):
        getattr(lib, name)
        setattr(lib, name, Mock(return_value=value))

    for name in ("hw_open", "elem_info", "elem_lock", "elem_write", "close"):
        replace(f"snd_ctl_{name}", 0)
    for name, value in (("get_type", 6), ("get_count", 4), ("is_writable", 1), ("is_volatile", 1),
                        ("is_readable", 0), ("is_user", 0)):
        replace(f"snd_ctl_elem_info_{name}", value)
    lib.snd_ctl_elem_value_get_integer64.restype = c.c_longlong
    lib.snd_ctl_elem_value_get_name.restype = c.c_char_p
    with panel_alsa.control(3, source) as write:
        codes = [*range(1, 10), 12, 13, 14, 15]
        for code, key in zip(codes, control.OPERATIONS, strict=True):
            change = control.Change(key, 1, 2**45, 2**60)
            write(change)
            arg = lib.snd_ctl_elem_write.call_args.args[1]
            assert lib.snd_ctl_elem_value_get_name(arg) == panel_alsa.NAME
            assert [lib.snd_ctl_elem_value_get_integer64(arg, i) for i in range(4)] == [
                code, 1, 2**45, 2**60]
        source.identity = 2
        with pytest.raises(OSError, match="changed"):
            write(change)
    assert lib.snd_ctl_elem_write.call_count == len(control.OPERATIONS)
    for call in (lib.snd_ctl_hw_open, lib.snd_ctl_elem_lock, lib.snd_ctl_close):
        call.assert_called_once()
    source.identity = 1
    lib.snd_ctl_elem_info_get_count.return_value = 5
    with pytest.raises(ValueError, match="unexpected"):
        with panel_alsa.control(3, source):
            pytest.fail("accepted unexpected control")
    assert lib.snd_ctl_close.call_count == 2


@unprivileged
@pytest.mark.parametrize("owner", ["desktop", "h5"])
def test_stereo_lifetime(tmp_path, monkeypatch, owner):
    from contextlib import contextmanager
    import time
    from ua_mixer_daemon import PanelObserver

    source = Panel()
    source.state = (0, True)
    source.last = time.monotonic()
    observer = PanelObserver(source, 0, tmp_path)
    runtime = tmp_path / "user"
    runtime.mkdir(mode=0o700)
    path = runtime / "open-apollo/monitor.sock"
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(panel_audio, "device_config", lambda *args: "simulated")
    checks = Mock()
    monkeypatch.setattr(panel_audio, "check_owner", checks)
    events = []

    @contextmanager
    def lease(card, panel):
        assert card == 3 and panel is source and not observer.monitor.nonce
        events.append("lease")
        try:
            yield panel.write
        finally:
            assert not path.exists()
            events.append("close")

    async def serve(folder, config, check, announce, **kwargs):
        assert config() == "simulated"
        assert path.is_socket() and not observer.monitor.nonce
        check()
        announce(folder)
        await wait(lambda: observer.monitor.nonce)
        assert ("hp" in observer.monitor.options) == (owner == "h5")
        port = observer.server.sockets[0].getsockname()[1]
        args = ("1", "direct", "on")
        result = await cli(observer.monitor, port, *args, verb="input")
        assert result[0] == 0, result
        assert source.direct == "input1"
        check()
        result = await cli(observer.monitor, port, "1", "direct", "off", verb="input")
        assert result[0] == 0, result
        check()
        events.append("shutdown")

    monkeypatch.setattr(panel_alsa, "control", lease)
    monkeypatch.setattr(panel_audio, "serve", serve)
    source.last = time.monotonic()
    asyncio.run(panel_audio.run(observer, 3, owner=owner, monitor_socket=path))
    assert events == ["lease", "shutdown", "close"]
    assert observer.monitor is None and not observer.server.is_serving()
    assert all(c.args == (owner,) for c in checks.call_args_list)


@unprivileged
def test_exit_during_pending_control():
    import threading

    async def run():
        context = running(runtime=True)
        session, source, _ = await context.__aenter__()
        entered, release = threading.Event(), threading.Event()

        def dispatch(change):
            entered.set()
            assert release.wait(5)
            source.write(change)

        session.write = dispatch
        line = f"{session.nonce} mute 0\n".encode()
        response = asyncio.create_task(request(session.path, line))
        await wait(entered.is_set)
        closing = asyncio.create_task(context.__aexit__(None, None, None))
        try:
            await wait(lambda: session.invalid)
            assert not session.idle.is_set() and not closing.done()
        finally:
            release.set()
        await asyncio.wait_for(closing, 3)
        assert not await response
        assert session.idle.is_set() and not session.path.exists()

    asyncio.run(run())
