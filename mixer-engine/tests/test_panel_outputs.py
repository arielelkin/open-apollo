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
from hardware import preamp_db_to_tapered
from test_console_gain import MemoryWriter, decode
from ua_mixer_daemon import MixerClient
from test_panel_observer import observer  # noqa: F401
from test_panel_readback import LINKED, LINK_ROW, MATCHED, PARKED, RELAY_ROW, TEXT, source  # noqa: F401


BASE = TEXT.replace("phantom 1", "phantom 0").replace("link 1", "link 0")
HP = BASE.replace("raw 44", "raw 192")
MIXER = BASE + "gains mask 3 raw 29 30\n"
GAIN1 = "/devices/0/inputs/0/preamps/0/Gain/value"
GAIN2 = "/devices/0/inputs/1/preamps/0/Gain/value"
LANE1 = " gain1 lowcut1 phase1"
LANE2 = " gain2 lowcut2 phase2"
GAIN65 = MIXER.replace("gain 38", "gain 65").replace("raw 29", "raw 56")
SOURCE1 = "/devices/0/inputs/0/IOType/value"
LINK1 = SOURCE1.replace("IOType", "Stereo")
LINK2 = LINK1.replace("inputs/0", "inputs/1")
PAD1 = GAIN1.replace("Gain", "Pad")
RELAYS = PARKED + RELAY_ROW
LINES = RELAYS.replace("line 0", "line 1").replace("mask 7", "mask 3")


def advance(ctl, text=BASE, since=41, manual=41, *, steps=1):
    observer = ctl.observer
    n = observer.source.generation + steps
    panel_readback.time.now = n * 100_000_000
    row = f"outputs since {since} manual {manual}\n"
    if isinstance(ctl, PanelMute):
        row = f"mute since {since}\n"
    sample = text.replace("generation 41", f"generation {n}").replace("4100000000", str(n * 100_000_000))
    observer.source.path.write_text(sample + row)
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
    async def open_session(controller=PanelOutputs, initial=BASE, **options):
        path.unlink.reset_mock()
        async with controller(observer, path, Mock(return_value=True), **options) as ctl:
            observer.server = Mock(is_serving=lambda: True)
            advance(ctl, initial)
            yield ctl
        assert not ctl.offer and observer.monitor is None
        observer.server = None
        path.unlink.assert_called_once()

    return open_session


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


def reply(client):
    return decode(client.writer.frames[-1:], False)[0]


def edit(ctl, path=None, before="-74.0", target="0.0", *, age=0):
    if path is None:
        path = ctl.observer.profile.hp + "/CRMonitorLevel/value"
    nonce = ctl.offer[:32]
    deadline = panel_readback.time.now + 2_000_000_000 - age
    return (f"set {path}?if_panel={nonce}&expected={before}&until_ns={deadline}"
            f"&func_id=7 {target}")


async def wait_pending(ctl):
    async def wait():
        while ctl.pending is None:
            assert not ctl.task.done()
            await asyncio.sleep(.001)
    await asyncio.wait_for(wait(), 2)


@pytest.mark.parametrize("action,operation,field,before,target", [
    ("level", 1, "monitor raw", 0, 192), ("level", 1, "monitor raw", 192, 0),
    ("hp", 5, "headphone raw", 44, 192), ("hp", 5, "headphone raw", 192, 0),
    ("mute", 2, "mute", 0, 1), ("mute", 2, "mute", 1, 0),
    ("dim", 6, "dim", 0, 1), ("dim", 6, "dim", 1, 0),
    ("mono", 7, "mono", 0, 1), ("mono", 7, "mono", 1, 0),
])
def test_two_fresh_observations_and_bound_successor(session, action, operation, field, before, target):
    initial = re.sub(rf"{field} [0-9]+", f"{field} {before}", BASE)
    final = initial.replace(f"{field} {before}", f"{field} {target}")

    def value(raw):
        return json.dumps((raw - 192) / 2 if action in ("level", "hp") else bool(raw))

    async def run():
        async with session(initial=initial) as ctl:
            client, other = peer(ctl), peer(ctl)
            original = ctl.offer
            advance(ctl, initial)
            assert original == ctl.offer
            path, = [path for path, key in ctl.actions.items() if key == action]
            line = edit(ctl, path, value(before), value(target), age=10)
            send(ctl, client, line)
            await wait_pending(ctl)
            ctl.write.assert_called_once_with(operation, target, 43, 6_399_999_990)
            send(ctl, other, line)
            assert not ctl.offer and reply(other)["error"] == "openapollo.panel_unknown"
            advance(ctl, final, since=45)
            assert not ctl.pending.done() and not ctl.offer
            advance(ctl, final, since=45)
            await ctl.task
            assert ctl.offer and ctl.offer != original
            assert reply(client)["parameters"]["next_panel"] == ctl.offer[:32]
            send(ctl, client, line)
            assert reply(client)["error"] == "openapollo.panel_unknown"
            ctl.write.assert_called_once()
    asyncio.run(run())


def test_output_peer_and_deadline_guards(session):
    async def run():
        async with session() as ctl:
            writer = Mock(uid=102)
            await ctl._accept(asyncio.StreamReader(), writer)
            writer.close.assert_called_once()
            assert not ctl.peers
            client = peer(ctl)
            for age in (-1, 500_000_000):
                advance(ctl, steps=5)
                send(ctl, client, edit(ctl, age=age))
                assert reply(client)["error"] == "openapollo.panel_declined"
                assert not ctl.offer
            ctl.write.assert_not_called()
    asyncio.run(run())


def test_expired_gesture_does_not_strand_clients_on_a_consumed_offer(session):
    async def run():
        async with session() as ctl:
            token = ctl.offer
            client = peer(ctl)
            line = edit(ctl)
            for _ in range(5):
                advance(ctl)
            assert ctl.offer == token
            send(ctl, client, line)
            assert reply(client)["error"] == "openapollo.panel_declined"
            assert not ctl.offer and not ctl.invalid
            advance(ctl)
            assert ctl.offer and ctl.offer != token
            ctl.write.assert_not_called()
    asyncio.run(run())


