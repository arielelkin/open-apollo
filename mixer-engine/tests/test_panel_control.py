# SPDX-License-Identifier: GPL-2.0-only
"""Isolated fake card, in-memory Console requests and a private Unix socket."""
import asyncio
import errno
import json
import os
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

import panel_alsa
import panel_control as control
import ua_mixer_daemon as daemon
from panel_fixture import TEXT, source as source
from protocol import parse_command
from test_oa_daemon_client import client as client


class Session:
    def __init__(self, source, tmp_path):
        self.source = source
        self.observer = daemon.PanelObserver(source, 0, tmp_path)
        self.writes = []
        self.generation = self.floor = 41
        self.count = 0
        self.row = TEXT.replace("phantom 1", "phantom 0")
        self.socket = tmp_path / "m.sock"
        self.owner = control.PanelControls(self.observer, self.socket, self.write)

    def write(self, change):
        self.writes.append(change)

    def poll(self, *, observe=True):
        self.generation += 1
        self.source.path.write_text(self.row.replace("generation 41", f"generation {self.generation}") +
            f"controls attempted {self.count} published {self.count} verified {self.count} busy 0 invalid 0\n"
            f"panel changed generation {self.floor}\n"
            f"panel sample_ns {control.now_ns()} words 00000000 00000000 00000000 00000000\n")
        if observe:
            self.observer.refresh_panel()

    async def service(self, task):
        seen = len(self.writes)
        while not task.done():
            await asyncio.sleep(.01)
            if seen < len(self.writes):
                edit = self.writes[seen]
                field, value = edit.expected(self.owner.values)
                old = self.owner.values[field]
                label = {"monitor_level_raw": "monitor raw", "monitor_mute": "mute",
                         "hp1_level_raw": "headphone raw", "direct_monitor": "direct monitor"}[field]
                if field != "direct_monitor":
                    self.count += 1
                    old, value = int(old), int(value)
                self.row = self.row.replace(f"{label} {old}", f"{label} {value}")
                self.floor = self.generation + 1
                seen += 1
            self.poll()
        return await task

    def send(self, command):
        self.peer = Mock(ubjson=False, helper=False)
        self.observer._dispatch_cmd(self.peer, parse_command(command))

    def messages(self, *args):
        yield {"path": "/devices/0", "data": "untagged"}
        yield json.loads(self.peer.send.call_args.args[0][:-1])


@pytest.fixture
def session(source):
    if not os.getuid():
        pytest.skip("local owner runs unprivileged")
    # A deep checkout or a long pytest test name can exceed Linux sun_path.
    with TemporaryDirectory(prefix="oa-", dir="/tmp") as work:
        yield Session(source, Path(work))


def test_cli_and_orderly_shutdown(session, client, monkeypatch, capsys):
    session.sock = MagicMock()
    monkeypatch.setattr(client, "Conn", lambda *args: session)

    async def run():
        async with session.owner as owner:
            session.poll()
            session.poll()
            assert owner.nonce
            session.send("set /devices/0/inputs/0/DirectMonitor/value?func_id=1 on")
            assert "read-only" in list(session.messages())[-1]["error"]
            assert client.main(["panel"]) == 0
            assert "HP -74 dB" in capsys.readouterr().out
            session.row = session.row.replace("hiz1 0", "hiz1 1")
            session.poll()
            assert client.main(["panel"]) == 0
            output = capsys.readouterr().out
            assert "Input 1 Hi-Z" in output and "Input 2 Line" in output
            session.row = session.row.replace("hiz1 1", "hiz1 0")
            session.poll()
            for words in ("monitor level -52.5", "monitor mute off", "monitor hp -63",
                          "input 2 direct on", "input 1 direct on"):
                argv = words.split() + ["--socket", str(session.socket)]
                task = asyncio.create_task(asyncio.to_thread(client.main, argv))
                assert await session.service(task) == 0
            assert owner.values["direct_monitor"] == "on"
            assert owner.values["preamp_0_gain"] == 38
            await session.service(asyncio.create_task(owner.shutdown()))
            assert owner.values["direct_monitor"] == "off"
            assert [(w.operation, w.target) for w in session.writes] == [
                ("level", 87), ("mute", 0), ("hp", 66), ("direct2", 1),
                ("direct1", 1), ("direct1", 0), ("direct2", 0)]
        assert not session.socket.exists()
    asyncio.run(run())


