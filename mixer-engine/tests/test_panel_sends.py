# SPDX-License-Identifier: GPL-2.0-only
"""Monitoring intent, effective routing and owner life on a replayed panel."""
import asyncio
import json
from unittest.mock import call

import pytest

import panel_readback
from test_panel_observer import observer  # noqa: F401
from test_panel_readback import LINKED, MATCHED, source  # noqa: F401
from test_panel_outputs import advance, edit, peer, reply, send, session, wait_pending  # noqa: F401


def page(route="off", rev=1, eligible=True, *, rows=MATCHED):
    body = rows.replace("direct monitor off", "direct monitor " + route)
    if route != "off":
        body = body.replace("relays mask 3", "relays mask 0").replace("link eligible 1", "link eligible 0")
    return body + f"sends revision {rev} eligible {int(eligible)}\n"


pytestmark = pytest.mark.parametrize(
    "observer", [page() + "outputs since 40 manual 40\n"], indirect=True, ids=["direct"])


async def change(ctl, key, value, text, *, physical=True):
    path, = [p for p, action in ctl.actions.items() if action == key]
    old = ctl.observer.state.get_value(path)
    client = peer(ctl)
    nonce = ctl.offer[:32]
    generation = ctl.observer.source.generation
    send(ctl, client, edit(ctl, path, json.dumps(old), json.dumps(value)))
    await wait_pending(ctl)
    since = generation + int(physical)
    advance(ctl, text, since=since)
    assert not ctl.offer
    # Physical LINK readback is published immediately. Session intent
    # appears only once both physical confirmations have arrived.
    assert ctl.observer.state.get_value(path) == (value if key == "link1" else old)
    advance(ctl, text, since=since)
    await ctl.task
    assert nonce and ctl.offer and ctl.offer[:32] != nonce
    assert reply(client)["parameters"]["next_panel"] == ctl.offer[:32]
    assert ctl.observer.state.get_value(path) is value


@pytest.mark.parametrize("lane", [1, 2])
def test_silent_switches_and_effective_monitoring_are_independent(session, lane):
    async def run():
        async with session(initial=page(), preamps=True, direct=True) as ctl:
            assert ctl.offer[33:] == ("mixer level mute hp dim mono gain1 lowcut1 phase1 source1 link1 "
                                      "monitor1 imute1 gain2 lowcut2 phase2 source2 monitor2 imute2")
            direct = f"/devices/0/inputs/{lane-1}/DirectMonitor"
            prop = ctl.observer.state.get_prop_dict(direct.replace("DirectMonitor", "InputMonitoring"))
            assert prop["panel_session"] and prop["readonly"] and not prop.get("panel_readback")
            mute, monitor = f"imute{lane}", f"monitor{lane}"
            await change(ctl, mute, True, page(), physical=False)
            await change(ctl, monitor, True, page(), physical=False)
            ctl.write.assert_not_called()
            assert ctl.observer.state.get_value(direct) == "off"
            await change(ctl, mute, False, page(f"input{lane}", 3))
            ctl.write.assert_called_once_with(2 + lane, 1, 47, 6_700_000_000)
            assert ctl.observer.state.get_value(direct) == "on"
            assert "gain2" in ctl.offer and "source1" not in ctl.offer and "link1" not in ctl.offer
            await change(ctl, monitor, False, page("off", 5))
            assert ctl.write.call_args == call(2 + lane, 0, 49, 6_900_000_000)
            assert ctl.observer.state.get_value(direct) == "off" and "link1" in ctl.offer
    asyncio.run(run())


def test_foreign_send_not_adopted_and_legacy_profile_never_borrows_rights(session):
    async def run():
        async with session(initial=page("input1", 3), preamps=True, direct=True) as ctl:
            assert not ctl.offer
            advance(ctl, page("input1", 3))
            assert not ctl.offer
            ctl.write.assert_not_called()
            advance(ctl, page("off", 5))
            assert "monitor2" in ctl.offer
            advance(ctl, MATCHED + "sends revision 5 eligible 0\n")
            assert "monitor2" not in ctl.offer
            ctl.write.assert_not_called()
    asyncio.run(run())