def test_lost_client_after_definitive_refusal_does_not_disable_controls(session):
    async def run():
        async with session() as ctl:
            ctl.write.return_value = False
            client = peer(ctl)
            client.writer.drain.side_effect = OSError("client gone")
            send(ctl, client, edit(ctl))
            await ctl.task
            client.writer.drain.assert_awaited_once()
            assert reply(client)["error"] == "openapollo.panel_declined"
            assert not ctl.invalid
            advance(ctl)
            assert ctl.offer
    asyncio.run(run())


def test_gap_hidden_motion_focus_and_same_generation_stop(session):
    async def run():
        async with session() as ctl:
            client, stale, token = peer(ctl), edit(ctl), ctl.offer
            advance(ctl, steps=5)
            assert ctl.offer and ctl.offer != token
            send(ctl, client, stale)
            assert reply(client)["error"] == "openapollo.panel_declined"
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
            client = peer(ctl)
            original = ctl.offer
            send(ctl, client, edit(ctl))
            await wait_pending(ctl)
            advance(ctl, latest, since=44, manual=44)
            advance(ctl, latest, since=44, manual=44)
            await ctl.task
            assert reply(client)["error"] == "openapollo.panel_changed"
            assert not ctl.invalid and not ctl.offer
            advance(ctl, latest, since=44, manual=44)
            assert ctl.offer and ctl.offer != original
            assert ctl.write.call_count == 1
    asyncio.run(run())


@pytest.mark.parametrize("problem", ["hidden", "reversal", "focus", "independent"])
def test_verified_result_superseded_before_reply(session, problem):
    async def run():
        async with session() as ctl:
            client = peer(ctl)
            line = edit(ctl)
            send(ctl, client, line)
            await wait_pending(ctl)
            advance(ctl, HP, since=44)
            latest = {"hidden": HP, "reversal": BASE, "focus": HP.replace("unset", "monitor"),
                      "independent": HP.replace("dim 0", "dim 1")}[problem]
            advance(ctl, latest, since=45, manual=45)
            await ctl.task
            assert reply(client)["error"] == "openapollo.panel_changed"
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
            client = peer(ctl)
            client.writer.drain.side_effect = failure
            send(ctl, client, edit(ctl))
            if problem not in ("io", "timeout"):
                await wait_pending(ctl)
                advance(ctl, BASE if problem == "no-target" else HP,
                        since=44, steps=5 if problem == "gap" else 1)
                advance(ctl, HP, since=0 if problem == "stop" else 44)
            await ctl.task
            assert len(client.writer.frames) == 1
            if problem == "lost-reply":
                assert "next_panel" in reply(client)["parameters"]
            else:
                assert reply(client)["error"] == "openapollo.panel_unknown"
            advance(ctl, HP, since=44)
            assert ctl.invalid and not ctl.offer
            assert ctl.observer.state.get_value("/devices/0/DeviceOnline")
    asyncio.run(run())


@pytest.mark.parametrize("reason", ["close", "delay", "competing"])
def test_queued_worker_rechecks_before_driver(session, monkeypatch, reason):
    async def run():
        async with session() as ctl:
            client = peer(ctl)
            line = edit(ctl)

            async def delay(fn, *args):
                assert not ctl.offer and not ctl.idle.is_set()
                other = peer(ctl)
                send(ctl, other, line)
                assert reply(other)["error"] == "openapollo.panel_unknown"
                if reason == "close":
                    ctl.close()
                elif reason == "delay":
                    panel_readback.time.now += 500_000_000
                else:
                    advance(ctl, since=44, manual=44)
                return fn(*args)

            monkeypatch.setattr(asyncio, "to_thread", delay)
            send(ctl, client, line)
            await ctl.task
            assert reply(client)["error"] == "openapollo.panel_declined"
            assert ctl.idle.is_set()
            ctl.write.assert_not_called()
    asyncio.run(run())


def test_same_peer_must_use_fresh_grant_after_rotation(session):
    async def run():
        async with session() as ctl:
            client, stale = peer(ctl), edit(ctl)
            advance(ctl, since=44, manual=44)
            fresh = edit(ctl)
            send(ctl, client, stale)
            assert reply(client)["error"] == "openapollo.panel_declined"
            ctl.write.assert_not_called()
            send(ctl, client, fresh)
            await wait_pending(ctl)
            advance(ctl, HP, since=45, manual=44)
            advance(ctl, HP, since=45, manual=44)
            await ctl.task
            assert reply(client)["parameters"]["next_panel"] == ctl.offer[:32]
            ctl.write.assert_called_once_with(5, 192, 44, 6_400_000_000)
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
            client = peer(ctl)
            line = edit(ctl)
            send(ctl, client, line)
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
                await ctl.task
                assert ctl.invalid and reply(client)["error"] == "openapollo.panel_unknown"
            else:
                await wait_pending(ctl)
                advance(ctl, HP, since=46, manual=46)
                advance(ctl, HP, since=46, manual=46)
                await ctl.task
                assert reply(client)["error"] == "openapollo.panel_changed"
            assert ctl.idle.is_set() and not ctl.offer
    asyncio.run(run())


def test_engine_output_actions_and_confirmed_receipts(session):
    async def run():
        async with session() as ctl:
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
                await wait_pending(ctl)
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

        async with session(initial=sample) as restarted:
            assert panel_readback.time.now < deadline
            client = peer(restarted)
            send(restarted, client, line)
            assert decode(client.writer.frames, False)[0]["error"] == "openapollo.panel_unknown"
            restarted.write.assert_not_called()
            assert restarted.offer and not restarted.invalid
    asyncio.run(run())


