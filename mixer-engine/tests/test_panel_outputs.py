# SPDX-License-Identifier: GPL-2.0-only
"""Replay through the observer with in-memory listeners and a fake ioctl."""
import asyncio
from contextlib import asynccontextmanager
import re
import stat
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import panel_mute
import panel_outputs
import panel_readback
import panel_socket
from panel_mute import PanelMute
from panel_outputs import PanelOutputs
from test_panel_observer import observer  # noqa: F401
from test_panel_readback import TEXT, source  # noqa: F401


BASE = TEXT.replace("phantom 1", "phantom 0").replace("link 1", "link 0")
HP = BASE.replace("raw 44", "raw 192")


def advance(ctl, text=BASE, since=41, manual=41, *, steps=1):
    observer = ctl.observer
    n = observer.source.generation + steps
    panel_readback.time.now = n * 100_000_000
    row = f"outputs since {since} manual {manual}\n"
    if isinstance(ctl, PanelMute):
        row = f"mute since {since}\n"
    observer.source.path.write_text(text.replace("41", str(n)) + row)
    assert observer.refresh_panel()


@pytest.fixture
def session(observer, monkeypatch):
    # No real UID, socket, network listener or ALSA backend.
    path = Mock()
    path.parent.resolve.return_value = path.parent
    path.parent.lstat.return_value = SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_uid=101)
    path.lstat.return_value = SimpleNamespace(st_ino=17)
    monkeypatch.setattr(panel_socket, "os", Mock(getuid=lambda: 101, geteuid=lambda: 101))
    monkeypatch.setattr(panel_socket, "_peer_uid", lambda writer: writer.uid)
    monkeypatch.setattr(panel_socket, "socket", Mock())
    server = Mock(start_serving=AsyncMock(), wait_closed=AsyncMock(), is_serving=lambda: True)
    monkeypatch.setattr(asyncio, "start_unix_server", AsyncMock(return_value=server))
    monkeypatch.setattr(panel_outputs, "_now", lambda: panel_readback.time.now)
    monkeypatch.setattr(panel_mute, "_now", lambda: panel_readback.time.now)

    @asynccontextmanager
    async def open_session(controller=PanelOutputs, initial=BASE):
        path.unlink.reset_mock()
        async with controller(observer, path, Mock(return_value=True)) as ctl:
            observer.server = Mock(is_serving=lambda: True)
            advance(ctl, initial)
            yield ctl
        assert not ctl.offer and observer.monitor is None
        observer.server = None
        path.unlink.assert_called_once()

    return open_session


def request(ctl, action="hp 44 192", *, age=0):
    deadline = panel_readback.time.now + 2_000_000_000 - age
    return f"{ctl.offer[:32]} {action} {deadline}\n".encode()


async def exchange(ctl, line, *, uid=101, eof=True, drain=None):
    reader = asyncio.StreamReader(limit=96)
    reader.feed_data(line)
    if eof:
        reader.feed_eof()
    writer = Mock(uid=uid, drain=AsyncMock(side_effect=drain))
    await ctl._accept(reader, writer)
    writer.close.assert_called_once()
    return writer.write.call_args.args[0] if writer.write.called else b""


async def wait_pending(ctl, task):
    async def wait():
        while ctl.pending is None:
            assert not task.done()
            await asyncio.sleep(.001)
    await asyncio.wait_for(wait(), 2)


@pytest.mark.parametrize("action,operation,old,new", [
    ("level 0 192", 1, "raw 0", "raw 192"), ("level 192 0", 1, "raw 192", "raw 0"),
    ("hp 44 192", 5, "raw 44", "raw 192"), ("hp 192 0", 5, "raw 192", "raw 0"),
    ("mute 0 1", 2, "mute 0", "mute 1"), ("mute 1 0", 2, "mute 1", "mute 0"),
    ("dim 0 1", 6, "dim 0", "dim 1"), ("dim 1 0", 6, "dim 1", "dim 0"),
    ("mono 0 1", 7, "mono 0", "mono 1"), ("mono 1 0", 7, "mono 1", "mono 0"),
])
def test_two_fresh_observations_and_bound_successor(session, action, operation, old, new):
    key, _, target = action.split()
    field = {"hp": "headphone raw 44", "level": "monitor raw 0", "mute": "mute 0",
             "dim": "dim 0", "mono": "mono 1"}[key]
    initial = BASE.replace(field, field.rsplit(" ", 1)[0] + " " + old.split()[-1])
    final = initial.replace(old, new)

    async def run():
        async with session(initial=initial) as ctl:
            prop = ctl.observer.state.get_prop_dict(ctl.property_path)
            assert prop["panel_control"] and prop["readonly"] and "panel_mute_only" not in prop
            assert prop["panel_backend"] == "twin-mkii-outputs-v1"
            assert re.fullmatch(r"[a-f0-9]{32} outputs level mute hp dim mono", ctl.offer)
            original = ctl.offer
            advance(ctl, initial)
            assert original == ctl.offer
            line = request(ctl, action, age=10)
            task = asyncio.create_task(exchange(ctl, line))
            await wait_pending(ctl, task)
            ctl.write.assert_called_once_with(operation, int(target), 43, 6_399_999_990)
            assert not ctl.offer and not await exchange(ctl, line)
            advance(ctl, final, since=45)
            assert not ctl.pending.done() and not ctl.offer
            advance(ctl, final, since=45)
            receipt = await task
            assert ctl.offer and ctl.offer != original
            assert receipt == b"applied " + ctl.offer[:32].encode() + b" " + line
            assert not await exchange(ctl, line)
            ctl.write.assert_called_once()
    asyncio.run(run())