def test_repeated_cancellation_keeps_lease(session):
    release = threading.Event()

    async def run():
        started = asyncio.Event()
        loop = asyncio.get_running_loop()

        def blocked_write(change):
            loop.call_soon_threadsafe(started.set)
            assert release.wait(2)

        async with session.owner as owner:
            session.poll()
            session.poll()
            owner.write = blocked_write
            task = asyncio.create_task(owner._apply("hp", 35))
            try:
                await asyncio.wait_for(started.wait(), 1)
                for _ in range(2):
                    task.cancel()
                    await asyncio.wait({task}, timeout=.01)
                    assert not owner.idle.is_set() and not task.done()
            finally:
                release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert owner.idle.is_set() and owner.invalid and owner.failed.is_set()
    asyncio.run(run())


@pytest.mark.parametrize("case", ["first", "unknown", "lost", "changed"])
def test_shutdown_requires_current_route(session, case):
    async def run():
        async with session.owner as owner:
            if case in ("first", "unknown"):
                route = "input1" if case == "first" else "unknown"
                session.row = session.row.replace("direct monitor off", "direct monitor " + route)
            session.poll()
            if case != "first":
                session.poll()
            if case == "lost":
                session.source.path.write_text(session.source.record.replace("invalid 0", "invalid 1"))
            if case == "changed":
                session.row = session.row.replace("direct monitor off", "direct monitor input1")
                session.poll(observe=False)
            with pytest.raises(RuntimeError):
                await owner.shutdown()
            assert not session.writes and not owner.nonce
    asyncio.run(run())


def test_shutdown_allows_knob_motion_only_for_send_off(session):
    async def run():
        async with session.owner as owner:
            session.row = session.row.replace("direct monitor off", "direct monitor input1")
            session.poll()
            session.poll()
            # A new sample reached the driver before the observer polled it.
            session.floor = session.generation + 1
            session.row = session.row.replace("monitor raw 84", "monitor raw 83")
            session.poll(observe=False)
            newer = session.generation
            assert await owner._apply("mute", 0) == "declined"
            assert not session.writes
            await session.service(asyncio.create_task(owner.shutdown()))
            assert [(w.operation, w.target) for w in session.writes] == [("direct1", 0)]
            assert session.writes[0].generation >= newer
            assert owner.values["direct_monitor"] == "off"
    asyncio.run(run())


@pytest.mark.parametrize("error", [errno.ESTALE, errno.EIO])
def test_shutdown_never_repeats_a_write(session, error):
    async def run():
        async with session.owner as owner:
            session.row = session.row.replace("direct monitor off", "direct monitor on")
            session.poll()
            session.poll()
            owner.write = Mock(side_effect=OSError(error, "failed"))
            with pytest.raises(RuntimeError if error == errno.ESTALE else OSError):
                await owner.shutdown()
            owner.write.assert_called_once()
            assert owner.invalid == (error == errno.EIO)
    asyncio.run(run())


def test_stale_grants_and_inflight(session, client):
    async def run():
        async with session.owner as owner:
            session.poll()
            session.poll()
            nonce = owner.nonce
            session.floor = session.generation + 1
            session.poll()
            assert nonce != owner.nonce
            args = SimpleNamespace(timeout=1, socket=str(session.socket))
            assert await asyncio.to_thread(client.twin.accept_offer, args, nonce + " level 5") == "declined"
            assert await owner._apply("gain1", 1) == "declined"
            assert await owner._apply("direct2", 2) == "declined"
            assert await owner._apply("hp", 193) == "declined"
            assert await owner._apply("mute", 1) == "declined"
            task = asyncio.create_task(owner._apply("hp", 35))
            await asyncio.sleep(0)
            assert not owner.nonce and await owner._apply("mute", 0) == "declined"
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert owner.invalid and owner.idle.is_set()
    asyncio.run(run())


@pytest.mark.parametrize("flag", ["preamp_0_hiz", "preamp_0_link", "preamp_1_link",
                                  "preamp_0_48v", "preamp_1_48v"])