def test_engine_only_canonical_requests_reach_reservation(session):
    async def run():
        async with session() as ctl:
            path = ctl.observer.profile.hp + "/CRMonitorLevel/value"
            line = edit(ctl, path)
            public, client = peer(ctl, local=False), peer(ctl)
            send(ctl, public, line)
            assert "read-only" in decode(public.writer.frames, False)[0]["error"]
            for old, bad in [
                (" 0.0", " 0"), (" 0.0", " -0.0"), (" 0.0", " -0.25"), (" 0.0", " 0.00"),
                (" 0.0", " -96.5"), (" 0.0", " 0.5"), (" 0.0", " -1e0"), (" 0.0", ' "0.0"'), (" 0.0", " false"),
                ("-74.0", "-074.0"), ("-74.0", "-74"), ("-74.0", "-74%2E0"),
                ("&expected", "&expected=-74.0&expected"), ("&func_id", "&extra=1&func_id"),
                ("CRMonitorLevel", "CRMonitorLevelTapered"), ("/value?", "?"), ("set ", "set  "),
                ("6300000000", "6299999999"), ("func_id=7", "func_id=0"),
            ]:
                send(ctl, client, line.replace(old, bad))
                assert decode(client.writer.frames[-1:], False)[0]["error"] == "openapollo.panel_declined"
            dim = ctl.observer.profile.mon + "/DimOn/value"
            send(ctl, client, edit(ctl, dim, "false", "2"))
            assert reply(client)["error"] == "openapollo.panel_declined"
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
        async with session() as ctl:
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
                await wait_pending(ctl)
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
        async with session(PanelMute) as ctl:
            client = peer(ctl)
            state = ctl.observer.state
            assert state.get_prop_dict(ctl.property_path)["panel_mute_only"]
            assert state.get_prop_dict(ctl.property_path)["panel_backend"] == "engine-v1"
            assert state.get_prop_dict(ctl.property)["panel_action"] == "mute-on"
            send(ctl, client, edit(ctl, ctl.observer.profile.hp + "/CRMonitorLevel/value"))
            assert decode(client.writer.frames, False)[0]["error"] == "openapollo.panel_declined"
            assert ctl.offer
            path = ctl.property + "/value"
            send(ctl, client, edit(ctl, path, "true", "false"))
            assert reply(client)["error"] == "openapollo.panel_declined"
            ctl.write.assert_not_called()
            nonce = ctl.offer[:32]
            send(ctl, client, edit(ctl, path, "false", "true"))
            await wait_pending(ctl)
            advance(ctl, BASE.replace("mute 0", "mute 1"), since=0)
            await ctl.task
            ctl.write.assert_called_once_with(43, 6_300_000_000)
            params = dict(if_panel=nonce, expected="false", until_ns="6300000000", func_id=7)
            assert decode(client.writer.frames, False)[-1] == dict(path=path, parameters=params, data=True)
    asyncio.run(run())


def test_mixer_profile_and_per_lane_eligibility(session):
    async def run():
        async with session(initial=MIXER, preamps=True) as ctl:
            state = ctl.observer.state
            prop = state.get_prop_dict(ctl.property_path)
            assert prop["panel_backend"] == "engine-v1" and "panel_mute_only" not in prop
            client = peer(ctl)
            for mask, keys in [(3, LANE1 + LANE2), (2, LANE2), (1, LANE1), (0, "")]:
                old = ctl.offer
                sample = MIXER.replace("mask 3", f"mask {mask}")
                advance(ctl, sample)
                assert (old == ctl.offer) == (mask == 3)
                assert ctl.offer[32:] == " mixer level mute hp dim mono" + keys
                for channel, path in enumerate((GAIN1, GAIN2), 1):
                    for name in ("Gain", "LowCut", "Phase"):
                        info = state.get_prop_dict(path.replace("Gain", name))
                        assert info["panel_action"] == f"{name.lower()}{channel}"
                        assert info["readonly"] and info["panel_readback"]
                        assert info["type"] == ("float" if name == "Gain" else "bool")
            send(ctl, client, edit(ctl, GAIN1, "38.0", "65.0"))
            assert reply(client)["error"] == "openapollo.panel_declined"
            advance(ctl, BASE)
            assert not ctl.offer
            advance(ctl, MIXER)
            stale = edit(ctl, GAIN1, "38.0", "65.0")
            path = ctl.observer.source.path
            path.write_text(path.read_text().replace("mask 3", "mask 2"))
            assert not ctl.observer.refresh_panel() and not ctl.offer
            advance(ctl, MIXER)
            send(ctl, client, stale)
            assert reply(client)["error"] == "openapollo.panel_declined"
            ctl.write.assert_not_called()
    asyncio.run(run())


def test_gain_and_output_use_one_grant_and_exact_receipts(session):
    async def run():
        initial = MIXER.replace("gain 39", "gain 0").replace("29 30", "29 0")
        initial = initial.replace("unset", "headphone").replace("raw 44", "raw 192")
        async with session(initial=initial, preamps=True) as ctl:
            client, other = peer(ctl), peer(ctl)
            state = ctl.observer.state
            mute = ctl.observer.profile.mon + "/Mute/value"
            sample = initial
            for path, before, target, op, raw, changes in [
                (GAIN2, 0.0, 10.0, 9, 10, [("gain 0", "gain 10"), ("29 0", "29 1")]),
                (GAIN1, 38.0, 65.0, 8, 65, [("gain 38", "gain 65"), ("raw 29", "raw 56")]),
                (mute, False, True, 2, 1, [("mute 0", "mute 1")]),
            ]:
                generation = ctl.generation
                nonce = ctl.offer[:32]
                deadline = panel_readback.time.now + 2_000_000_000
                line = edit(ctl, path, json.dumps(before), json.dumps(target))
                competing = (edit(ctl, mute, "false", "true") if path != mute else
                             edit(ctl, GAIN1, "65.0", "10.0"))
                send(ctl, client, line)
                send(ctl, other, competing)
                assert reply(other)["error"] == "openapollo.panel_declined"
                assert not ctl.offer and state.get_value(path) == before
                await wait_pending(ctl)
                ctl.write.assert_called_once_with(op, raw, generation, deadline)
                for old, new in changes:
                    sample = sample.replace(old, new)
                advance(ctl, sample, since=generation + 1)
                assert not ctl.offer and not ctl.pending.done()
                advance(ctl, sample, since=generation + 1)
                await ctl.task
                assert ctl.offer[32:] == " mixer level mute hp dim mono" + LANE1 + LANE2
                assert ctl.offer[:32] != nonce
                params = dict(if_panel=nonce, expected=json.dumps(before), until_ns=str(deadline),
                              func_id=7, next_panel=ctl.offer[:32])
                assert reply(client) == dict(path=path, parameters=params, data=target)
                assert type(reply(client)["data"]) is type(target)
                if path != mute:
                    tapered = path.replace("Gain/", "GainTapered/")
                    assert state.get_value(tapered) == preamp_db_to_tapered(raw)
                    base = path.partition("/preamps")[0]
                    assert state.get_value(base + "/IOType") == ("Mic" if path == GAIN1 else "Line")
                send(ctl, other, line)
                assert reply(other)["error"] == "openapollo.panel_unknown"
                ctl.write.assert_called_once()
                ctl.write.reset_mock()
    asyncio.run(run())