def test_authentication_canonical_request_eof_and_stale_targets(session):
    async def run():
        async with session() as ctl:
            line = request(ctl)
            assert not await exchange(ctl, line, uid=102)
            for bad in (line + line, line + b" ", line.upper(), line.replace(b" 44", b" 044"),
                        line.replace(b" hp", b"  hp"), request(ctl, "direct 0 1"), b"x" * 100):
                assert not await exchange(ctl, bad)
            assert not await exchange(ctl, line, eof=False)
            for action, age in (("hp 44 44", 0), ("hp 45 192", 0), ("dim 0 2", 0),
                                ("level 0 193", 0), ("hp 44 192", 500_000_000), ("hp 44 192", -1)):
                stale = request(ctl, action, age=age)
                assert await exchange(ctl, stale) == b"declined " + stale
                assert not ctl.offer
                advance(ctl)
            ctl.write.assert_not_called()
            ctl.write.return_value = False
            line = request(ctl)
            assert await exchange(ctl, line) == b"declined " + line
            assert not ctl.invalid and not ctl.offer
    asyncio.run(run())


def test_expired_gesture_does_not_strand_clients_on_a_consumed_offer(session):
    async def run():
        async with session() as ctl:
            token = ctl.offer
            line = request(ctl)
            for _ in range(5):
                advance(ctl)
            assert ctl.offer == token
            assert await exchange(ctl, line) == b"declined " + line
            assert not ctl.offer and not ctl.invalid
            advance(ctl)
            assert ctl.offer and ctl.offer != token
            ctl.write.assert_not_called()
    asyncio.run(run())


def test_lost_client_after_definitive_refusal_does_not_disable_controls(session):
    async def run():
        async with session() as ctl:
            ctl.write.return_value = False
            await exchange(ctl, request(ctl), drain=OSError("client gone"))
            assert not ctl.invalid
            advance(ctl)
            assert ctl.offer
    asyncio.run(run())


def test_gap_hidden_motion_focus_and_same_generation_stop(session):
    async def run():
        async with session() as ctl:
            stale = request(ctl)
            advance(ctl, steps=5)
            assert ctl.offer and not ctl.offer.startswith(stale[:32].decode())
            assert await exchange(ctl, stale) == b"declined " + stale
            old = ctl.offer
            advance(ctl, since=49, manual=49)
            assert ctl.offer and ctl.offer != old
            old = ctl.offer
            advance(ctl, BASE.replace("unset", "headphone"), since=50, manual=50)
            assert ctl.offer and ctl.offer != old
            path = ctl.observer.source.path
            path.write_text(path.read_text().replace("since 50", "since 0"))
            assert not ctl.observer.refresh_panel() and not ctl.offer
            advance(ctl, TEXT, since=51, manual=51)
            assert not ctl.offer
            ctl.write.assert_not_called()
    asyncio.run(run())


@pytest.mark.parametrize("latest", [BASE, BASE.replace("raw 44", "raw 57")])
def test_manual_move_after_driver_receipt_before_first_sample_cancels_the_turn(session, latest):
    async def run():
        async with session() as ctl:
            line = request(ctl)
            task = asyncio.create_task(exchange(ctl, line))
            await wait_pending(ctl, task)
            advance(ctl, latest, since=44, manual=44)
            advance(ctl, latest, since=44, manual=44)
            assert await task == b"changed " + line
            assert not ctl.invalid and not ctl.offer
            advance(ctl, latest, since=44, manual=44)
            assert ctl.offer and not ctl.offer.startswith(line[:32].decode())
            assert ctl.write.call_count == 1
    asyncio.run(run())


@pytest.mark.parametrize("problem", ["hidden", "reversal", "focus", "independent"])
def test_verified_result_superseded_before_reply(session, problem):
    async def run():
        async with session() as ctl:
            line = request(ctl)
            task = asyncio.create_task(exchange(ctl, line))
            await wait_pending(ctl, task)
            advance(ctl, HP, since=44)
            latest = {"hidden": HP, "reversal": BASE, "focus": HP.replace("unset", "monitor"),
                      "independent": HP.replace("dim 0", "dim 1")}[problem]
            advance(ctl, latest, since=45, manual=45)
            assert await task == b"changed " + line
            assert not ctl.invalid and not ctl.offer
            advance(ctl, latest, since=45, manual=45)
            assert ctl.offer
            assert ctl.baseline == panel_readback.decode(latest)[1]
    asyncio.run(run())