@pytest.mark.parametrize("route,rev", [("input2", 3), ("both", 3), ("input1", 5), ("off", 3)])
def test_wrong_send_target_and_extra_publications_do_not_confirm(session, route, rev):
    async def run():
        async with session(initial=page(), preamps=True, direct=True) as ctl:
            p = "/devices/0/inputs/0/InputMonitoring/value"
            client = peer(ctl)
            send(ctl, client, edit(ctl, p, "false", "true"))
            await wait_pending(ctl)
            advance(ctl, page(route, rev), since=43)
            advance(ctl, page(route, rev), since=43)
            await ctl.task
            assert reply(client)["error"] == "openapollo.panel_unknown"
            assert ctl.invalid and not ctl.offer and ctl.write.call_count == 1
            assert ctl.observer.state.get_value(p) is False
    asyncio.run(run())


def test_quiet_panel_renews_from_new_samples_without_rotating_the_gesture(session):
    async def run():
        async with session(initial=page(), preamps=True, direct=True) as ctl:
            live = page("input1", 3)
            await change(ctl, "monitor1", True, live)
            offer = ctl.offer
            renewals = []
            for _ in range(32):
                advance(ctl, live, since=44)
                if ctl.sends.renewal:
                    await ctl.sends.renewal
                    renewals.append(ctl.write.call_args)
                assert ctl.offer == offer
            # Every renewal is a new transaction. The kernel rejects a
            # generation which has already been consumed for renewal.
            generations = [args[0][2] for args in renewals]
            assert len(generations) >= 4
            assert generations == sorted(set(generations))
            assert all(args[0][:2] == (23, 1) for args in renewals)
            client = peer(ctl)
            send(ctl, client, edit(ctl, "/devices/0/inputs/0/MonitorMute/value", "false", "true"))
            await wait_pending(ctl)
            assert ctl.write.call_args[0][:3] == (3, 0, 45)
            advance(ctl, page("off", 5), since=78)
            advance(ctl, page("off", 5), since=78)
            await ctl.task
            assert reply(client)["parameters"]["next_panel"] == ctl.offer[:32]
    asyncio.run(run())


def test_idle_edit_does_not_consume_a_pre_completion_send_withdrawal(session):
    async def run():
        async with session(initial=page(), preamps=True, direct=True) as ctl:
            hp = MATCHED.replace("raw 44", "raw 192")
            client = peer(ctl)
            send(ctl, client, edit(ctl))
            await wait_pending(ctl)
            # Direct permission remains withdrawn on the service page
            # that just acknowledged our ordinary mailbox edit.
            ctl.completed += 150_000_000
            advance(ctl, page(rows=hp, eligible=False), since=44)
            assert not ctl.offer and not ctl.pending.done()
            advance(ctl, page(rows=hp), since=44)
            advance(ctl, page(rows=hp), since=44)
            await ctl.task
            assert "monitor2" in ctl.offer
            assert reply(client)["parameters"]["next_panel"] == ctl.offer[:32]
    asyncio.run(run())


def test_normal_exit_only_withdraws_our_confirmed_routes(session):
    async def run():
        async with session(initial=page(), preamps=True, direct=True) as ctl:
            await change(ctl, "monitor2", True, page("input2", 3))
            original = ctl.sends.expires
            await change(ctl, "monitor1", True, page("both", 5))
            assert original == ctl.sends.expires
        source = ctl.observer.source
        progress = iter([("both", 5), ("input2", 7), ("off", 9)])

        def read():
            state, source.send_revision = next(progress)
            source.generation += 1
            return {"direct_monitor": state}, (0, 0)

        source.poll = read
        ctl.write.reset_mock()
        ctl.release_sends()
        assert [x[0][:3] for x in ctl.write.call_args_list] == [(3, 0, 48), (4, 0, 49)]
    asyncio.run(run())


@pytest.mark.parametrize("reason", ["wrong", "unknown", "timeout", "later", "ambiguous"])
def test_shutdown_never_reasserts_or_replays_a_send(session, reason):
    async def run():
        async with session(initial=page(), preamps=True, direct=True) as ctl:
            await change(ctl, "monitor1", True, page("input1", 3))
        source = ctl.observer.source

        def read():
            source.generation += 1
            if reason == "later":
                source.send_revision += 4
            route = {"wrong": "input2", "unknown": "unknown"}.get(reason, "input1")
            return {"direct_monitor": route}, (0, 0)

        source.poll = read
        ctl.write.reset_mock()
        ctl.write.return_value = None
        if reason == "timeout":
            panel_readback.time.now = ctl.sends.expires + 1
            ctl.release_sends()
        else:
            with pytest.raises(OSError):
                ctl.release_sends()
        assert [c[0][:2] for c in ctl.write.call_args_list] == (
            [(3, 0)] if reason == "ambiguous" else [])
    asyncio.run(run())