def test_gain_refuses_bad_types_ranges_paths_and_unsafe_samples(session):
    async def run():
        async with session(initial=MIXER, preamps=True) as ctl:
            client = peer(ctl)
            line = edit(ctl, GAIN1, "38.0", "65.0")
            for bad in ["0.0", "-0.0", "9.0", "66.0", "10.5", "true", "65", "65.00", "6.5e1", '"65.0"']:
                send(ctl, client, line.replace("65.0", bad))
                assert reply(client)["error"] == "openapollo.panel_declined" and ctl.offer
            for bad in ["-0.0", "38", "038.0", "38.00", "38.5", "true"]:
                send(ctl, client, line.replace("38.0", bad))
                assert reply(client)["error"] == "openapollo.panel_declined" and ctl.offer
            for bad in ["GainTapered", "48V", "HiZ", "IOType", "Gain/value"]:
                send(ctl, client, line.replace("Gain", bad))
                assert reply(client)["error"] == "openapollo.panel_declined"
            for old, new in [("38.0", "37.0"), ("65.0", "38.0")]:
                send(ctl, client, edit(ctl, GAIN1, "38.0", "65.0").replace(old, new))
                assert reply(client)["error"] == "openapollo.panel_declined" and not ctl.offer
                advance(ctl, MIXER)
            for old, new in [("phantom 0", "phantom 1"), ("link 0", "link 1"), ("hiz1 0", "hiz1 1")]:
                advance(ctl, MIXER.replace(old, new))
                assert not ctl.offer
            ctl.write.assert_not_called()
    asyncio.run(run())


@pytest.mark.parametrize("reason", ["source", "mask", "hidden", "stalled"])
def test_gain_dispatch_rechecks_queued_gesture(session, monkeypatch, reason):
    async def run():
        async with session(initial=MIXER, preamps=True) as ctl:
            client = peer(ctl)

            async def delay(fn, *args):
                if reason == "source":
                    advance(ctl, MIXER.replace("input 1 line 0", "input 1 line 1"))
                elif reason == "mask":
                    advance(ctl, MIXER.replace("mask 3", "mask 2"))
                elif reason == "hidden":
                    advance(ctl, MIXER, since=44, manual=44)
                else:
                    # Fresh observations cannot extend a stalled client's deadline.
                    for _ in range(5):
                        advance(ctl, MIXER)
                return fn(*args)

            monkeypatch.setattr(asyncio, "to_thread", delay)
            send(ctl, client, edit(ctl, GAIN1, "38.0", "65.0"))
            await ctl.task
            assert reply(client)["error"] == "openapollo.panel_declined"
            assert not ctl.invalid and not ctl.offer
            ctl.write.assert_not_called()
    asyncio.run(run())


@pytest.mark.parametrize("motion", ["none", "peer", "focus", "capability", "alias", "stalled"])
def test_gain_during_ioctl_and_receipt(session, monkeypatch, motion):
    async def run():
        async with session(initial=MIXER, preamps=True) as ctl:
            client = peer(ctl)
            if motion == "stalled":
                # Hold the reply while the panel keeps advancing.
                async def drain():
                    for _ in range(9):
                        advance(ctl, GAIN65, since=44)
                client.writer.drain.side_effect = drain

            async def worker(fn, *args):
                result = fn(*args)
                # A driver publication temporarily withdraws all capabilities.
                observed = GAIN65 if motion != "alias" else MIXER
                advance(ctl, observed.replace("mask 3", "mask 0"), since=0)
                if motion in ("peer", "focus"):
                    moved = observed.replace("raw 44", "raw 45") if motion == "peer" else (
                        observed.replace("unset", "monitor"))
                    advance(ctl, moved.replace("mask 3", "mask 0"), since=0, manual=45)
                return result

            monkeypatch.setattr(asyncio, "to_thread", worker)
            send(ctl, client, edit(ctl, GAIN1, "38.0", "65.0"))
            await wait_pending(ctl)
            latest = GAIN65
            if motion == "alias":
                latest = latest.replace("mask 3 raw 56", "mask 2 raw 57")
            if motion == "capability":
                latest = latest.replace("mask 3", "mask 1")
            manual = 46 if motion in ("peer", "focus") else 41
            for _ in range(2):
                advance(ctl, latest, since=max(44, manual), manual=manual)
            await ctl.task
            ctl.write.assert_called_once_with(8, 65, 43, 6_300_000_000)
            assert len(client.writer.frames) == 1
            if motion == "none":
                assert ctl.offer and reply(client)["parameters"]["next_panel"] == ctl.offer[:32]
            elif motion == "stalled":
                assert "next_panel" in reply(client)["parameters"] and ctl.invalid and not ctl.offer
            elif motion == "alias":
                assert reply(client)["error"] == "openapollo.panel_unknown" and ctl.invalid
            else:
                assert reply(client)["error"] == "openapollo.panel_changed"
                assert not ctl.invalid and not ctl.offer
    asyncio.run(run())


@pytest.mark.parametrize("channel,gain", [(1, GAIN1), (2, GAIN2)])
@pytest.mark.parametrize("name,first_op", [("LowCut", 12), ("Phase", 14)])
def test_switches_require_eligible_lane_and_two_observations(session, channel, gain, name, first_op):
    path = gain.replace("Gain", name)
    initial = MIXER.replace("gain 39", "gain 0").replace("29 30", "29 0")
    before = channel == 2
    flipped = initial.replace(f"{name.lower()} {int(before)}", f"{name.lower()} {int(not before)}")

    async def run():
        async with session(initial=initial, preamps=True) as ctl:
            client = peer(ctl)
            for value, sample in [(before, flipped), (not before, initial)]:
                nonce, gen = ctl.offer[:32], ctl.generation
                line = edit(ctl, path, json.dumps(value), json.dumps(not value))
                send(ctl, client, line)
                await wait_pending(ctl)
                ctl.write.assert_called_once_with(first_op + channel - 1, int(not value), gen,
                                                  panel_readback.time.now + 2_000_000_000)
                advance(ctl, sample, since=gen + 1)
                assert not ctl.offer and not ctl.pending.done()
                advance(ctl, sample, since=gen + 1)
                await ctl.task
                assert ctl.offer and ctl.offer[:32] != nonce
                assert reply(client)["parameters"]["next_panel"] == ctl.offer[:32]
                assert reply(client)["data"] is (not value)
                assert ctl.observer.state.get_value(path) is (not value)
                ctl.write.reset_mock()
            advance(ctl, initial.replace("mask 3", f"mask {3 - channel}"), since=ctl.generation)
            send(ctl, client, edit(ctl, path, json.dumps(before), json.dumps(not before)))
            assert reply(client)["error"] == "openapollo.panel_declined"
            ctl.write.assert_not_called()
    asyncio.run(run())