@pytest.mark.parametrize("problem", ["no-target", "io", "timeout", "lost-reply", "gap", "stop"])
def test_unknown_disables_edits_only(session, problem, monkeypatch):
    async def run():
        async with session() as ctl:
            if problem == "timeout":
                monkeypatch.setattr(panel_outputs, "PANEL_TIMEOUT_NS", 10_000_000)
            if problem == "io":
                ctl.write.side_effect = OSError("ambiguous")
            failure = OSError("client lost") if problem == "lost-reply" else None
            task = asyncio.create_task(exchange(ctl, request(ctl), drain=failure))
            if problem not in ("io", "timeout"):
                await wait_pending(ctl, task)
                advance(ctl, BASE if problem == "no-target" else HP,
                        since=44, steps=5 if problem == "gap" else 1)
                advance(ctl, HP, since=0 if problem == "stop" else 44)
            assert not await task or problem == "lost-reply"
            advance(ctl, HP, since=44)
            assert ctl.invalid and not ctl.offer
            assert ctl.observer.state.get_value("/devices/0/DeviceOnline")
    asyncio.run(run())


@pytest.mark.parametrize("reason", ["close", "delay", "competing"])
def test_queued_worker_rechecks_before_driver(session, monkeypatch, reason):
    async def run():
        async with session() as ctl:
            line = request(ctl)

            async def delay(fn, *args):
                assert not ctl.offer and not ctl.idle.is_set()
                assert not await exchange(ctl, line)
                if reason == "close":
                    ctl.close()
                elif reason == "delay":
                    panel_readback.time.now += 500_000_000
                else:
                    advance(ctl, since=44, manual=44)
                return fn(*args)

            monkeypatch.setattr(asyncio, "to_thread", delay)
            assert await exchange(ctl, line) == b"declined " + line
            assert ctl.idle.is_set()
            ctl.write.assert_not_called()
    asyncio.run(run())


def test_existing_mute_observer_stays_one_way(session):
    async def run():
        async with session(PanelMute) as ctl:
            prop = ctl.observer.state.get_prop_dict(ctl.property_path)
            assert prop["panel_mute_only"] is True and prop["panel_backend"] == "twin-mkii-v1"
            assert not await exchange(ctl, request(ctl))
            assert not await exchange(ctl, (ctl.offer + " 0\n").encode())
            ctl.write.assert_not_called()
            line = (ctl.offer + " 1\n").encode()
            task = asyncio.create_task(exchange(ctl, line))
            await wait_pending(ctl, task)
            advance(ctl, BASE.replace("mute 0", "mute 1"), since=0)
            assert await task == b"applied " + line
            ctl.write.assert_called_once_with(43, 6_300_000_000)
            assert not ctl.offer
    asyncio.run(run())


def test_connection_cannot_switch_grants_while_reading(session):
    async def run():
        async with session() as ctl:
            # Even a complete request for the *new* grant cannot use an old connection.
            sent = []

            def receive(separator):
                advance(ctl, since=44, manual=44)
                sent.append(request(ctl))
                return sent[0]

            reader = Mock(readuntil=AsyncMock(side_effect=receive), read=AsyncMock(return_value=b""))
            writer = Mock(uid=101, drain=AsyncMock())
            await ctl._accept(reader, writer)
            writer.write.assert_called_once_with(b"declined " + sent[0])
            ctl.write.assert_not_called()
    asyncio.run(run())


@pytest.mark.parametrize("shutdown", [False, True])
def test_observation_and_exit_during_ioctl(session, shutdown):
    import threading

    async def run():
        loop = asyncio.get_running_loop()
        started, release = asyncio.Event(), threading.Event()

        def ioctl(*args):
            loop.call_soon_threadsafe(started.set)
            assert release.wait(2)
            return True

        async with session() as ctl:
            ctl.write.side_effect = ioctl
            line = request(ctl)
            task = asyncio.create_task(exchange(ctl, line))
            try:
                await asyncio.wait_for(started.wait(), 1)
                advance(ctl, HP, since=0)
                assert not ctl.offer and not ctl.idle.is_set()
                if shutdown:
                    ctl.close()
                    ctl.path.unlink.assert_not_called()
                else:
                    # An unrelated edit and return before the worker hands
                    # the kernel receipt to the event loop must remain visible.
                    advance(ctl, HP.replace("mono 1", "mono 0"), since=0, manual=45)
                    advance(ctl, HP, since=0, manual=46)
            finally:
                release.set()
            if shutdown:
                assert not await task
            else:
                await wait_pending(ctl, task)
                advance(ctl, HP, since=46, manual=46)
                advance(ctl, HP, since=46, manual=46)
                assert await task == b"changed " + line
            assert ctl.idle.is_set() and not ctl.offer
    asyncio.run(run())


def test_unexpired_replay_after_owner_restart_is_unknown(session):
    async def run():
        async with session() as first:
            line = request(first)
            task = asyncio.create_task(exchange(first, line))
            await wait_pending(first, task)
            advance(first, HP, since=44)
            advance(first, HP, since=44)
            assert (await task).startswith(b"applied ")
        async with session(initial=HP) as second:
            assert panel_readback.time.now < int(line.split()[-1])
            assert not await exchange(second, line)
            second.write.assert_not_called()
            assert second.offer and not second.invalid
    asyncio.run(run())