def test_changed_revision_on_second_target_page_never_acquires_a_lease(session):
    async def run():
        async with session(initial=page(), preamps=True, direct=True) as ctl:
            client = peer(ctl)
            path = "/devices/0/inputs/0/InputMonitoring/value"
            send(ctl, client, edit(ctl, path, "false", "true"))
            await wait_pending(ctl)
            advance(ctl, page("input1", 3), since=44)
            advance(ctl, page("input1", 5), since=44)
            await ctl.task
            assert reply(client)["error"] == "openapollo.panel_unknown"
            assert ctl.invalid and not ctl.sends.expires
            assert not ctl.observer.state.get_value(path)
    asyncio.run(run())


def test_lease_renewal_serializes_with_control_edits(session):
    import threading

    async def run():
        async with session(initial=page(), preamps=True, direct=True) as ctl:
            live = page("input1", 3)
            await change(ctl, "monitor1", True, live)
            running, allow = threading.Event(), threading.Event()

            def block(operation, *fields):
                if operation == 23:
                    running.set()
                    assert allow.wait(2)
                return True

            ctl.write.side_effect = block
            for _ in range(5):
                advance(ctl, live, since=44)
            assert await asyncio.to_thread(running.wait, 1)
            assert ctl.sends.renewal
            client = peer(ctl)
            send(ctl, client, edit(ctl))
            await asyncio.sleep(0)
            assert ctl.busy and not ctl.started and ctl.write.call_count == 2
            allow.set()
            await wait_pending(ctl)
            assert [args[0][0] for args in ctl.write.call_args_list] == [3, 23, 5]
            final = live.replace("raw 44", "raw 192")
            advance(ctl, final, since=51)
            advance(ctl, final, since=51)
            await ctl.task
            assert reply(client)["parameters"]["next_panel"] == ctl.offer[:32]
            assert ctl.sends.expires == 7_000_000_000
    asyncio.run(run())


def test_direct_profile_retains_silent_intent_across_link_unlink(session):
    async def run():
        async with session(initial=page(), preamps=True, direct=True) as ctl:
            await change(ctl, "imute1", True, page(), physical=False)
            await change(ctl, "monitor1", True, page(), physical=False)
            await change(ctl, "link1", True, page(rows=LINKED, eligible=False))
            assert "link1" in ctl.offer and "monitor1" not in ctl.offer
            await change(ctl, "link1", False, page())
            assert "monitor1" in ctl.offer
            assert ctl.observer.state.get_value("/devices/0/inputs/0/InputMonitoring") is True
            assert ctl.observer.state.get_value("/devices/0/inputs/0/MonitorMute") is True
            assert [args[0][:2] for args in ctl.write.call_args_list] == [(20, 1), (20, 0)]
    asyncio.run(run())


@pytest.mark.parametrize("phase", ["queued", "observing"])
def test_silent_gesture_cannot_survive_same_page_withdrawal(session, phase):
    async def run():
        async with session(initial=page(), preamps=True, direct=True) as ctl:
            client = peer(ctl)
            path = "/devices/0/inputs/1/MonitorMute/value"
            send(ctl, client, edit(ctl, path, "false", "true"))
            if phase == "observing":
                await wait_pending(ctl)
            source = ctl.observer.source
            source.path.write_text(source.path.read_text().replace("revision 1 eligible 1",
                                                                  "revision 1 eligible 0"))
            assert not ctl.observer.refresh_panel()
            advance(ctl, page())
            advance(ctl, page())
            await ctl.task
            outcome = "declined" if phase == "queued" else "unknown"
            assert reply(client).get("error") == "openapollo.panel_" + outcome
            assert not ctl.observer.state.get_value(path)
            ctl.write.assert_not_called()
    asyncio.run(run())


def test_queued_renewal_never_rebinds_to_a_later_manual_page(session):
    async def run():
        async with session(initial=page(), preamps=True, direct=True) as ctl:
            live = page("input1", 3)
            await change(ctl, "monitor1", True, live)
            for _ in range(5):
                advance(ctl, live, since=44)
            assert ctl.sends.renewal
            expires = ctl.sends.expires
            advance(ctl, live.replace("raw 44", "raw 45"), since=51, manual=51)
            await ctl.sends.renewal
            assert ctl.sends.expires == expires and ctl.write.call_count == 1
            advance(ctl, live.replace("raw 44", "raw 45"), since=51, manual=51)
            await ctl.sends.renewal
            assert ctl.write.call_args[0][:3] == (23, 1, 52)
    asyncio.run(run())