def test_input_guard(flag):
    from panel_readback import decode
    _, values, _ = decode(TEXT.replace("phantom 1", "phantom 0"))
    values[flag] = True
    assert control.capabilities(values) == ("level", "mute", "hp")
    assert control.Change("direct2", 1, 1, 1).expected(values) is None
    values["direct_monitor"] = "input2"
    assert control.Change("direct2", 0, 1, 1).expected(values) == ("direct_monitor", "off")


@pytest.mark.parametrize("verified", [False, True])
def test_counter_and_knob_confirmation(session, verified):
    async def run():
        async with session.owner as owner:
            session.poll()
            session.poll()
            task = asyncio.create_task(owner._apply("hp", 45))
            while not session.writes and not task.done():
                await asyncio.sleep(.005)
            session.count = int(verified)
            session.floor = session.generation + 1
            session.row = session.row.replace("raw 44", "raw 46" if verified else "raw 45")
            while not task.done():
                session.poll()
                await asyncio.sleep(.02)
            assert await task == ("changed" if verified else None)
            assert owner.invalid is not verified
    asyncio.run(run())


@pytest.mark.parametrize("reason", [errno.ESTALE, errno.EBUSY])
def test_declined_and_lost_card(session, reason):
    async def run():
        async with session.owner as owner:
            session.poll()
            session.poll()
            owner.write = Mock(side_effect=OSError(reason, "before publication"))
            assert await owner._apply("hp", 45) == "declined"
            assert not owner.invalid and not owner.nonce
            session.poll()
            assert owner.nonce
            session.source.path.unlink()
            with pytest.raises(FileNotFoundError):
                await owner._apply("direct1", 1)
            assert owner.invalid and owner.failed.is_set()
            owner.write.assert_called_once()
    asyncio.run(run())


@pytest.mark.parametrize("argv", ["monitor level -0.3", "monitor hp 0.5", "input 1 direct 1",
                                  "input 3 direct on", "input 1 gain 45", "monitor mute on --host remote"])
def test_invalid_cli(client, monkeypatch, argv):
    monkeypatch.setattr(client, "Conn", lambda *a: pytest.fail("opened a connection"))
    with pytest.raises(SystemExit):
        client.main(argv.split() + ["--socket", "/tmp/unused"])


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
        codes = range(1, 6)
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


def test_foreground_signals_and_mode(session, monkeypatch):
    from contextlib import nullcontext
    import signal

    async def run():
        signal_handlers = {}
        loop = asyncio.get_running_loop()
        monkeypatch.setattr(loop, "add_signal_handler", signal_handlers.__setitem__)
        monkeypatch.setattr(loop, "remove_signal_handler", signal_handlers.pop)
        lease = Mock(return_value=nullcontext(session.write))
        monkeypatch.setattr(panel_alsa, "control", lease)
        mode = control.hardware.PANEL_BDF.with_name("mkii_controls")
        mode.write_text("0")
        with pytest.raises(RuntimeError, match="mkii_controls=3"):
            await control.run(session.observer, 4, session.socket)
        lease.assert_not_called()
        mode.write_text("3")

        async def observe():
            session.poll()
            session.poll()
            assert session.observer.monitor.nonce
            signal_handlers[signal.SIGTERM]()
            await asyncio.Event().wait()

        session.observer.observe = observe
        await control.run(session.observer, 4, session.socket)
        assert not signal_handlers and session.observer.monitor is None
        lease.assert_called_once_with(4, session.source)
        assert not session.writes and not session.socket.exists()

    asyncio.run(run())


def test_readback_expiry_and_duplicates(session):
    async def run():
        async with session.owner as owner:
            session.poll()
            session.poll()
            record = session.source.record
            assert owner.nonce
            with pytest.raises(RuntimeError):
                control.receipt(record + "controls attempted 0 published 0 verified 0 busy 0 invalid 0\n")
            with pytest.raises(RuntimeError):
                control.receipt(record.replace("invalid 0", "invalid 1"))
            session.source.path.write_text(record.replace(str(owner.status.stamp), "1"))
            session.observer.refresh_panel()
            assert not owner.nonce
            assert await owner._apply("mute", 0) == "declined"
            assert not session.writes

    asyncio.run(run())
