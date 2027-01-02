# SPDX-License-Identifier: GPL-2.0-only
"""Replay through the observer with in-memory listeners and a fake ioctl."""
import asyncio
from contextlib import asynccontextmanager
import json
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
from test_console_gain import MemoryWriter, decode
from ua_mixer_daemon import MixerClient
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
    async def open_session(controller=PanelOutputs, initial=BASE, *, engine=False):
        path.unlink.reset_mock()
        async with controller(observer, path, Mock(return_value=True), engine=engine) as ctl:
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


def peer(ctl, *, local=True):
    writer = MemoryWriter()
    writer.drain = AsyncMock()
    writer.transport = Mock()
    client = MixerClient(None, writer)
    if local:
        ctl.peers.add(writer)
        client.panel_since = panel_readback.time.now
    return client


def send(ctl, client, request):
    ctl.observer._feed_client_data(client, (request + "\0").encode())


def edit(ctl, path, before="-74.0", target="0.0"):
    nonce = ctl.offer[:32]
    deadline = panel_readback.time.now + 2_000_000_000
    return (f"set {path}?if_panel={nonce}&expected={before}&until_ns={deadline}"
            f"&func_id=7 {target}")


def test_engine_output_actions_and_confirmed_receipts(session):
    async def run():
        async with session(engine=True) as ctl:
            state, profile = ctl.observer.state, ctl.observer.profile
            mon, hp = profile.mon, profile.hp
            controls = state.get_prop_dict(ctl.property_path)
            assert controls["panel_control"] and controls["readonly"] and "panel_mute_only" not in controls
            assert controls["panel_backend"] == "engine-v1" and controls["type"] == "string"
            assert state.get_value("/devices/0/PanelReadOnly") is True
            level, phones = mon + "/CRMonitorLevel", hp + "/CRMonitorLevel"
            mute, dim, mono = mon + "/Mute", mon + "/DimOn", mon + "/MixToMono"
            actions = {p: state.get_prop_dict(p)["panel_action"] for p in state.all_paths()
                       if "panel_action" in state.get_prop_dict(p)}
            assert actions == {level: "level", phones: "hp", mute: "mute", dim: "dim", mono: "mono"}
            client = peer(ctl)
            sample = BASE
            for prop, target, op, raw, old, new in [
                (level, -0.5, 1, 191, "raw 0", "raw 191"),
                (level, 0.0, 1, 192, "raw 191", "raw 192"),
                (phones, -96.0, 5, 0, "raw 44", "raw 0"),
                (mute, True, 2, 1, "mute 0", "mute 1"),
                (mute, False, 2, 0, "mute 1", "mute 0"),
                (dim, True, 6, 1, "dim 0", "dim 1"),
                (mono, False, 7, 0, "mono 1", "mono 0"),
            ]:
                info = state.get_prop_dict(prop)
                assert info["readonly"] and info["panel_readback"]
                assert info["type"] == ("bool" if type(target) is bool else "float")
                generation, nonce = ctl.generation, ctl.offer[:32]
                path, before = prop + "/value", json.dumps(state.get_value(prop))
                deadline = panel_readback.time.now + 2_000_000_000
                line = edit(ctl, path, before, json.dumps(target))
                send(ctl, client, line)
                assert not ctl.offer and not ctl.idle.is_set()
                assert json.dumps(state.get_value(prop)) == before
                await wait_pending(ctl, ctl.task)
                ctl.write.assert_called_once_with(op, raw, generation, deadline)
                sample = sample.replace(old, new)
                advance(ctl, sample, since=generation + 1)
                assert not client.writer.frames and not ctl.offer
                advance(ctl, sample, since=generation + 1)
                await ctl.task
                assert re.fullmatch(r"[a-f0-9]{32} outputs level mute hp dim mono", ctl.offer)
                assert ctl.offer[:32] != nonce
                params = dict(if_panel=nonce, expected=before, until_ns=str(deadline),
                              func_id=7, next_panel=ctl.offer[:32])
                reply, = decode(client.writer.frames, False)
                assert reply == dict(path=path, parameters=params, data=target)
                assert type(reply["data"]) is type(target)
                ctl.write.reset_mock()
                client.writer.frames.clear()

        async with session(initial=sample, engine=True) as restarted:
            client = peer(restarted)
            send(restarted, client, line)
            assert decode(client.writer.frames, False)[0]["error"] == "openapollo.panel_unknown"
            restarted.write.assert_not_called()
    asyncio.run(run())