@pytest.mark.parametrize("preamps", [False, True])
def test_switches_require_explicit_permission_and_literal_booleans(session, preamps):
    async def run():
        async with session(initial=MIXER, preamps=preamps) as ctl:
            client = peer(ctl)
            path = GAIN1.replace("Gain", "Phase")
            assert ("panel_action" in ctl.observer.state.get_prop_dict(path)) is preamps
            for before, target in [("0", "true"), ("false", "1.0"), ("false", '"true"'),
                                   ("false", "false"), ("true", "false")]:
                send(ctl, client, edit(ctl, path, before, target))
                assert reply(client)["error"] == "openapollo.panel_declined"
                advance(ctl, MIXER)
            for name in ("Pad", "48V", "HiZ", "phase", "Phase/value", "GainTapered"):
                send(ctl, client, edit(ctl, path.replace("Phase", name), "false", "true"))
                assert reply(client)["error"] == "openapollo.panel_declined"
            if not preamps:
                send(ctl, client, edit(ctl, path, "false", "true"))
                assert reply(client)["error"] == "openapollo.panel_declined"
            ctl.write.assert_not_called()
    asyncio.run(run())


@pytest.mark.parametrize("old,new", [("line 0", "line 1"), ("mask 3", "mask 2"), ("phase 0", "phase 1")])
def test_switch_interruption_prevents_continuation(session, old, new):
    async def run():
        async with session(initial=MIXER, preamps=True) as ctl:
            client = peer(ctl)
            send(ctl, client, edit(ctl, GAIN1.replace("Gain", "LowCut"), "false", "true"))
            await wait_pending(ctl)
            target = MIXER.replace("lowcut 0", "lowcut 1")
            advance(ctl, target.replace(old, new), since=44)
            advance(ctl, target, since=44)
            await ctl.task
            assert reply(client)["error"] == "openapollo.panel_changed"
            assert not ctl.invalid and not ctl.offer
            ctl.write.assert_called_once()
    asyncio.run(run())


@pytest.mark.parametrize("lane", [1, 2])
def test_relays_both_directions_with_opposite_input_selected(session, monkeypatch, lane):
    source = f"/devices/0/inputs/{lane - 1}/IOType/value"
    pad = f"/devices/0/inputs/{lane - 1}/preamps/0/Pad/value"
    mic = PARKED.replace("line 1", "line 0").replace("pad 1", "pad 0")
    mic = mic.replace("selected_input\t1", f"selected_input\t{2 - lane}") + "relays mask 15\n"
    padded = mic.replace(f"switches {lane} pad 0", f"switches {lane} pad 1")
    line = padded.replace(f"input {lane} line 0", f"input {lane} line 1")
    line = line.replace("mask 15", f"mask {11 if lane == 1 else 7}")
    full = " mixer level mute hp dim mono" + LANE1 + " source1 pad1" + LANE2 + " source2 pad2"

    async def run():
        async with session(initial=mic, preamps=True) as ctl:
            state = ctl.observer.state
            assert state.get_prop_dict(source)["values"] == ["Line", "Mic"]
            client, other = peer(ctl), peer(ctl)
            for path, key in [(source, "source"), (pad, "pad")]:
                prop = state.get_prop_dict(path)
                assert prop["panel_action"] == f"{key}{lane}"
                assert prop["panel_readback"] and prop["readonly"]
            previous = mic
            for path, before, target, operation, raw, sample in [
                (pad, "false", True, 17 + lane, 1, padded),
                (source, "Mic", "Line", 15 + lane, 1, line),
                (source, "Line", "Mic", 15 + lane, 0, padded),
                (pad, "true", False, 17 + lane, 0, mic),
            ]:
                async def worker(fn, *args):
                    result = fn(*args)
                    for page in (previous, sample):
                        # The driver hides eligibility throughout the relay pulse.
                        advance(ctl, re.sub(r"mask \d+", "mask 0", page), since=0)
                        assert not ctl.offer and not ctl.confirmations
                    return result

                monkeypatch.setattr(asyncio, "to_thread", worker)
                nonce, gen = ctl.offer[:32], ctl.generation
                deadline = panel_readback.time.now + 2_000_000_000
                request = edit(ctl, path, before, json.dumps(target))
                competing = edit(ctl, GAIN1, "38.0", "37.0")
                send(ctl, client, request)
                send(ctl, other, competing)
                assert reply(other)["error"] == "openapollo.panel_declined"
                assert not ctl.offer and state.get_value(path) != target
                await wait_pending(ctl)
                ctl.write.assert_called_once_with(operation, raw, gen, deadline)
                advance(ctl, sample, since=gen + 3)
                assert not ctl.offer and not ctl.pending.done()
                advance(ctl, sample, since=gen + 3)
                await ctl.task
                assert ctl.offer[32:] == (full.replace(f" pad{lane}", "") if sample == line else full)
                assert ctl.offer[:32] != nonce
                params = dict(if_panel=nonce, expected=before, until_ns=str(deadline),
                              func_id=7, next_panel=ctl.offer[:32])
                assert reply(client) == dict(path=path, parameters=params, data=target)
                assert type(reply(client)["data"]) is type(target)
                assert state.get_value(path) == target
                assert state.get_value(pad) is (sample != mic)
                send(ctl, other, request)
                assert reply(other)["error"] == "openapollo.panel_unknown"
                ctl.write.assert_called_once()
                ctl.write.reset_mock()
                previous = sample
    asyncio.run(run())


@pytest.mark.parametrize("preamps", [False, True])
def test_relays_require_driver_evidence_exact_paths_and_canonical_literals(session, preamps):
    async def run():
        async with session(initial=RELAYS, preamps=preamps) as ctl:
            client = peer(ctl)
            for path in (SOURCE1, PAD1):
                assert ("panel_action" in ctl.observer.state.get_prop_dict(path)) is preamps
            valid = edit(ctl, SOURCE1, "Mic", '"Line"')
            public = peer(ctl, local=False)
            send(ctl, public, valid)
            assert "read-only" in reply(public)["error"]
            for old, bad in [
                ('"Line"', "Line"), ('"Line"', '"line"'), ('"Line"', '"Hi-Z"'),
                ('"Line"', '"L\\u0069ne"'), ('"Line"', "true"), ('"Line"', "1.0"),
                ("Mic", '"Mic"'), ("Mic", "%4Dic"), ("Mic", "mic"), ("Mic", "false"),
                ("inputs/0", "inputs/2"), ("IOType", "preamps/0/IOType"),
                ("IOType", "Stereo"), ("IOType", "preamps/0/48V"),
            ]:
                send(ctl, client, valid.replace(old, bad))
                assert reply(client)["error"] == "openapollo.panel_declined"
                assert ctl.offer
            for path, before, target in [
                (PAD1, "true", '"false"'), (PAD1, "true", "0.0"), (PAD1, "1", "false"),
                (PAD1, "false", "true"), (PAD1, "true", "true"),
                (SOURCE1, "Line", '"Mic"'), (SOURCE1, "Mic", '"Mic"'),
                (GAIN2.replace("Gain", "Pad"), "false", "true"),
            ]:
                send(ctl, client, edit(ctl, path, before, target))
                assert reply(client)["error"] == "openapollo.panel_declined"
                advance(ctl, RELAYS)
            if not preamps:
                send(ctl, client, edit(ctl, SOURCE1, "Mic", '"Line"'))
                assert reply(client)["error"] == "openapollo.panel_declined"
            for page in (PARKED, PARKED + "relays mask 0\n"):
                advance(ctl, page)
                assert "source" not in ctl.offer and "pad" not in ctl.offer
                send(ctl, client, edit(ctl, SOURCE1, "Mic", '"Line"'))
                assert reply(client)["error"] == "openapollo.panel_declined"
            ctl.write.assert_not_called()
    asyncio.run(run())


def test_stale_relay_mask_withdraws_even_a_queued_edit(session, monkeypatch):
    async def run():
        async with session(initial=RELAYS, preamps=True) as ctl:
            client = peer(ctl)
            stale = edit(ctl, PAD1, "true", "false")
            advance(ctl, RELAYS.replace("mask 7", "mask 3"))
            send(ctl, client, stale)
            assert reply(client)["error"] == "openapollo.panel_declined"
            advance(ctl, RELAYS)

            async def delay(fn, *args):
                path = ctl.observer.source.path
                page = path.read_text()
                for sample in (page.replace(RELAY_ROW, ""), page):
                    path.write_text(sample)
                    assert not ctl.observer.refresh_panel() and not ctl.offer
                return fn(*args)

            monkeypatch.setattr(asyncio, "to_thread", delay)
            send(ctl, client, edit(ctl, SOURCE1, "Mic", '"Line"'))
            await ctl.task
            assert reply(client)["error"] == "openapollo.panel_declined"
            assert not ctl.invalid and not ctl.offer
            ctl.write.assert_not_called()
    asyncio.run(run())


@pytest.mark.parametrize("same_page", [True, False])
def test_relay_withdrawn_while_binding_card_is_not_written(session, monkeypatch, same_page):
    async def run():
        async with session(initial=RELAYS, preamps=True) as ctl:
            client = peer(ctl)
            would_write = []

            def bind(*args):
                # The worker is running, but libasound has not passed the
                # second card check. Withhold then restore the same mask.
                if same_page:
                    path = ctl.observer.source.path
                    path.write_text(path.read_text().replace(RELAY_ROW, ""))
                    assert not ctl.observer.refresh_panel()
                else:
                    advance(ctl, RELAYS.replace("mask 7", "mask 0"))
                advance(ctl, RELAYS)
                would_write.append(ctl.output_ready())
                return False

            async def worker(fn, *args):
                return fn(*args)

            monkeypatch.setattr(asyncio, "to_thread", worker)
            ctl.write.side_effect = bind
            send(ctl, client, edit(ctl, SOURCE1, "Mic", '"Line"'))
            await ctl.task
            assert would_write == [False]
            assert reply(client)["error"] == "openapollo.panel_declined"
            assert not ctl.invalid
    asyncio.run(run())


@pytest.mark.parametrize("gain", [True, False])
def test_missing_preamp_evidence_leaves_passive_observation_live(session, gain):
    async def run():
        async with session(initial=RELAYS, preamps=True) as ctl:
            client = peer(ctl)
            command = (edit(ctl, GAIN1, "38.0", "37.0") if gain
                       else edit(ctl, SOURCE1, "Mic", '"Line"'))
            send(ctl, client, command)
            await wait_pending(ctl)
            advance(ctl, re.sub(r"(?m)^(?:gains|relays) mask .*\n", "", RELAYS))
            await ctl.task
            assert reply(client)["error"] == "openapollo.panel_unknown"
            advance(ctl, LINES, since=44)
            assert ctl.invalid and not ctl.offer
            assert ctl.observer.state.get_value(SOURCE1) == "Line"
    asyncio.run(run())


@pytest.mark.parametrize("motion", ["busy", "late-mask", "withdrawn", "withdrawn-page", "none"])
def test_source_pins_measured_pad_eligibility_and_remembers_busy_motion(session, monkeypatch, motion):
    async def run():
        async with session(initial=LINES, preamps=True) as ctl:
            client = peer(ctl)

            async def worker(fn, *args):
                result = fn(*args)
                if motion == "busy":
                    moved = RELAYS.replace("raw 44", "raw 45").replace("unset", "monitor")
                    advance(ctl, re.sub(r"mask \d+", "mask 0", moved), since=0)
                if motion.startswith("withdrawn"):
                    advance(ctl, limited, since=42)
                    if motion == "withdrawn":
                        advance(ctl, re.sub(r"mask \d+", "mask 0", limited), since=0)
                    else:
                        path = ctl.observer.source.path
                        path.write_text(path.read_text().replace("relays mask 3", "relays mask 0"))
                        assert not ctl.observer.refresh_panel()
                return result

            limited = RELAYS.replace("mask 7", "mask 3")
            monkeypatch.setattr(asyncio, "to_thread", worker)
            send(ctl, client, edit(ctl, SOURCE1, "Line", '"Mic"'))
            await wait_pending(ctl)
            # The driver may still withhold the PAD bit on a MIC input.
            advance(ctl, limited, since=44)
            advance(ctl, RELAYS if motion == "late-mask" else limited, since=44)
            await ctl.task
            if motion == "none":
                assert ctl.offer and reply(client)["parameters"]["next_panel"] == ctl.offer[:32]
                assert "source1" in ctl.offer and "pad1" not in ctl.offer
            else:
                assert reply(client)["error"] == "openapollo.panel_changed"
                assert not ctl.invalid and not ctl.offer
            ctl.write.assert_called_once()
    asyncio.run(run())