def test_engine_only_canonical_requests_reach_reservation(session):
    async def run():
        async with session(engine=True) as ctl:
            path = ctl.observer.profile.hp + "/CRMonitorLevel/value"
            line = edit(ctl, path)
            public, client = peer(ctl, local=False), peer(ctl)
            send(ctl, public, line)
            assert "read-only" in decode(public.writer.frames, False)[0]["error"]
            for old, bad in [
                (" 0.0", " 0"), (" 0.0", " -0.0"), (" 0.0", " -0.25"), (" 0.0", " 0.00"),
                (" 0.0", " -96.5"), (" 0.0", " -1e0"), (" 0.0", ' "0.0"'), (" 0.0", " false"),
                ("-74.0", "-074.0"), ("-74.0", "-74"), ("-74.0", "-74%2E0"),
                ("&expected", "&expected=-74.0&expected"), ("&func_id", "&extra=1&func_id"),
                ("CRMonitorLevel", "CRMonitorLevelTapered"), ("/value?", "?"), ("set ", "set  "),
                ("6300000000", "6299999999"), ("func_id=7", "func_id=0"),
            ]:
                send(ctl, client, line.replace(old, bad))
                assert decode(client.writer.frames[-1:], False)[0]["error"] == "openapollo.panel_declined"
            assert ctl.offer
            for before, target in [("-73.5", "0.0"), ("-74.0", "-74.0")]:
                send(ctl, client, edit(ctl, path, before, target))
                assert not ctl.offer
                advance(ctl)
            assert not ctl.task
            ctl.write.assert_not_called()
    asyncio.run(run())


@pytest.mark.parametrize("case", ["changed", "draining", "disconnect", "ambiguous", "declined"])
def test_engine_competing_requests_and_interrupted_continuation(session, case):
    async def run():
        async with session(engine=True) as ctl:
            path = ctl.observer.profile.hp + "/CRMonitorLevel/value"
            nonce, line = ctl.offer[:32], edit(ctl, path)
            client, other = peer(ctl), peer(ctl)
            if case == "ambiguous":
                ctl.write.side_effect = OSError("no receipt")
            elif case == "declined":
                ctl.write.return_value = False

            def drain():
                assert not ctl.offer
                if case == "draining":
                    advance(ctl, BASE, since=46, manual=46)
                if case == "disconnect":
                    raise ConnectionError("lost client")

            client.writer.drain.side_effect = drain
            send(ctl, client, line)
            send(ctl, other, line.replace("func_id=7", "func_id=8"))
            assert decode(other.writer.frames, False)[0]["error"] == "openapollo.panel_unknown"
            if case not in ("ambiguous", "declined"):
                await wait_pending(ctl, ctl.task)
                advance(ctl, HP, since=44)
                advance(ctl, HP, since=45, manual=45 if case == "changed" else 41)
            await ctl.task
            ctl.write.assert_called_once()
            assert ctl.idle.is_set() and not ctl.offer
            reply, = decode(client.writer.frames, False)
            params = dict(if_panel=nonce, expected="-74.0",
                          until_ns="6300000000", func_id=7)
            if case in ("draining", "disconnect"):
                assert reply["data"] == 0.0
                assert "next_panel" in reply["parameters"]
            else:
                outcome = "unknown" if case == "ambiguous" else case
                assert reply == dict(path=path, parameters=params, error="openapollo.panel_" + outcome)
            generation = ctl.observer.source.generation + 1
            advance(ctl, BASE, since=generation, manual=generation)
            assert ctl.invalid == (case in ("ambiguous", "disconnect"))
            assert bool(ctl.offer) != ctl.invalid
            assert ctl.offer[:32] != reply["parameters"].get("next_panel")
            send(ctl, other, "get " + path)
            assert decode(other.writer.frames, False)[-1] == dict(path=path, data=-74.0)
    asyncio.run(run())


def test_engine_without_output_opt_in_stays_mute_only(session):
    async def run():
        async with session(PanelMute, engine=True) as ctl:
            client = peer(ctl)
            state = ctl.observer.state
            assert state.get_prop_dict(ctl.property_path)["panel_mute_only"]
            assert state.get_prop_dict(ctl.property)["panel_action"] == "mute-on"
            send(ctl, client, edit(ctl, ctl.observer.profile.hp + "/CRMonitorLevel/value"))
            assert decode(client.writer.frames, False)[0]["error"] == "openapollo.panel_declined"
            assert ctl.offer
            path = ctl.property + "/value"
            nonce = ctl.offer[:32]
            send(ctl, client, edit(ctl, path, "false", "true"))
            await wait_pending(ctl, ctl.task)
            advance(ctl, BASE.replace("mute 0", "mute 1"), since=0)
            await ctl.task
            ctl.write.assert_called_once_with(43, 6_300_000_000)
            params = dict(if_panel=nonce, expected="false", until_ns="6300000000", func_id=7)
            assert decode(client.writer.frames, False)[-1] == dict(path=path, parameters=params, data=True)
    asyncio.run(run())