@pytest.mark.parametrize("old,new,manual", [
    ("raw 44", "raw 192", 44), ("unset", "headphone", 41),
    ("selected_input\t1", "selected_input\t0", 44),
    ("mask 3\n", "mask 0\n", 41), ("", "", 44),  # lost capability or hidden motion
])
def test_relay_independent_motion_or_eligibility_change_cancel_successor(session, old, new, manual):
    async def run():
        async with session(initial=RELAYS, preamps=True) as ctl:
            client = peer(ctl)
            send(ctl, client, edit(ctl, SOURCE1, "Mic", '"Line"'))
            await wait_pending(ctl)
            advance(ctl, LINES.replace(old, new), since=44, manual=manual)
            advance(ctl, LINES, since=44, manual=manual)
            await ctl.task
            assert reply(client)["error"] == "openapollo.panel_changed"
            assert not ctl.offer and not ctl.invalid
            advance(ctl, LINES, since=44, manual=manual)
            assert ctl.offer and "pad1" not in ctl.offer
            ctl.write.assert_called_once()
    asyncio.run(run())


@pytest.mark.parametrize("first,second", [
    (RELAYS, LINES), (LINES, RELAYS),
    (LINES.replace("pad 1", "pad 0"), LINES),
    (LINES.replace("phase 1", "phase 0"), LINES),
    (LINES.replace("gain 39", "gain 38").replace("29 30", "29 29"), LINES),
    (LINES.replace("mute 1", "mute 0").replace("relays mask 3", "relays mask 0"), LINES),
])
def test_manual_marker_cannot_replace_exact_relay_confirmation(session, first, second):
    async def run():
        async with session(initial=RELAYS, preamps=True) as ctl:
            client = peer(ctl)
            send(ctl, client, edit(ctl, SOURCE1, "Mic", '"Line"'))
            await wait_pending(ctl)
            for page in (first, second):
                advance(ctl, page, since=44, manual=44)
            await ctl.task
            assert reply(client)["error"] == "openapollo.panel_unknown"
            advance(ctl, LINES, since=44, manual=44)
            assert ctl.invalid and not ctl.offer
            assert ctl.observer.state.get_value(SOURCE1) == "Line"
            ctl.write.assert_called_once()
    asyncio.run(run())


@pytest.mark.parametrize("action,before,target,old,new", [
    ("gain2", "47.0", "48.0", "gain 47", "gain 48"),
    ("level", "-96.0", "-95.5", "monitor raw 0", "monitor raw 1"),
    ("mute", "true", "false", "mute 1", "mute 0"),
    ("dim", "false", "true", "dim 0", "dim 1"),
    ("mono", "false", "true", "mono 0", "mono 1"),
])
def test_expected_relay_mask_boundaries_preserve_ordinary_edits(session, action, before, target, old, new):
    parked = RELAYS.replace("gain 39", "gain 47").replace("29 30", "29 38")
    unparked = parked.replace(old, new).replace("mask 7", "mask 0")
    if action == "gain2":
        unparked = unparked.replace("29 38", "29 39")

    async def run():
        async with session(initial=parked, preamps=True) as ctl:
            client = peer(ctl)
            path, = [path for path, key in ctl.actions.items() if key == action]
            for initial, goal, page in [(before, target, unparked), (target, before, parked)]:
                gen = ctl.generation
                send(ctl, client, edit(ctl, path, initial, goal))
                await wait_pending(ctl)
                advance(ctl, page, since=gen + 1)
                advance(ctl, page, since=gen + 1)
                await ctl.task
                assert ctl.offer and reply(client)["parameters"]["next_panel"] == ctl.offer[:32]
                assert ("source1" in ctl.offer) is (page == parked)
            assert ctl.write.call_count == 2
    asyncio.run(run())


def test_link_requires_preamp_owner(session):
    async def run():
        async with session(initial=LINKED) as ctl:
            assert not ctl.offer
            assert "panel_action" not in ctl.observer.state.get_prop_dict(LINK1)
            advance(ctl, MATCHED)
            assert ctl.offer[32:] == " outputs level mute hp dim mono"
            client = peer(ctl)
            send(ctl, client, edit(ctl, LINK1, "false", "true"))
            assert reply(client)["error"] == "openapollo.panel_declined"
            ctl.write.assert_not_called()
    asyncio.run(run())


def test_link_one_write_both_physical_lanes_and_linked_output(session, monkeypatch):
    header = " mixer level mute hp dim mono"
    independent = header + LANE1 + " source1 link1" + LANE2 + " source2"
    linked = header + " link1"

    async def run():
        async with session(initial=MATCHED, preamps=True) as ctl:
            client = peer(ctl)
            state = ctl.observer.state
            for path in (LINK1, LINK2):
                prop = state.get_prop_dict(path)
                assert prop["type"] == "bool" and prop["readonly"] and prop["panel_readback"]
                assert prop.get("panel_action") == ("link1" if path == LINK1 else None)
            assert ctl.offer[32:] == independent
            for path, before, target in [(LINK2, "false", "true"), (LINK1, "false", "1"),
                                         (LINK1, "false", '"true"'), (LINK1, "0", "true")]:
                send(ctl, client, edit(ctl, path, before, target))
                assert reply(client)["error"] == "openapollo.panel_declined"
            ctl.write.assert_not_called()
            previous = MATCHED
            for path, before, target, op, raw, page, grant in [
                (LINK1, "false", "true", 20, 1, LINKED, linked),
                (None, "-74.0", "0.0", 5, 192, LINKED.replace("raw 44", "raw 192"), linked),
                (LINK1, "true", "false", 20, 0, MATCHED.replace("raw 44", "raw 192"), independent),
            ]:
                async def worker(fn, *args):
                    result = fn(*args)
                    for sample in (previous, page):
                        busy = sample.replace("mask 3", "mask 0").replace("eligible 1", "eligible 0")
                        advance(ctl, busy, since=0)
                        assert not ctl.confirmations and not ctl.offer
                    return result

                monkeypatch.setattr(asyncio, "to_thread", worker)
                gen = ctl.generation
                deadline = panel_readback.time.now + 2_000_000_000
                send(ctl, client, edit(ctl, path, before, target))
                await wait_pending(ctl)
                ctl.write.assert_called_once_with(op, raw, gen, deadline)
                advance(ctl, page, since=gen + 3)
                assert not ctl.pending.done() and not ctl.offer
                advance(ctl, page, since=gen + 3)
                await ctl.task
                assert ctl.offer[32:] == grant and reply(client)["parameters"]["next_panel"] == ctl.offer[:32]
                assert state.get_value(LINK1) is state.get_value(LINK2) is (grant == linked)
                ctl.write.reset_mock()
                previous = page
    asyncio.run(run())


@pytest.mark.parametrize("initial,other", [(LINKED, MATCHED), (MATCHED, LINKED)])
def test_physical_link_edge_during_output_retires_writes(session, initial, other):
    async def run():
        async with session(initial=initial, preamps=True) as ctl:
            client = peer(ctl)
            send(ctl, client, edit(ctl))
            await wait_pending(ctl)
            for page in (other, initial):
                advance(ctl, page.replace("raw 44", "raw 192"), since=44, manual=44)
            await ctl.task
            assert reply(client)["error"] == "openapollo.panel_unknown" and ctl.invalid
            assert not ctl.offer and ctl.observer.state.get_value(LINK2) is (initial == LINKED)
    asyncio.run(run())


@pytest.mark.parametrize("same_page", [True, False])
def test_link_permission_withdrawn_and_restored_before_write(session, monkeypatch, same_page):
    async def run():
        async with session(initial=MATCHED, preamps=True) as ctl:
            client = peer(ctl)
            path = ctl.observer.source.path

            def bind(*args):
                if same_page:
                    old = path.read_text()
                    for page in (old.replace(LINK_ROW, ""), old):
                        path.write_text(page)
                        assert not ctl.observer.refresh_panel() and not ctl.output_ready()
                else:
                    advance(ctl, MATCHED.replace("eligible 1", "eligible 0"))
                advance(ctl, MATCHED)
                assert not ctl.output_ready()
                return False

            async def worker(fn, *args):
                return fn(*args)

            monkeypatch.setattr(asyncio, "to_thread", worker)
            ctl.write.side_effect = bind
            send(ctl, client, edit(ctl, LINK1, "false", "true"))
            await ctl.task
            assert reply(client)["error"] == "openapollo.panel_declined" and not ctl.invalid
            advance(ctl, MATCHED.replace(LINK_ROW, ""))
            assert "gain1" in ctl.offer and "source2" in ctl.offer and "link1" not in ctl.offer
            advance(ctl, LINKED.replace(LINK_ROW, ""))
            assert not ctl.offer and ctl.observer.state.get_value(LINK1) is True
    asyncio.run(run())


UNMATCHED = (MATCHED.replace("gain 38", "gain 37", 1).replace("29 29", "28 29")
             .replace("eligible 1", "eligible 0"))


@pytest.mark.parametrize("old,new", [
    ("monitor raw 0", "monitor raw 1"), ("mute 1", "mute 0"),
    ("dim 0", "dim 1"), ("mono 0", "mono 1"),
])
def test_link_preserves_independent_monitor_motion(session, old, new):
    async def run():
        async with session(initial=MATCHED, preamps=True) as ctl:
            client = peer(ctl)
            send(ctl, client, edit(ctl, LINK1, "false", "true"))
            await wait_pending(ctl)
            moved = LINKED.replace(old, new)
            assert moved != LINKED
            for _ in range(2):
                advance(ctl, moved, since=44, manual=44)
            await ctl.task
            assert reply(client)["error"] == "openapollo.panel_changed"
            assert not ctl.invalid and not ctl.offer
            advance(ctl, moved, since=44, manual=44)
            assert "link1" in ctl.offer
            ctl.write.assert_called_once()
    asyncio.run(run())


@pytest.mark.parametrize("first,second,changed", [
    (UNMATCHED, UNMATCHED, True),
    (MATCHED.replace("selected_input\t1", "selected_input\t0"), MATCHED, True),
    (MATCHED, MATCHED, True),  # manual change and return
    (MATCHED, LINKED, False), (LINKED, MATCHED, False),
    (MATCHED.replace(LINK_ROW, ""), MATCHED, False),
    (LINKED.replace("link 1", "link 0", 1).replace("eligible 1", "eligible 0"), MATCHED, False),
])
def test_unlink_requires_two_physical_samples_and_remembers_motion(session, first, second, changed):
    async def run():
        async with session(initial=LINKED, preamps=True) as ctl:
            client = peer(ctl)
            send(ctl, client, edit(ctl, LINK1, "true", "false"))
            await wait_pending(ctl)
            for page in (first, second):
                advance(ctl, page, since=44, manual=44)
            await ctl.task
            assert reply(client)["error"] == ("openapollo.panel_changed" if changed else "openapollo.panel_unknown")
            assert not ctl.offer and ctl.invalid is not changed
            advance(ctl, UNMATCHED, since=44, manual=44)
            assert ctl.observer.state.get_value(GAIN1) == 37.0
            assert bool(ctl.offer) is changed and "link1" not in ctl.offer
            ctl.write.assert_called_once()
    asyncio.run(run())


def test_gain_change_can_create_and_remove_link_eligibility(session):
    async def run():
        async with session(initial=UNMATCHED, preamps=True) as ctl:
            client = peer(ctl)
            for before, target, page in [("37.0", "38.0", MATCHED), ("38.0", "37.0", UNMATCHED)]:
                gen = ctl.generation
                send(ctl, client, edit(ctl, GAIN1, before, target))
                await wait_pending(ctl)
                advance(ctl, page, since=gen + 1)
                advance(ctl, page, since=gen + 1)
                await ctl.task
                assert ctl.offer and reply(client)["parameters"]["next_panel"] == ctl.offer[:32]
                assert ("link1" in ctl.offer) is (page == MATCHED)
    asyncio.run(run())
