# SPDX-License-Identifier: GPL-2.0-only
"""Real loopback protocol and CLI against the existing simulated panel."""
import asyncio
import errno
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import panel_alsa
import panel_audio
import panel_control as control
from panel_fixture import Panel, cli, running, wait
from test_panel_monitor import request, unprivileged


def test_desktop3_source_only_when_parked_and_opted_in():
    state = dict(Panel().poll()[0], monitor_level_raw=0, monitor_mute=True,
                 hp1_level_raw=0, preamp_0_gain=10, preamp_1_gain=47, preamp_0_pad=True)
    original = control.desktop_options(state)
    assert not set(original).intersection(control.SOURCE_KEYS)
    assert control.desktop_options(state, source_switch="N") == original
    assert control.desktop_options(state, source_switch=True) == original + control.SOURCE_KEYS
    for n in (1, 2):
        key = f"micline{n}"
        change = control.Change(key, 0, 1, 1, desktop3=True, source_switch=True)
        assert control.Change(key, 0, 1, 1, desktop3=True).expected(state) is None
        mic = dict(state, **{f"preamp_{n-1}_micline": False})
        assert change.expected(state) == mic and change.expected(mic) is None
        assert control.desktop_options(mic, source_switch=True) == control.desktop_options(mic) + (key,)
        assert control.Change(key, 1, 1, 1, desktop3=True, source_switch=True).expected(mic) == state
        for bad in (dict(monitor_mute=False), dict(monitor_level_raw=1), dict(hp1_level_raw=1),
                    dict(monitor_dim=True), dict(monitor_mono=True), dict(altmon_selection=1),
                    dict(talkback_active=True), dict(preamp_0_hiz=True), dict(direct_monitor="input2"),
                    dict(front_panel_focus="headphone"), dict(front_panel_focus="unset"),
                    dict(preamp_0_48v=True), dict(preamp_1_48v=True), dict(preamp_0_link=True),
                    dict(preamp_1_link=True), dict(preamp_0_gain=0), dict(preamp_1_gain=48),
                    dict(preamp_0_gain=10.5), dict(preamp_0_micline=False, preamp_1_micline=False)):
            panel = dict(state, **bad)
            assert control.desktop_options(panel, source_switch=True) == control.desktop_options(panel)
            assert change.expected(panel) is None


@pytest.mark.parametrize("selected", [0, 1])
def test_desktop3_parked_relays_with_preamp_selected(selected):
    panel = dict(Panel().poll()[0], monitor_level_raw=0, monitor_mute=True, hp1_level_raw=0,
                 front_panel_focus="unset", front_panel_input=selected, preamp_1_micline=False)
    guarded = dict(source_switch=True, mic_controls=True, preamp_edits=True)

    def relays(**changes):
        options = control.desktop_options(dict(panel, **changes), **guarded)
        return set(options).intersection(control.SOURCE_KEYS + control.PAD_KEYS)

    assert not relays()
    assert relays(front_panel_focus="monitor") == {"micline2", "micpad2"}
    assert not relays(relay_preamp_focus=1)
    panel["relay_preamp_focus"] = True
    assert relays() == {"micline2", "micpad2"}
    assert relays(preamp_1_micline=True) == set(control.SOURCE_KEYS)
    assert not control.capabilities(panel, False)
    assert not control.capabilities(panel, True, bench_inputs=True)
    for bad in (dict(front_panel_focus="headphone"), dict(front_panel_focus="unknown"),
                dict(front_panel_input=2), dict(front_panel_input=True), dict(hp1_level_raw=1),
                dict(monitor_mute=False), dict(direct_monitor="input2"), dict(preamp_0_48v=True),
                dict(preamp_1_gain=48), dict(preamp_0_hiz=True), dict(preamp_1_link=True)):
        assert not relays(**bad)


def test_parked_pair_keeps_mon_and_send_limits_and_input_ownership_at_any_hp_level():
    panel = dict(Panel().poll()[0], monitor_level_raw=0, monitor_mute=True, hp1_level_raw=0,
                 front_panel_focus="headphone", preamp_0_micline=False, preamp_1_micline=False,
                 relay_parked_pair=True)
    profile = dict(source_switch=True, mic_controls=True, preamp_edits=True)
    keys = set(control.SOURCE_KEYS + control.PAD_KEYS)
    expected = control.desktop_options(panel, **profile)
    assert set(expected) & keys == keys
    for hp in range(193):
        assert control.desktop_options(dict(panel, hp1_level_raw=hp), **profile) == expected
    for bad in (dict(monitor_mute=False), dict(monitor_level_raw=1), dict(hp1_level_raw=193),
                dict(hp1_level_raw=-1), dict(hp1_level_raw=True), dict(hp1_level_raw=1.5),
                dict(direct_monitor="input1"), dict(direct_monitor="input2"), dict(direct_monitor="on"),
                dict(preamp_0_gain=9), dict(preamp_1_gain=48), dict(preamp_1_link=True),
                dict(preamp_0_48v=True), dict(preamp_1_48v=True), dict(preamp_0_hiz=True),
                dict(relay_invalid=True), dict(relay_parked_pair=False), dict(relay_parked_pair=1)):
        assert not keys.intersection(control.desktop_options(dict(panel, **bad), **profile))
    for flag in profile:
        assert not keys.intersection(control.desktop_options(panel, **dict(profile, **{flag: False})))
    for n in (1, 2):
        fx = ("mon", "none") if n == 1 else ("none", "rec")
        options = control.desktop_options(panel, input_fx=fx, **profile)
        assert keys.intersection(options) == keys - {f"micline{n}"}
        assert "link" not in options
        live = dict(panel, monitor_mute=False, hp1_level_raw=100)
        for key in ("phase", "hpf", "micgain", "micpad"):
            target = 32 if key == "micgain" else int(n == 1)
            change = control.Change(f"{key}{n}", target, 1, 1, desktop3=True, source_switch=True, mic=True)
            assert (change.expected(live) is None) == (key == "micpad")
            stale = control.Change(f"{key}{n}", target, 1, 1, desktop3=True, source_switch=True)
            assert stale.expected(panel) is None


def test_manual_phantom_requires_the_parked_live_profile_and_a_mic():
    panel = dict(Panel().poll()[0], monitor_level_raw=0, monitor_mute=True, hp1_level_raw=192,
                 front_panel_focus="headphone", preamp_0_micline=False, preamp_1_micline=False,
                 relay_parked_pair=True, phantom_manual=True, preamp_0_gain=10, preamp_1_gain=65)
    profile = dict(source_switch=True, mic_controls=True, preamp_edits=True,
                   input_fx=("none", "none"), input_fx_source=("none", "none"))

    def grants(state, **overrides):
        return set(control.PHANTOM_KEYS).intersection(control.desktop_options(state, **(profile | overrides)))

    assert grants(panel) == set(control.PHANTOM_KEYS)
    assert grants(dict(panel, preamp_0_micline=True)) == {"phantom2"}
    assert grants(dict(panel, preamp_1_micline=True)) == {"phantom1"}
    for flag in ("source_switch", "mic_controls", "preamp_edits"):
        assert not grants(panel, **{flag: False})
    assert not grants(panel, mic_gain=True)
    for field in ("input_fx", "input_fx_source"):
        for fx in (None, ("unknown", "none"), ("none", "pending"), ("rec", "none"), ("none", "mon")):
            assert not grants(panel, **{field: fx})
    for bad in (dict(phantom_manual=False), dict(phantom_manual=1), dict(relay_parked_pair=False),
                dict(relay_invalid=True), dict(monitor_mute=False), dict(monitor_level_raw=1),
                dict(monitor_dim=True), dict(monitor_mono=True), dict(talkback_active=True),
                dict(altmon_selection=1), dict(preamp_0_hiz=True), dict(preamp_0_link=True),
                dict(preamp_1_link=True), dict(preamp_0_gain=9), dict(preamp_1_gain=66),
                dict(preamp_0_invalid_mic_gain=True), dict(preamp_1_48v=1), dict(preamp_0_micline=0),
                dict(direct_monitor="input1"), dict(direct_monitor="input2"), dict(direct_monitor="on")):
        assert not grants(panel | bad)
    for key in control.PHANTOM_KEYS:
        assert control.Change(key, 1, 1, 1).expected(panel) is None
        assert control.Change(key, 1, 1, 1, desktop3=True).expected(panel) is None
        for bad in (0, 2, -1, True, 1.0):
            assert control.Change(key, bad, 1, 1, desktop3=True, source_switch=True).expected(panel) is None


@unprivileged
def test_manual_phantom_one_channel_one_nonce_with_existing_power_and_fx_guard():
    async def run():
        async with running(runtime=True, managed=True, desktop3=True, source_switch=True,
                           preamp_edits=True, mic_controls=True) as (session, source, _):
            observer = session.observer
            observer.audio_guard = lambda state: panel_audio.validate_panel(state, desktop=True, controls=session)
            session.write = Mock(wraps=source.write)
            source.input_fx = source.input_fx_source = ("none", "none")
            source.applied = dict(source.current, relay_parked_pair=True, phantom_manual=True,
                                  preamp_0_micline=False, preamp_1_micline=False, preamp_1_48v=True,
                                  front_panel_focus="unset", front_panel_input=1)
            observer.refresh_panel()
            panel_audio.validate_panel(source.current, initial=True, desktop=True, controls=session)
            assert set(control.PHANTOM_KEYS) <= set(session.options)
            assert "micgain2" not in session.options

            def line(key, target):
                return f"{session.nonce} {key} {target}\n".encode()

            for key, target in (("phantom", 1), ("phantomboth", 1), ("phantom1", 0), ("phantom2", 1)):
                msg = line(key, target)
                assert await request(session.path, msg) == b"declined " + msg
            with control.reserve_source(session.line_permission):
                msg = line("phantom1", 1)
                assert await request(session.path, msg) == b"declined " + msg
            assert await request(session.path, msg) == b"declined " + msg
            msg = line("phantom1", 1)
            for powered in (True, False):
                source.applied["preamp_0_48v"] = powered
                observer.refresh_panel()
            assert await request(session.path, msg) == b"declined " + msg
            queued = control.Change("phantom1", 1, session.generation, 1, desktop3=True, source_switch=True)
            assert session.permitted(queued)
            source.input_fx = ("none", "pending")
            assert not session.permitted(queued)
            source.input_fx = ("none", "none")
            session.write.assert_not_called()
            for count, (n, target) in enumerate(((1, 1), (2, 0), (1, 0), (2, 1)), 1):
                before = source.current.copy()
                msg = line(f"phantom{n}", target)
                assert await request(session.path, msg) == b"applied " + msg
                assert source.current == before | {f"preamp_{n-1}_48v": bool(target)}
                assert set(control.PHANTOM_KEYS) <= set(session.options)
                assert {"direct1", "direct2"} <= set(session.options)
                assert (f"micgain{n}" in session.options) != bool(target)
                assert await request(session.path, msg) == b"declined " + msg
                assert session.write.call_count == count and not session.invalid
    asyncio.run(run())


@unprivileged
def test_parked_pair_cli_round_trip_both_mics_with_hp_focus():
    async def run():
        async with running(runtime=True, managed=True, desktop3=True, source_switch=True,
                           preamp_edits=True, mic_controls=True) as (session, source, port):
            source.applied = dict(source.current, hp1_level_raw=163,
                                  hp1_level_tapered=control.monitor_hw_to_tapered(163),
                                  front_panel_focus="headphone", relay_parked_pair=True)
            session.observer.refresh_panel()
            parked = source.current.copy()
            with control.reserve_source(session.line_permission):
                result = await cli(session, port, "--socket", session.path, "1",
                                   "source", "mic", verb="input")
                assert result[0] == 1 and source.current == parked and not session.invalid
            for n, op, value in ((1, "source", "mic"), (2, "source", "mic"),
                                 (1, "pad", "on"), (2, "pad", "on"),
                                 (2, "pad", "off"), (1, "pad", "off"),
                                 (1, "source", "line"), (2, "source", "line")):
                result = await cli(session, port, "--socket", session.path, str(n), op, value, verb="input")
                assert result[0] == 0, result
            assert source.current == parked and not session.invalid
    asyncio.run(run())


@unprivileged
def test_parked_relay_ignores_only_independent_hp_and_encoder_changes():
    async def run():
        async with running(runtime=True, managed=True, desktop3=True, source_switch=True,
                           preamp_edits=True, mic_controls=True) as (session, source, port):
            source.applied = dict(source.current, relay_parked_pair=True, hp1_level_raw=140,
                                  hp1_level_tapered=control.monitor_hw_to_tapered(140))
            session.observer.refresh_panel()
            write = source.write

            def physical_turn(change):
                write(change)
                source.applied.update(hp1_level_raw=141, hp1_level_tapered=control.monitor_hw_to_tapered(141),
                                      front_panel_focus="headphone", front_panel_input=1)

            session.write = physical_turn
            result = await cli(session, port, "--socket", session.path, "1",
                               "source", "mic", verb="input")
            assert result[0] == 0 and not session.invalid, result
            current = source.current
            assert current["hp1_level_raw"] == 141 and not current["preamp_0_micline"]
            for other in ({"hp1_level_raw": 193}, {"preamp_1_gain": 48}, {"preamp_1_48v": True},
                          {"monitor_mute": False}, {"direct_monitor": "input2"}):
                assert not session._relay_matches(dict(current, **other), current)
            with control.reserve_source(session.line_permission):
                result = await cli(session, port, "--socket", session.path, "1", "pad", "on", verb="input")
                assert result[0] == 1 and not session.invalid and not source.current["preamp_0_pad"]
    asyncio.run(run())


@unprivileged
@pytest.mark.parametrize("key", ("1176", "live", ""))
def test_virtual_insert_keeps_dry_inputs_without_monitor_offers(key):
    async def run():
        async with running(runtime=True, managed=True, desktop3=True) as (session, source, port):
            session.insert_key = key
            session.observer.refresh_panel()
            options = set(session._options(source.current))
            assert {"level", "mute", "hp", "gain1", "gain2"} <= options
            assert not any(key.startswith(("monitor", "direct", "imute")) for key in options)
            for operation in ("monitor", "direct", "mute"):
                result = await cli(session, port, "--socket", session.path, "1", operation,
                                   "on", verb="input")
                assert result[0] == 1
            assert source.direct == "off" and not session.invalid
    asyncio.run(run())


@unprivileged
def test_desktop3_independent_source_roundtrip():
    async def run():
        async with running(runtime=True, managed=True, desktop3=True, source_switch=True) as (
                session, source, port):
            assert "micline1" not in session.options
            assert (await cli(session, port, "hp", "-96"))[0] == 0
            for op in ("mute", "monitor"):
                assert (await cli(session, port, "--socket", session.path, "1",
                                  op, "on", verb="input"))[0] == 0
            # A muted mixer choice is silent. The measured send is authoritative.
            assert source.direct == "off"
            parked = source.current.copy()
            session.write = Mock(wraps=source.write)

            async def select(channel, value, *, ok=True):
                result = await cli(session, port, "--socket", session.path, str(channel),
                                   "source", value, verb="input")
                assert result[0] == (0 if ok else 1), result

            for n in (1, 2):
                assert set(control.SOURCE_KEYS) <= set(session.options)
                stale = f"{session.nonce} micline{n} 0\n".encode()
                await select(n, "mic")
                assert source.current == dict(parked, **{f"preamp_{n-1}_micline": False})
                assert f"micline{n}" in session.options and f"micline{3-n}" not in session.options
                assert f"gain{3-n}" in session.options
                assert not {f"gain{n}", f"hpf{n}", f"phase{n}", "micpad1", "micpad2", "link"} & set(session.options)
                await select(n, "mic", ok=False)
                await select(3-n, "mic", ok=False)
                await select(n, "line")
                assert await request(session.path, stale) == b"declined " + stale
                assert source.current == parked and not session.invalid
                assert not session.permitted(session.write.call_args_list[-2].args[0])
            assert session.write.call_count == 4
    asyncio.run(run())


@unprivileged
@pytest.mark.parametrize("case", ["queued", "before", "after", "reverted", "focus", "focus_queued",
                                  "phantom_peer", "phantom_reverted"])
def test_desktop3_source_requires_exact_panel_through_confirmation(case, tmp_path):
    async def run():
        focus = case in ("focus", "focus_queued")
        phantom = case.startswith("phantom")
        queued = case in ("queued", "focus_queued")
        async with running(runtime=True, managed=True, desktop3=True, source_switch=True,
                           preamp_edits=focus or phantom, mic_controls=focus or phantom) as (session, source, port):
            session.phantom_fault = tmp_path / control.PHANTOM_FAULT
            source.applied = dict(source.current, hp1_level_raw=0, hp1_level_tapered=0.)
            if phantom:
                source.input_fx = source.input_fx_source = ("none", "none")
                source.applied.update(relay_parked_pair=True, phantom_manual=True, preamp_0_micline=False)
            if focus:
                source.applied.update(relay_preamp_focus=True, front_panel_focus="unset", front_panel_input=1)
            session.observer.refresh_panel()
            loop = asyncio.get_running_loop()
            writes = []

            def write(change):
                async def simulate():
                    assert session.permitted(change)
                    if queued or case == "before":
                        field = "front_panel_input" if focus else "preamp_1_gain"
                        old = source.applied[field]
                        source.applied[field] = 0 if focus else 38
                        session.observer.refresh_panel()
                        source.applied[field] = old
                        session.observer.refresh_panel()
                        assert not session.permitted(change)
                    if queued:
                        return
                    writes.append(change)
                    source.write(change)
                    session.observer.refresh_panel()
                    moves = {"after": dict(preamp_1_pad=True), "reverted": dict(preamp_0_micline=True),
                             "phantom_peer": dict(preamp_1_48v=True), "phantom_reverted": dict(preamp_0_48v=False),
                             "focus": dict(front_panel_input=0)}
                    if case in moves:
                        source.applied.update(moves[case])
                        session.observer.refresh_panel()
                        source.applied.update(session.target)
                        session.observer.refresh_panel()

                asyncio.run_coroutine_threadsafe(simulate(), loop).result(timeout=2)
                if queued:
                    raise OSError(errno.ESTALE, "panel moved")

            session.write = write
            operation = "phantom1 1" if phantom else "micline1 0"
            line = f"{session.nonce} {operation}\n".encode()
            response = await request(session.path, line)
            assert session.phantom_fault.exists() == (phantom and not queued)
            if queued:
                assert response == b"declined " + line and not session.invalid and not writes
                await wait(lambda: session.nonce)
                assert await request(session.path, line) == b"declined " + line
            else:
                assert len(writes) == 1 and not response and session.invalid and not session.nonce
                assert not session.superseded
    asyncio.run(run())


def test_desktop3_native_ranges_and_independent_line_inputs():
    state = dict(Panel().poll()[0], monitor_dim=True, monitor_mono=True, monitor_mute=True,
                 monitor_level_raw=192, monitor_level_tapered=1., direct_monitor="on",
                 hp1_level_raw=191, hp1_level_tapered=control.monitor_hw_to_tapered(191),
                 talkback_active=True, altmon_selection=2, preamp_0_micline=False,
                 preamp_0_hiz=True, preamp_0_gain=65, preamp_1_gain=0,
                 preamp_0_48v=True, preamp_1_48v=True)
    common = {"level", "mute", "hp", "dim", "mono", "direct1", "direct2"}
    for focus, selected in (("monitor", 0), ("headphone", 1), ("unset", 0), ("unset", 1)):
        state.update(front_panel_focus=focus, front_panel_input=selected)
        assert set(control.desktop_options(state)) == common | {"gain2", "hpf2", "phase2"}
    for link in ("preamp_0_link", "preamp_1_link"):
        assert set(control.desktop_options(dict(state, **{link: True}))) == common
    for bad in (dict(front_panel_input=2), dict(direct_monitor="changing"),
                dict(monitor_level_raw=193), dict(hp1_level_raw=-1)):
        assert not control.desktop_options(dict(state, **bad))

    def expected(op, target):
        return control.Change(op, target, 1, 1, desktop3=True).expected(state)

    for op, target in (("gain2", 10), ("gain2", 65), ("level", 0), ("hp", 192), ("mono", 0)):
        assert expected(op, target)
    for op, target in (("gain2", 9), ("gain2", 66), ("gain2", 10.5), ("level", 193), ("hp", -1),
                       ("mute", 2), ("gain1", 10), ("hpf1", 1), ("micline1", 1), ("micpad1", 1),
                       ("link", 1), ("desktop3", 1), ("level", 192)):
        assert expected(op, target) is None


def test_desktop3_mic_edits_are_independent_of_relay_and_other_input():
    state = dict(Panel().poll()[0], preamp_0_micline=False, preamp_1_micline=False,
                 preamp_0_gain=10, preamp_1_gain=65, front_panel_focus="headphone",
                 monitor_level_raw=192, monitor_mute=False, direct_monitor="on",
                 talkback_active=True, altmon_selection=2, monitor_mono=True)
    groups = [{f"gain{n}", f"hpf{n}", f"phase{n}", f"micpad{n}"} for n in (1, 2)]
    base = set(control.desktop_options(state))
    assert set(control.desktop_options(state, source_switch=True, mic_controls="N")) == base
    assert set(control.desktop_options(state, mic_gain="Y")) == base
    assert set(control.desktop_options(state, mic_controls=True)) == base | groups[0] | groups[1]
    assert control.desktop_options(state, mic_controls=True, mic_gain=True) == control.desktop_options(
        state, mic_controls=True)
    for focus, selected in (("monitor", 0), ("headphone", 1), ("unset", 0), ("unset", 1)):
        state.update(front_panel_focus=focus, front_panel_input=selected)
        assert set(control.desktop_options(state, mic_gain=True)) == base | {"micgain1", "micgain2"}
    for i, group in enumerate(groups):
        p = f"preamp_{i}_"
        other = {f"micgain{2-i}"}
        for field, value in (("gain", 0), ("gain", 66), ("gain", 10.5), ("48v", True), ("48v", 0)):
            blocked = dict(state, **{p + field: value})
            assert set(control.desktop_options(blocked, mic_controls=True)) == base | groups[1-i]
            assert set(control.desktop_options(blocked, mic_gain=True)) == base | other
        linked = dict(state, **{p + "link": True})
        assert set(control.desktop_options(linked, mic_controls=True)) == base
        assert set(control.desktop_options(linked, mic_gain=True)) == base
        line = dict(state, **{p + "micline": True})
        assert set(control.desktop_options(line, mic_gain=True)) == set(control.desktop_options(line)) | other
        key = f"micgain{i+1}"
        value = 10 if i else 65
        change = control.Change(key, value, 1, 1, desktop3=True, mic=True)
        assert change.expected(state) == dict(state, **{p + "gain": value})
        assert change.expected(line) is None
        assert control.Change(key, value, 1, 1, desktop3=True).expected(state) is None
        assert control.Change(key, value, 1, 1, mic=True).expected(state) is None
        for bad in (9, 66, 10.5, state[p + "gain"]):
            assert control.Change(key, bad, 1, 1, desktop3=True, mic=True).expected(state) is None
        for key in group:
            value = {"gain": 10 if i else 65, "hpf": 1-i, "phase": 1-i, "micpad": 1}[key[:-1]]
            change = control.Change(key, value, 1, 1, desktop3=True, mic=True)
            assert change.expected(state) and change.expected(line) is None
            assert control.Change(key, value, 1, 1, desktop3=True).expected(state) is None
    state["preamp_0_hiz"] = True
    assert set(control.desktop_options(state, mic_controls=True)) == base | groups[1]
    assert set(control.desktop_options(state, mic_gain=True)) == base | {"micgain2"}


@unprivileged
def test_desktop3_gain_only_cli_roundtrip():
    async def run():
        async with running(runtime=True, managed=True, desktop3=True, mic_gain=True) as (
                session, source, port):
            session.write = Mock(wraps=source.write)
            source.applied = dict(source.current, preamp_0_micline=False, preamp_1_micline=False,
                                  front_panel_focus="unset", front_panel_input=1)
            session.observer.refresh_panel()
            for n in (1, 2):
                for key in ("gain", "hpf", "phase", "micpad", "micline"):
                    wire = f"{session.nonce} {key}{n} {65 if key == 'gain' else 1}\n".encode()
                    assert await request(session.path, wire) == b"declined " + wire
                original = source.current.copy()
                result = await cli(session, port, "--socket", session.path, str(n), "gain", "65", verb="input")
                assert result[0] == 0, result
                assert source.current == dict(original, **{f"preamp_{n-1}_gain": 65})
                edit = session.write.call_args.args[0]
                assert edit.operation == f"micgain{n}" and edit.mic
            assert session.write.call_count == 2 and not session.invalid
    asyncio.run(run())


@unprivileged
def test_desktop3_non_relay_mic_edits_and_matched_line_link():
    async def run():
        async with running(runtime=True, managed=True, desktop3=True, preamp_edits=True) as (
                session, source, port):
            session.write = Mock(wraps=source.write)

            async def edit(n, op, value):
                result = await cli(session, port, "--socket", session.path, str(n), op, value, verb="input")
                assert result[0] == 0, result
                assert not session.invalid

            line = dict(source.current, preamp_0_gain=65, preamp_1_gain=65, preamp_1_lowcut=False,
                        preamp_1_phase=False, front_panel_focus="headphone", monitor_mute=False)
            source.applied = line.copy()
            session.observer.refresh_panel()
            assert "link" in session.options
            await edit(1, "link", "on")
            assert source.current == dict(line, preamp_0_link=True, preamp_1_link=True)
            assert not set(session.options).intersection(control.PREAMP_KEYS)
            await edit(2, "link", "off")
            assert source.current == line
            for n in (1, 2):
                p = f"preamp_{n-1}_"
                for bad in ({"preamp_0_hiz": True}, {p+"gain": 64}, {p+"pad": True}, {p+"link": True},
                            {p+"48v": True}, {p+"phase": True}, {p+"lowcut": True}, {p+"micline": False}):
                    assert "link" not in control.desktop_options(dict(line, **bad), preamp_edits=True)
                source.applied = dict(line, **{p+"micline": False})
                session.observer.refresh_panel()
                assert "link" not in session.options
                for op in ("gain", "micpad", "micline"):
                    assert f"{op}{n}" not in session.options
                for op, value in (("gain", "35"), ("hpf", "on"), ("phase", "on")):
                    await edit(n, op, value)
                    change = session.write.call_args.args[0]
                    assert change.mic and change.expected(line) is None
                assert source.current == dict(line, **{p+"micline": False, p+"gain": 35,
                                                        p+"lowcut": True, p+"phase": True})
            assert session.write.call_count == 8
    asyncio.run(run())


def test_active_fx_source_requires_confirmed_binding_but_link_requires_empty_inputs():
    panel = dict(Panel().poll()[0], monitor_level_raw=0, monitor_mute=True,
                 hp1_level_raw=0, preamp_1_lowcut=False, preamp_1_phase=False, relay_parked_pair=True)
    profile = dict(source_switch=True, mic_controls=True, preamp_edits=True, input_fx=("mon", "rec"))
    for state in (("line", "line"), ("mic", "line"), ("unknown", "none")):
        options = control.desktop_options(panel, input_fx_source=state, **profile)
        assert "link" not in options
        for n, source in enumerate(state, 1):
            assert (f"micline{n}" in options) == (source == "line")
            assert (f"direct{n}" in options) == (source == "line")
        live = dict(panel, direct_monitor="on")
        options = control.desktop_options(live, input_fx_source=state, **profile)
        assert {"direct1", "direct2"} <= set(options)
        assert not set(control.SOURCE_KEYS).intersection(options)


@pytest.mark.parametrize("state", ["rec", "mon", "pending", "unknown"])
@pytest.mark.parametrize("n", [1, 2])
def test_input_fx_restricts_only_owned_source_and_unsettled_send(state, n):
    panel = dict(Panel().poll()[0], monitor_level_raw=0, monitor_mute=True,
                 hp1_level_raw=0, preamp_1_lowcut=False, preamp_1_phase=False)
    guarded = dict(source_switch=True, mic_controls=True, preamp_edits=True)
    fx = ("none", state) if n == 2 else (state, "none")
    original = set(control.desktop_options(panel, **guarded))
    assert {"link", "micline1", "micline2", "direct1", "direct2"} <= original
    blocked = {"link", f"micline{n}"}
    if state in ("pending", "unknown"):
        blocked.add(f"direct{n}")
    assert set(control.desktop_options(panel, input_fx=fx, **guarded)) == original - blocked
    panel[f"preamp_{n-1}_micline"] = False
    options = control.desktop_options(panel, input_fx=fx, **guarded)
    assert f"micline{n}" not in options
    assert {f"micpad{n}", f"micgain{n}", f"hpf{n}", f"phase{n}"} <= set(options)


@unprivileged
@pytest.mark.parametrize("n", [1, 2])
def test_insert_keeps_guarded_pad_and_other_cli_controls_without_source(n):
    async def run():
        async with running(runtime=True, managed=True, desktop3=True, source_switch=True,
                           mic_controls=True, preamp_edits=True) as (session, source, port):
            source.input_fx = ("rec", "none") if n == 1 else ("none", "mon")
            source.applied = dict(source.current, hp1_level_raw=0, hp1_level_tapered=0.,
                                  front_panel_focus="unset", front_panel_input=2-n,
                                  relay_preamp_focus=True, **{f"preamp_{n-1}_micline": False})
            session.observer.refresh_panel()
            session.write = Mock(wraps=source.write)

            async def edit(op, value, *, ok=True):
                result = await cli(session, port, "--socket", session.path, str(n), op, value, verb="input")
                assert result[0] == (0 if ok else 1), result
                assert not session.invalid

            assert f"micpad{n}" in session.options and f"micline{n}" not in session.options
            await edit("source", "line", ok=False)
            session.write.assert_not_called()
            await edit("pad", "on")
            assert session._relay(session.write.call_args.args[0].operation)
            await edit("gain", "48")
            await edit("pad", "off", ok=False)
            assert session.write.call_count == 2
            await edit("gain", "47")
            await edit("pad", "off")
            assert source.current[f"preamp_{n-1}_pad"] is False
            assert source.current[f"preamp_{n-1}_micline"] is False
    asyncio.run(run())


@unprivileged
def test_input_fx_changes_during_independent_panel_commands():
    async def run():
        async with running(runtime=True, managed=True, desktop3=True, source_switch=True,
                           mic_controls=True, preamp_edits=True) as (session, source, port):
            session.insert_key, session.live_direct = "live", True
            source.applied = dict(source.current, hp1_level_raw=0, hp1_level_tapered=0.,
                                  preamp_1_lowcut=False, preamp_1_phase=False)
            observer = session.observer
            observer.audio_guard = lambda state: panel_audio.validate_panel(
                state, controls=session, desktop=True)
            observer.refresh_panel()
            original = session.nonce
            source.input_fx = ("pending", "none")
            # A worker can see updated ownership before the next panel frame.
            for key, target in (("micline1", 0), ("link", 1), ("direct1", 1)):
                assert not session.permitted(control.Change(key, target, source.generation, 1,
                                                            desktop3=True, source_switch=True))
            observer.refresh_panel()
            assert original != session.nonce and "monitor1" not in session.options
            assert {"monitor2", "gain1", "micline2"} <= set(session.options)

            async def apply(command, state):
                def write(change):
                    source.input_fx = (state, "none")
                    source.write(change)

                session.write = write
                line = f"{session.nonce} {command}\n".encode()
                assert await request(session.path, line) == b"applied " + line
                assert not session.invalid and session.nonce and "gain1" in session.options

            await apply("micline2 0", "rec")
            await apply("micpad2 1", "unknown")
            await apply("gain1 38", "mon")
            await apply("monitor1 1", "pending")
            assert {"monitor1", "direct1", "imute1"} <= set(session.options)
            await apply("monitor1 0", "unknown")
            assert session.route == "off" and "direct1" not in session.options
    asyncio.run(run())


@unprivileged
def test_desktop3_guarded_preamp_relays():
    async def run():
        async with running(runtime=True, managed=True, desktop3=True, mic_controls=True,
                           source_switch=True, preamp_edits=True) as (session, source, port):
            parked = dict(source.current, hp1_level_raw=0, hp1_level_tapered=0.,
                          relay_preamp_focus=True, front_panel_focus="unset", front_panel_input=1,
                          preamp_0_gain=22, preamp_1_gain=22, preamp_1_lowcut=False, preamp_1_phase=False)
            source.applied = parked.copy()
            session.observer.refresh_panel()
            session.write = Mock(wraps=source.write)

            async def edit(n, op, value, *, ok=True):
                result = await cli(session, port, "--socket", session.path, str(n), op, value, verb="input")
                assert result[0] == (0 if ok else 1), result
                assert not session.invalid

            for n in (1, 2):
                await edit(n, "source", "mic")
                assert f"micpad{n}" in session.options
                # Crossing the relay limit must not change the gain key
                # during a continuous Console turn or lose a CLI receipt.
                for gain in (47, 48, 47, 22):
                    await edit(n, "gain", str(gain))
                    assert session.write.call_args.args[0].operation == f"micgain{n}"
                    assert (f"micpad{n}" in session.options) == (gain <= 47)
                await edit(n, "pad", "on")
                pad = session.write.call_args.args[0]
                assert session._relay(pad.operation)
                stale = f"{session.nonce} micpad{n} 0\n".encode()
                source.applied.update(hp1_level_raw=12)
                session.observer.refresh_panel()
                assert all(k not in session.options for k in (*control.PAD_KEYS, *control.SOURCE_KEYS))
                assert f"micgain{n}" in session.options and f"gain{n}" not in session.options
                assert await request(session.path, stale) == b"declined " + stale
                await edit(n, "pad", "off", ok=False)
                await edit(n, "gain", "21")
                await edit(n, "hpf", "on")
                await edit(n, "phase", "on")
                assert session.write.call_args.args[0].mic
                source.applied.update(hp1_level_raw=0)
                session.observer.refresh_panel()
                await edit(n, "phase", "off")
                await edit(n, "hpf", "off")
                await edit(n, "gain", "22")
                await edit(n, "pad", "off")
                await edit(n, "source", "line")
                assert source.current == parked
            assert session.write.call_count == 28
    asyncio.run(run())


@unprivileged
def test_desktop3_unlink_accepts_independent_knob_turn_and_can_decline_a_stale_edit():
    async def run():
        async with running(runtime=True, managed=True, desktop3=True, preamp_edits=True) as (
                session, source, port):
            source.applied = dict(source.current, preamp_0_gain=39, preamp_0_link=True, preamp_1_link=True,
                                  preamp_1_lowcut=False, preamp_1_phase=False)
            session.observer.refresh_panel()
            def stale(change):
                source.applied["preamp_1_gain"] = 38
                raise OSError(errno.ESTALE, "panel moved")

            session.write = Mock(side_effect=stale)
            wire = f"{session.nonce} link 0\n".encode()
            assert await request(session.path, wire) == b"declined " + wire
            assert not session.invalid and session.write.call_count == 1
            source.applied["preamp_1_gain"] = 39
            await wait(lambda: "link" in session.options)

            def unlink(change):
                source.write(change)
                source.applied["preamp_1_gain"] = 38

            session.write = unlink
            wire = f"{session.nonce} link 0\n".encode()
            assert await request(session.path, wire) == b"applied " + wire
            assert not session.invalid and "link" not in session.options
            assert source.current["preamp_1_gain"] == 38
            assert {"gain1", "gain2"}.issubset(session.options)

            def link(change):
                source.write(change)
                source.applied.update(preamp_0_gain=40, preamp_1_gain=40)

            source.applied["preamp_1_gain"] = 39
            await wait(lambda: "link" in session.options)
            session.write = link
            wire = f"{session.nonce} link 1\n".encode()
            assert await request(session.path, wire) == b"applied " + wire
            assert not session.invalid and "link" in session.options
            assert source.current["preamp_0_gain"] == source.current["preamp_1_gain"] == 40
    asyncio.run(run())


@unprivileged
def test_desktop3_mic_cli_roundtrip():
    async def run():
        async with running(runtime=True, managed=True, desktop3=True, mic_controls=True) as (
                session, source, port):
            stale = f"{session.nonce} gain1 65\n".encode()
            source.applied = dict(source.current, preamp_0_micline=False, preamp_1_micline=False,
                                  front_panel_focus="unset", front_panel_input=1)
            session.observer.refresh_panel()
            assert await request(session.path, stale) == b"declined " + stale
            assert not set(session.options).intersection(control.SOURCE_KEYS)
            for n in (1, 2):
                for op, value, field, target in (("gain", "65", "gain", 65), ("pad", "on", "pad", True),
                                                  ("hpf", "on" if n == 1 else "off", "lowcut", n == 1),
                                                  ("phase", "on" if n == 1 else "off", "phase", n == 1),
                                                  ("gain", "10", "gain", 10)):
                    original = source.current.copy()
                    result = await cli(session, port, "--socket", session.path, str(n), op, value, verb="input")
                    assert result[0] == 0, result
                    assert source.current == dict(original, **{f"preamp_{n-1}_{field}": target})
            assert not session.invalid
    asyncio.run(run())


@unprivileged
@pytest.mark.parametrize("line,gain_only", [(False, False), (False, True), (True, False)])
def test_desktop3_switch_after_verified_preamp_edit_supersedes_receipt(line, gain_only):
    async def run():
        async with running(runtime=True, managed=True, desktop3=True, mic_controls=not line and not gain_only,
                           mic_gain=gain_only) as (session, source, port):
            source.applied = dict(source.current, preamp_0_micline=line)
            session.observer.refresh_panel()
            poll = source.poll

            def physical_switch():
                if session.busy and session.write_complete and session.moved:
                    source.applied["preamp_0_micline"] = not line
                return poll()

            source.poll = physical_switch
            session.write = Mock(wraps=source.write)
            old = session.nonce
            key = "micgain1" if gain_only else "gain1"
            command = f"{old} {key} 40\n".encode()
            assert await request(session.path, command) == b"changed " + command
            session.write.assert_called_once()
            assert not session.invalid and session.nonce and session.nonce != old
            assert session.previous == source.current
            assert ("gain1" in session.options) is not line
            assert "micgain1" not in session.options
            assert (await cli(session, port, "hp", "-96"))[0] == 0
    asyncio.run(run())


@unprivileged
@pytest.mark.parametrize("gain_only", [False, True])
@pytest.mark.parametrize("case", [
    "queued", "withdrawn", "line", "mic", "phantom", "link", "hiz", "other", "reserved",
])
def test_desktop3_preamp_keeps_original_source_through_confirmation(case, gain_only):
    async def run():
        async with running(runtime=True, managed=True, desktop3=True, mic_controls=not gain_only,
                           mic_gain=gain_only) as (session, source, port):
            line = case == "line"
            source.applied = dict(source.current, preamp_0_micline=line)
            session.observer.refresh_panel()
            loop = asyncio.get_running_loop()

            def write(change):
                async def simulate():
                    assert change.mic != line and session.permitted(change)
                    if case == "withdrawn":
                        session.mic_controls, session.mic_gain = session.mic_gain, session.mic_controls
                        assert not session.permitted(change)
                        return
                    if case != "queued":
                        source.write(change)
                        if case == "reserved":
                            source.applied["preamp_0_invalid_mic_gain"] = True
                        session.observer.refresh_panel()
                    if case == "reserved":
                        return
                    if case == "other":
                        source.applied.update(preamp_1_micline=False, preamp_1_48v=True,
                                              front_panel_focus="headphone")
                        session.observer.refresh_panel()
                        return
                    field = {"phantom": "preamp_0_48v", "link": "preamp_1_link",
                             "hiz": "preamp_0_hiz"}.get(case, "preamp_0_micline")
                    source.applied[field] = not source.applied[field]
                    session.observer.refresh_panel()
                    source.applied[field] = not source.applied[field]
                    session.observer.refresh_panel()
                    assert not session.permitted(change)

                asyncio.run_coroutine_threadsafe(simulate(), loop).result(timeout=2)
                if case in ("queued", "withdrawn"):
                    raise OSError(errno.ESTALE, "panel moved")

            session.write = write
            key = "micgain1" if gain_only and not line else "gain1"
            command = f"{session.nonce} {key} 65\n".encode()
            response = await request(session.path, command)
            if case == "other":
                assert response == b"applied " + command and not session.invalid
                assert session.previous == source.current and session.nonce
            elif case in ("queued", "withdrawn"):
                assert response == b"declined " + command and not session.invalid
            else:
                assert not response and session.invalid and not session.superseded
    asyncio.run(run())


@unprivileged
@pytest.mark.parametrize("live_direct", (False, True))
def test_desktop3_live_session_and_withdrawal(live_direct):
    async def run():
        async with running(runtime=True, managed=True, desktop3=True) as (session, source, port):
            if live_direct:
                session.insert_key = "live"
                session.live_direct = True
            observer = session.observer
            observer.audio_guard = lambda state: panel_audio.validate_panel(
                state, controls=session, desktop=True)
            session.line_permission.unlink()
            assert observer.refresh_panel() and not session.nonce
            session.line_permission.touch()
            source.applied = dict(source.current, front_panel_focus="unset", front_panel_input=1,
                                  monitor_dim=True, monitor_mono=True, preamp_0_gain=60)
            assert observer.refresh_panel()
            offer = observer.state.get_value(session.property_path).split()
            assert offer == [session.nonce, "desktop3", *session.options]
            assert all("max" not in name and name != "desktop3" for name in session.options)
            queued = control.Change("gain1", 65, source.generation, 1, desktop3=True)
            assert session.permitted(queued)
            source.applied["preamp_0_micline"] = False
            assert observer.refresh_panel() and not session.permitted(queued)
            assert "gain1" not in session.options and "gain2" in session.options
            stale = f"{offer[0]} gain1 65\n".encode()
            assert await request(session.path, stale) == b"declined " + stale
            for command in ("desktop3 1", "level 193", "gain1 66", "micline2 0"):
                line = f"{session.nonce} {command}\n".encode()
                assert await request(session.path, line) == b"declined " + line

            async def edit(*args, verb="monitor"):
                if verb == "input":
                    args = ("--socket", session.path, *args)
                result = await cli(session, port, *args, verb=verb)
                assert result[0] == 0, result

            await edit("level", "0")
            await edit("hp", "0")
            await edit("mute", "off")
            await edit("1", "monitor", "on", verb="input")
            await edit("2", "gain", "65", verb="input")
            await edit("2", "monitor", "on", verb="input")
            await edit("1", "mute", "on", verb="input")
            assert source.direct == "input2" and source.current["preamp_1_gain"] == 65
            assert source.state == (192, False) and source.current["hp1_level_raw"] == 192
            assert session._mix_state(observer.profile.inputs[0]) == (True, True)
            old = session.nonce
            session.line_permission.rename(session.line_permission.with_name("controls-closing"))
            assert not session.permitted(control.Change("hp", 0, source.generation, 1, desktop3=True))
            await wait(session.line_permission.with_name("controls-idle").is_file)
            assert session.nonce != old and session.options == ("direct2",)
            assert observer.state.get_value(session.property_path) == f"{session.nonce} desktop3 direct2"
            await edit("2", "direct", "off", verb="input")
            assert source.direct == "off" and not session.invalid
            assert not session.nonce and not observer.state.get_value(session.property_path)
    asyncio.run(run())


@unprivileged
def test_desktop_controls_and_readback():
    async def run():
        async with running(runtime=True) as (session, source, port):
            assert session.options == ("mute", "hp")
            assert (await cli(session, port, "--socket", session.path, "1",
                              "direct", "on", verb="input"))[0] == 1
            assert not source.applied
            assert (await cli(session, port, "hp", "-96"))[0] == 0
            assert session.options == ("mute", "direct1", "direct2")
            parked = source.applied
            code, out, err = await cli(session, port, "--meters", verb="panel")
            assert code == 0 and "Local controls mute, direct1, direct2" in out, (code, out, err)
            for args in (("level", "-96"), ("mute", "on"), ("level", "-90"), ("dim", "on")):
                assert (await cli(session, port, *args))[0] == 1
            assert source.applied is parked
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
@pytest.mark.parametrize("event", ["disconnect", "wrong-token", "wrong-mode", "panel-change", "withdrawn"])
def test_fx_hold_never_reopens_a_send_without_its_owner_and_confirmation(monkeypatch, event):
    async def run():
        async with running(runtime=True, managed=True, desktop3=True) as (session, source, _):
            source.input_fx = ("none", "none")
            session.insert_key, session.live_direct = "live", True
            await wait(lambda: "monitor1" in session.options)
            send = f"{session.nonce} monitor1 1\n".encode()
            assert await request(session.path, send) == b"applied " + send
            token = b"a"*32
            line = b"hold 0 1 none " + token + b"\n"
            assert not await request(session.path, line)  # Only the parent can hold.
            assert source.direct == "input1"
            monkeypatch.setattr(control.os, "getppid", control.os.getpid)
            reader, writer = await asyncio.open_unix_connection(session.path)
            try:
                writer.write(line)
                assert await asyncio.wait_for(reader.readline(), 3) == b"applied " + line
                assert source.direct == "off"
                assert "monitor1" not in session.options
                assert "direct1" not in session.options
                if event == "panel-change":
                    source.applied["preamp_0_gain"] += 1
                    await wait(lambda: session.fx_interrupted)
                    source.applied["preamp_0_gain"] -= 1
                if event == "withdrawn":
                    session.line_permission.unlink()
                if event != "disconnect":
                    mode = b"rec" if event == "wrong-mode" else b"none"
                    writer.write(b"resume " + mode + b" " + (b"b"*32 if event == "wrong-token" else token) + b"\n")
                writer.write_eof()
                assert not await asyncio.wait_for(reader.read(128), 3)
                assert source.direct == "off"
                assert session._mix_state(session.observer.profile.inputs[0]) == (True, True)
                assert session.fx_hold is None and not session.invalid
                if event != "withdrawn":
                    await wait(lambda: "imute1" in session.options)
            finally:
                writer.close()
    asyncio.run(run())


@unprivileged
def test_desktop_input_monitor_and_mute():
    async def run():
        async with running(runtime=True, managed=True) as (session, source, port):
            writes = []

            def write(change):
                writes.append((change.operation, change.target))
                source.write(change)

            session.write = write

            async def edit(n, op, value, *, ok=True):
                result = await cli(session, port, "--socket", session.path, str(n), op, value,
                                   verb="input")
                assert result[0] == (0 if ok else 1), result

            # HP starts up. With no send, muting is a local mix choice.
            await edit(1, "monitor", "on", ok=False)
            nonce = session.nonce
            await edit(1, "mute", "on")
            assert nonce != session.nonce
            replay = f"{nonce} imute1 0\n".encode()
            assert await request(session.path, replay) == b"declined " + replay
            await edit(1, "monitor", "on")
            await edit(1, "mute", "off", ok=False)
            await edit(1, "direct", "on", ok=False)
            assert not writes and source.direct == "off"
            code, out, err = await cli(session, port, "--meters", verb="panel")
            assert code == 0 and "Input monitoring ON Mute ON Send OFF" in out, (out, err)
            # Both LINE ceilings coexist with the new controls. An edit
            # to one choice never silently toggles the other.
            assert (await cli(session, port, "hp", "-96"))[0] == 0
            assert "line1max39" in session.options and "imute1" in session.options
            await edit(2, "gain", "38")
            await edit(1, "mute", "off")
            await edit(2, "monitor", "on")
            assert source.direct == "on"
            await edit(1, "mute", "on")
            assert source.direct == "input2"
            await edit(1, "monitor", "off")
            await edit(1, "mute", "off")
            await edit(2, "direct", "off")
            assert source.direct == "off" and not session.invalid
            assert writes == [("hp", 0), ("gain2", 38), ("direct1", 1), ("direct2", 1),
                              ("direct1", 0), ("direct2", 0)]
            await edit(2, "mute", "on")
        async with running(runtime=True, managed=True) as (session, source, port):
            for base in session.observer.profile.inputs:
                assert session._mix_state(base) == (False, False)
                for prop in control.MIX_FLAGS.values():
                    meta = session.observer.state.get_prop_dict(base + "/" + prop)
                    assert meta["readonly"] and meta["panel_session"] and not meta.get("panel_readback")
    asyncio.run(run())


@unprivileged
def test_input_mix_rejects_stale_requests_and_withdrawal():
    async def run():
        async with running(runtime=True, managed=True) as (session, source, port):
            assert (await cli(session, port, "hp", "-96"))[0] == 0
            base = session.observer.profile.inputs[0]
            session.write = Mock(side_effect=OSError(errno.ESTALE, "stale"))
            line = f"{session.nonce} monitor1 1\n".encode()
            assert await request(session.path, line) == b"declined " + line
            assert session._mix_state(base) == (False, False) and source.direct == "off"
            await wait(lambda: session.nonce)
            assert session.write.call_count == 1
            line = f"{session.nonce} imute1 1\n".encode()
            session.line_permission.rename(session.line_permission.with_name("controls-closing"))
            assert await request(session.path, line) == b"declined " + line
            assert session._mix_state(base) == (False, False) and session.write.call_count == 1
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


def test_physical_monitor_above_write_ceiling():
    state = Panel().poll()[0]
    for raw in range(149, 193):
        for active in (False, True):
            live = dict(state, monitor_level_raw=raw, monitor_mute=False,
                        monitor_dim=active, monitor_mono=active)
            assert control.capabilities(live, False, 148) == ("level", "mute")
            assert control.capabilities(dict(live, monitor_mute=True), False, 148) == ("level",)
            assert not control.capabilities(live, True)
            assert not control.capabilities(dict(live, talkback_active=True), False)
    for bad in (-1, 193, 156.5, True):
        assert not control.capabilities(dict(state, monitor_level_raw=bad), False)


@unprivileged
def test_desktop_mute_and_lower_after_physical_turn():
    async def run():
        async with running(runtime=True) as (session, source, port):
            source.state = (156, False)  # -18 dB
            await wait(lambda: session.options == ("level", "mute"))
            assert (await cli(session, port, "mute", "on"))[0] == 0
            assert source.state == (156, True) and session.options == ("level",)
            for command in ("mute 0", "level 149", "level 157", "dim 1", "mono 1", "hp 0"):
                line = f"{session.nonce} {command}\n".encode()
                assert await request(session.path, line) == b"declined " + line
            assert (await cli(session, port, "level", "-22"))[0] == 0
            assert source.state == (148, True) and not session.invalid
            assert "mute" not in session.options
    asyncio.run(run())


def test_physical_effects_and_restore_ceiling():
    source = Panel()
    state = source.poll()[0]
    for level in (1, 136):
        state.update(monitor_level_raw=level, monitor_mute=False)
        assert control.capabilities(state, False, level) == ("level", "mute", "hp", "dim", "mono")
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
            source.applied = dict(source.current, monitor_dim=False, hp1_level_raw=0, hp1_level_tapered=0.)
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


@pytest.mark.parametrize("bench", [True, False])
def test_settled_vs_in_flight_send_during_physical_changes(bench):
    source = Panel()
    session = control.PanelControls(SimpleNamespace(source=source), None, bench=bench)
    session.previous = dict(source.poll()[0], direct_monitor="off")
    session.target = dict(session.previous, direct_monitor="input1")
    session.busy = True
    for route in ("off", "input1"):
        assert session.accepts_route(route, parked=False) is (not bench)
        actual = dict(session.previous, direct_monitor=route, monitor_dim=True)
        assert session.accepts_effects(actual) is (not bench)
        assert session._matches_target(actual) is (route == "input1" and not bench)
    assert not session.accepts_route("changing", parked=False)
    assert not session.accepts_effects(dict(actual, direct_monitor="changing"))
    assert session.accepts_route("changing", parked=True)
    assert not session.accepts_route("input2", parked=True)
    assert not session.accepts_route("unknown", parked=True)


@unprivileged
def test_settled_desktop_send_and_physical_turn_in_one_sample():
    async def run():
        async with running(runtime=True) as (session, source, port):
            source.applied = dict(source.current, hp1_level_raw=0, hp1_level_tapered=0.)
            assert session.observer.refresh_panel()
            session.observer.audio_guard = lambda state: panel_audio.validate_panel(
                state, desktop=True, controls=session)
            calls = []

            def write(change):
                calls.append(change.operation)
                source.write(change)
                source.applied.update(monitor_level_raw=156, monitor_mute=False,
                                      monitor_level_tapered=control.monitor_hw_to_tapered(156))

            session.write = write
            line = f"{session.nonce} direct1 1\n".encode()
            assert await request(session.path, line) == b"applied " + line
            await wait(lambda: session.options == ("level", "mute"))
            assert session.route == "input1" and not session.invalid
            assert session.previous["monitor_level_raw"] == 156
            assert calls == ["direct1"]
    asyncio.run(run())


@unprivileged
@pytest.mark.parametrize("command", ["monitor1 1", "gain1 38", "mute 0"])
def test_desktop_edits_confirm_only_the_commanded_fields(command):
    async def run():
        async with running(runtime=True, managed=True) as (session, source, port):
            source.applied = dict(source.current, hp1_level_raw=0, hp1_level_tapered=0.)
            session.observer.refresh_panel()
            session.observer.audio_guard = lambda state: panel_audio.validate_panel(
                state, desktop=True, controls=session)
            loop = asyncio.get_running_loop()

            def write(change):
                def simulate():
                    # Encoder selection can change before readback, followed
                    # by a real adjustment of an unrelated control.
                    source.applied.update(front_panel_focus="headphone")
                    session.observer.refresh_panel()
                    source.write(change)
                    source.applied.update(preamp_1_gain=38)
                    session.observer.refresh_panel()

                loop.call_soon_threadsafe(simulate)

            session.write = write
            line = f"{session.nonce} {command}\n".encode()
            assert await request(session.path, line) == b"applied " + line
            assert not session.invalid and source.current["preamp_1_gain"] == 38
            await wait(lambda: session.previous == source.current)
    asyncio.run(run())


@unprivileged
@pytest.mark.parametrize("desktop3", [False, True])
def test_desktop_rejects_conflicting_gain_while_confirming(desktop3):
    async def run():
        async with running(runtime=True, managed=True, desktop3=desktop3) as (session, source, port):
            source.applied = dict(source.current, hp1_level_raw=0, hp1_level_tapered=0.)
            session.observer.refresh_panel()

            def write(change):
                source.write(change)
                source.applied["preamp_0_gain"] = 37

            session.write = write
            line = f"{session.nonce} gain1 38\n".encode()
            assert not await request(session.path, line)
            assert session.invalid
    asyncio.run(run())


@unprivileged
@pytest.mark.parametrize("case", ["gain", "return", "stale", "route", "legacy"])
def test_physical_change_after_target_sample(case):
    async def run():
        async with running(runtime=True, managed=True, desktop3=case != "legacy") as (session, source, port):
            source.applied = dict(source.current, hp1_level_raw=0, hp1_level_tapered=0.)
            session.observer.refresh_panel()
            poll = source.poll
            edits = []

            def physical_turn():
                if session.moved and not edits:
                    edits.append(source.generation)
                    if case == "stale":
                        session.stamp -= .6
                    if case == "route":
                        source.applied["direct_monitor"] = "off"
                    else:
                        source.applied["preamp_0_gain"] = 37
                elif case == "return" and edits:
                    source.applied["preamp_0_gain"] = 38
                return poll()

            source.poll = physical_turn
            session.write = Mock(wraps=source.write)
            operation = "monitor1 1" if case == "route" else "gain1 38"
            original = session.nonce
            line = f"{original} {operation}\n".encode()
            response = await request(session.path, line)
            assert edits
            if case in ("gain", "return"):
                assert response == b"changed " + line and not session.invalid
                assert session.previous == source.current
                assert session.previous["preamp_0_gain"] == (37 if case == "gain" else 38)
                assert session.nonce and session.nonce != original
                assert await request(session.path, line) == b"declined " + line
            else:
                assert not response and session.invalid and not session.nonce
            session.write.assert_called_once()
    asyncio.run(run())


@unprivileged
@pytest.mark.parametrize("bench,receipt", [(False, b"applied "), (False, b"changed "), (True, b"applied ")])
@pytest.mark.parametrize("failure", ["write", "drain"])
def test_disconnected_client_after_confirmed_write(monkeypatch, bench, receipt, failure):
    async def run():
        async with running(runtime=True, bench=bench, managed=not bench, desktop3=not bench) as (session, source, _):
            poll = source.poll

            def physical_turn():
                if session.moved:
                    source.applied["preamp_0_gain"] = 37
                return poll()

            if receipt == b"changed ":
                source.poll = physical_turn
            session.write = Mock(wraps=source.write)
            old = session.nonce
            line = f"{old} gain1 38\n".encode()
            reader = asyncio.StreamReader()
            reader.feed_data(line)
            reader.feed_eof()
            writer = Mock(drain=AsyncMock())
            getattr(writer, failure).side_effect = BrokenPipeError()
            with monkeypatch.context() as patch:
                patch.setattr(control, "_peer_uid", lambda writer: control.os.getuid())
                await session._accept(reader, writer)

            writer.write.assert_called_once_with(receipt + line)
            session.write.assert_called_once()
            assert not session.busy and session.idle.is_set()
            if bench:
                assert session.invalid and not session.nonce
                return
            assert not session.invalid
            await wait(lambda: session.nonce and session.nonce != old)
            assert session.previous == source.current
            assert session.previous["preamp_0_gain"] == (37 if receipt == b"changed " else 38)
            source.poll = poll
            assert await request(session.path, line) == b"declined " + line
            session.write.assert_called_once()
            next_line = f"{session.nonce} gain1 39\n".encode()
            assert await request(session.path, next_line) == b"applied " + next_line
    asyncio.run(run())


@unprivileged
def test_desktop3_cli_reports_physical_turn_without_retry():
    async def run():
        async with running(runtime=True, managed=True, desktop3=True) as (session, source, port):
            poll = source.poll

            def physical_turn():
                if session.moved:
                    source.applied.update(hp1_level_raw=158, hp1_level_tapered=control.monitor_hw_to_tapered(158))
                return poll()

            session.observer.audio_guard = lambda state: panel_audio.validate_panel(
                state, controls=session, desktop=True)
            source.poll = physical_turn
            session.write = Mock(wraps=source.write)
            status, out, err = await cli(session, port, "hp", "0")
            assert status == 1 and not out and "changed again" in err and "Do not retry" in err
            assert not session.invalid and session.previous["hp1_level_raw"] == 158
            session.write.assert_called_once()
            source.poll = poll
            assert (await cli(session, port, "hp", "-20"))[0] == 0
            assert source.current["hp1_level_raw"] == 152
    asyncio.run(run())


@unprivileged
def test_parked_bench_controls():
    async def run():
        async with running(runtime=True, bench=True) as (session, source, port):
            assert session.options == tuple(k for k in control.OPERATIONS
                                            if not k.startswith(("mic", "link", "phantom")))
            for ch in ("1", "2"):
                assert "pad" + ch not in session.options
                assert control.Change("pad" + ch, 1, 0, 0).expected(source.current) is None
                bad = await cli(session, port, "--socket", session.path, ch,
                                "pad", "on", verb="input")
                assert bad[0] == 1, bad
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
def test_desktop_line_controls_need_live_permission_and_physical_limits():
    async def run():
        async with running(runtime=True) as (session, source, port):
            marker = session.path.parent / control.LINE_PERMISSION
            session.line_permission = marker
            source.line_ceiling = (39, 39)
            source.applied = dict(source.current, hp1_level_raw=0,
                                  hp1_level_tapered=control.monitor_hw_to_tapered(0))
            await wait(lambda: session.previous["hp1_level_raw"] == 0)
            assert "gain1" not in session.options
            stale = session.nonce
            marker.touch()
            await wait(lambda: "gain1" in session.options)
            assert set(session.options) == {"mute", "direct1", "direct2", "line1max39",
                                            "line2max39", *control.LINE_CONTROLS}
            for attempt in (f"{stale} phase1 1", f"{session.nonce} line1max39 1",
                            f"{session.nonce} gain1 40"):
                line = f"{attempt}\n".encode()
                assert await request(session.path, line) == b"declined " + line
            for ch, toggle in (("1", "on"), ("2", "off")):
                for action, target in (("gain", "38"), ("gain", "39"),
                                       ("hpf", toggle), ("phase", toggle)):
                    result = await cli(session, port, "--socket", session.path, ch,
                                       action, target, verb="input")
                    assert not result[0], result
                assert (await cli(session, port, "--socket", session.path, ch,
                                  "gain", "40", verb="input"))[0] == 1
                p = f"preamp_{int(ch)-1}_"
                assert source.current[p+"gain"] == 39
                assert source.current[p+"phase"] == source.current[p+"lowcut"] == (ch == "1")
            for args, verb in ((("mute", "off"), "monitor"), (("mute", "on"), "monitor"),
                               (("--socket", session.path, "1", "direct", "on"), "input"),
                               (("--socket", session.path, "1", "direct", "off"), "input")):
                result = await cli(session, port, *args, verb=verb)
                assert result[0] == 0, result
                assert ("gain1" in session.options) == (args == ("mute", "on") or
                                                       args[-2:] == ("direct", "off"))
            line = f"{session.nonce} gain2 38\n".encode()
            marker.unlink()
            assert await request(session.path, line) == b"declined " + line
            await wait(lambda: "gain2" not in session.options)
            assert source.current["preamp_1_gain"] == 39 and not session.invalid
            assert source.state == (0, True) and source.direct == "off"
    asyncio.run(run())


def test_desktop_line_grants_withdraw_together():
    values = dict(Panel().poll()[0], hp1_level_raw=0, monitor_level_raw=0,
                  monitor_mute=True, preamp_0_gain=10)
    def options(limits, **overrides):
        return control.capabilities(dict(values, **overrides), False, line_ceiling=limits)
    assert "gain1" not in options((10, 39)) and "gain2" in options((10, 39))
    for limits in (None, (10,), (10, 38), (11, 48)):
        assert not set(options(limits)).intersection(control.LINE_CONTROLS)
    for changes in (dict(monitor_mute=False), dict(monitor_level_raw=1), dict(hp1_level_raw=1),
                    dict(preamp_0_micline=False), dict(preamp_1_link=True), dict(preamp_0_48v=True),
                    dict(direct_monitor="input2"), dict(monitor_dim=True), dict(monitor_mono=True),
                    dict(front_panel_focus="unknown"), dict(preamp_0_hiz=True)):
        assert not set(options((40, 39), **changes)).intersection(control.LINE_CONTROLS)


@pytest.mark.parametrize("focus,selected", [
    ("monitor", 0), ("headphone", 1), ("unset", 0), ("unset", 1),
])
def test_desktop_controls_at_each_encoder_selection(focus, selected):
    parked = dict(Panel().poll()[0], monitor_level_raw=0, monitor_mute=True,
                  front_panel_focus=focus, front_panel_input=selected, hp1_level_raw=0)

    def options(**changes):
        return set(control.capabilities(dict(parked, **changes), False, resume=136,
                                        hp_ceiling=44, line_ceiling=(39, 39)))

    assert options() == {"mute", "direct1", "direct2", "hp", "hpmax12", "line1max39",
                         "line2max39", *control.LINE_CONTROLS}
    assert options(hp1_level_raw=42) == {"mute", "hp", "hpmax44"}
    for route, clear in (("input1", {"direct1"}), ("input2", {"direct2"}),
                         ("on", {"direct1", "direct2"})):
        assert options(hp1_level_raw=42, direct_monitor=route) == {"mute", *clear}
        assert options(hp1_level_raw=42, direct_monitor=route, monitor_dim=True) == set()
    live = dict(monitor_mute=False, monitor_level_raw=126, hp1_level_raw=39)
    assert options(**live) == {"level", "mute", "dim", "mono", "hp", "hpmax44"}
    assert options(**live, monitor_dim=True) == {"level", "mute", "dim"}
    assert options(**live, direct_monitor="input2") == {"level", "mute"}
    if focus != "monitor":
        assert not control.capabilities(parked, True, bench_inputs=True)
    for invalid in ("unknown", "unset"):
        assert not options(front_panel_focus=invalid, front_panel_input=2)
    for invalid in (None, True, 1.0, -1):
        assert not options(front_panel_focus="unset", front_panel_input=invalid)


@unprivileged
def test_focus_change_revokes_old_grant_and_preserves_send_cleanup():
    async def run():
        async with running(runtime=True) as (session, source, port):
            assert (await cli(session, port, "hp", "-96"))[0] == 0
            stale = f"{session.nonce} direct1 1\n".encode()
            source.applied.update(front_panel_focus="unset", front_panel_input=1)
            await wait(lambda: session.previous == source.applied)
            assert await request(session.path, stale) == b"declined " + stale
            args = ("--socket", session.path, "1", "direct")
            assert (await cli(session, port, *args, "on", verb="input"))[0] == 0
            source.applied.update(front_panel_focus="headphone", hp1_level_raw=10,
                                  hp1_level_tapered=control.monitor_hw_to_tapered(10))
            await wait(lambda: session.options == ("mute", "direct1"))
            line = f"{session.nonce} direct2 1\n".encode()
            assert await request(session.path, line) == b"declined " + line
            assert (await cli(session, port, *args, "off", verb="input"))[0] == 0
            assert source.direct == "off" and not session.invalid
    asyncio.run(run())


@unprivileged
def test_headphone_ceiling_is_a_grant_and_never_a_command():
    async def run():
        async with running(runtime=True) as (session, source, port):
            source.applied = dict(source.current, front_panel_focus="headphone")
            await wait(lambda: session.previous["front_panel_focus"] == "headphone")
            assert session.options == ("mute", "hp")
            first = session.nonce
            source.hp_ceiling = 60
            await wait(lambda: session.options == ("mute", "hp", "hpmax56"))
            assert session.nonce != first
            for attempt in (f"{first} hp 52", f"{session.nonce} hpmax56 1",
                            f"{session.nonce} hp 57"):
                line = f"{attempt}\n".encode()
                assert await request(session.path, line) == b"declined " + line
            assert source.current["hp1_level_raw"] == 44
            assert (await cli(session, port, "hp", "-68"))[0] == 0
            assert source.current["hp1_level_raw"] == 56
            assert session.options == ("mute", "hp", "hpmax60")
            assert (await cli(session, port, "hp", "-65"))[0] == 1
            assert (await cli(session, port, "hp", "-66"))[0] == 0
            assert source.current["hp1_level_raw"] == 60 and session.options == ("mute", "hp")
            assert (await cli(session, port, "hp", "-96"))[0] == 0
            assert source.current["hp1_level_raw"] == 0
            assert session.options == ("mute", "direct1", "direct2", "hp", "hpmax12")
            source.hp_ceiling = 0
            await wait(lambda: session.options == ("mute", "direct1", "direct2"))
            assert source.state == (0, True) and not session.invalid
    asyncio.run(run())


@unprivileged
def test_headphone_cli_during_stereo_playback():
    async def run():
        async with running(runtime=True) as (session, source, port):
            source.state = (136, False)
            source.applied = dict(source.current, front_panel_focus="headphone",
                                  monitor_level_raw=136, monitor_mute=False,
                                  monitor_level_tapered=control.monitor_hw_to_tapered(136))
            await wait(lambda: session.previous == source.applied)
            assert session.options == ("level", "mute")  # No unmute at zero yet.
            source.applied = None
            source.state = (0, False)
            await wait(lambda: session.unmuted_at_zero)
            source.state = (136, False)
            await wait(lambda: session.resume == 136)
            source.applied = dict(source.current, front_panel_focus="headphone")
            source.hp_ceiling = 44
            await wait(lambda: session.previous == source.applied)
            assert session.options == ("level", "mute", "hp", "dim", "mono")
            before = source.current.copy()
            assert (await cli(session, port, "hp", "-80"))[0] == 0
            assert session.options == ("level", "mute", "hp", "hpmax44", "dim", "mono")
            assert source.current == dict(before, hp1_level_raw=32,
                                          hp1_level_tapered=control.monitor_hw_to_tapered(32))
            # MON mute hides the HP grant at nonzero MON. Reopening MON
            # permits a fresh bounded restore, never the older offer.
            stale = f"{session.nonce} hp 44\n".encode()
            assert (await cli(session, port, "mute", "on"))[0] == 0
            assert "hp" not in session.options
            assert (await cli(session, port, "hp", "-74"))[0] == 1
            assert source.current["hp1_level_raw"] == 32
            assert (await cli(session, port, "mute", "off"))[0] == 0
            assert "hpmax44" in session.options
            assert await request(session.path, stale) == b"declined " + stale
            assert (await cli(session, port, "hp", "-73.5"))[0] == 1
            assert (await cli(session, port, "hp", "-74"))[0] == 0
            assert source.current == before and not session.invalid
    asyncio.run(run())


def test_headphone_modes_and_input_grants():
    state = Panel().poll()[0]
    state.update(monitor_level_raw=0, monitor_mute=True, hp1_level_raw=0)
    assert "micline1" not in control.capabilities(state, True)
    bench = control.capabilities(state, True, bench_inputs=True)
    assert {"micline1", "micline2", "hp", "hpmax12"} <= set(bench)
    assert not set(("link", "micpad1", "micpad2")) & set(bench)
    for fields in ({"hp1_level_raw": 1}, {"preamp_1_gain": 0},
                   {"direct_monitor": "input2"}, {"monitor_dim": True},
                   {"preamp_0_48v": True}, {"preamp_1_48v": True}, {"preamp_0_hiz": True},
                   {"monitor_mute": False}, {"front_panel_focus": "headphone"}):
        opts = control.capabilities(dict(state, **fields), True, bench_inputs=True)
        assert not any(key.startswith(("mic", "link")) for key in opts)
    for desktop in (True, False):
        parked = dict(state, front_panel_focus="headphone" if desktop else "monitor")
        for fields in ({"monitor_level_raw": 1}, {"direct_monitor": "input1"},
                       {"monitor_mono": True}, {"front_panel_focus": "unset", "front_panel_input": 2}):
            assert "hp" not in control.capabilities(dict(parked, **fields), not desktop, 0, 120)
        for raw in (0, 1, 12, 135, 136, 137):
            playing = dict(parked, monitor_mute=False, monitor_level_raw=raw)
            assert ("hp" in control.capabilities(playing, not desktop, raw, 120)) == (
                    0 < raw <= 136 if desktop else raw == 136)
            if desktop:
                assert "hp" not in control.capabilities(playing, False, max(0, raw - 1), 120)
                for fields in ({"monitor_dim": True}, {"monitor_mono": True},
                               {"direct_monitor": "input2"}, {"preamp_0_48v": True}):
                    assert "hp" not in control.capabilities(dict(playing, **fields), False, raw, 120)
    assert control.Change("hp", 12, 0, 0).expected(state) is None
    assert control.Change("hp", 13, 0, 0, 20).expected(state) is None
    assert control.Change("hp", 12, 0, 0, 12).expected(state)["hp1_level_raw"] == 12


@pytest.mark.parametrize("channel", [1, 2])
def test_mic_gain_only_for_parked_attended_single_mic(channel):
    i = channel - 1
    state = dict(Panel().poll()[0], monitor_level_raw=0, monitor_mute=True, hp1_level_raw=0)
    state[f"preamp_{i}_micline"] = False
    assert not control.capabilities(state, True)
    assert not control.capabilities(state, False, bench_inputs=True, line_ceiling=(39, 39))
    for changes in ({"monitor_mute": False}, {"monitor_level_raw": 1}, {"hp1_level_raw": 1},
                    {"direct_monitor": "input2"}, {"monitor_dim": True}, {"monitor_mono": True},
                    {"preamp_0_48v": True}, {"preamp_1_48v": True}, {"preamp_0_hiz": True},
                    {"preamp_0_link": True}, {"preamp_1_link": True}, {"front_panel_focus": "headphone"},
                    {"preamp_0_gain": 0}, {"preamp_1_gain": 48}, {f"preamp_{1-i}_micline": False}):
        assert not control.capabilities(dict(state, **changes), True, bench_inputs=True)


@unprivileged
def test_bench_mic_pad_link_and_restore():
    async def run():
        async with running(runtime=True, bench=True, bench_inputs=True) as (session, source, port):
            def guard(state):
                panel_audio.validate_panel(state, h5=True, controls=session)

            async def change(ch, key, value):
                result = await cli(session, port, "--socket", session.path, ch,
                                   key, value, verb="input")
                assert result[0] == 0, result
                assert not session.invalid
                guard(source.current)

            session.observer.audio_guard = guard
            assert "micline1" not in session.options
            assert (await cli(session, port, "hp", "-96"))[0] == 0
            original = source.current.copy()
            with pytest.raises(ValueError, match="source"):
                guard(dict(original, preamp_0_micline=False))
            for ch in ("1", "2"):
                await change(ch, "source", "mic")
                assert session.options == ("micline" + ch, "micpad" + ch, "gain" + ch)
                for bad in (f"gain{3-int(ch)} 38", f"gain{ch} 37", f"hpf{ch} 1"):
                    line = f"{session.nonce} {bad}\n".encode()
                    assert await request(session.path, line) == b"declined " + line
                for kwargs in ({"initial": True, "h5": True}, {"h5": False}):
                    with pytest.raises(ValueError, match="LINE"):
                        panel_audio.validate_panel(source.current, controls=session, **kwargs)
                with pytest.raises(ValueError, match="phantom"):
                    guard(dict(source.current, preamp_1_48v=True))
                await change(ch, "pad", "on")
                assert source.current[f"preamp_{int(ch)-1}_pad"]
                await change(ch, "gain", "38")
                assert source.current[f"preamp_{int(ch)-1}_gain"] == 38
                await change(ch, "gain", "39")
                await change(ch, "pad", "off")
                await change(ch, "source", "line")
                assert source.current == original
            # Mismatched switches never become a reason to gang settings.
            await change("2", "hpf", "off")
            assert "link" not in session.options
            await change("2", "phase", "off")
            assert "link" in session.options
            before = source.current.copy()
            await change("1", "link", "on")
            assert source.current == dict(before, preamp_0_link=True, preamp_1_link=True)
            assert session.options == ("link",)
            with pytest.raises(ValueError, match="link"):
                guard(dict(source.current, preamp_1_link=False))
            await change("2", "link", "off")
            assert source.current == before
    asyncio.run(run())


@pytest.mark.parametrize("owner,path", [("terminal", None), ("desktop", "/test"), ("h5", None)])
def test_relay_opt_in_requires_h5_and_control_socket(owner, path):
    with pytest.raises(ValueError, match="attended"):
        asyncio.run(panel_audio.run(None, 0, owner=owner, monitor_socket=path, bench_inputs=True))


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


def test_physical_unmute_between_desktop_polls():
    source = Panel()
    observer = SimpleNamespace(source=source, _push_to_clients=Mock())
    session = control.PanelControls(observer, None)
    source.unmuted_at_zero = True
    source.state = (136, False)
    session.sample(source.poll()[0])
    assert not session.unmuted_at_zero  # No control owner yet.
    bench = control.PanelControls(observer, None, bench=True)
    bench.activate(Mock())
    bench.sample(source.poll()[0])
    assert not bench.unmuted_at_zero and bench.resume == 0
    session.activate(Mock())
    source.unmuted_at_zero = False
    session.sample(source.poll()[0])
    assert session.options == ("level", "mute")
    old = session.nonce

    # The knob turned down to zero, unmuted and returned to the
    # original level entirely between two observations.
    source.unmuted_at_zero = True
    session.sample(source.poll()[0])
    assert session.resume == 136 and session.nonce != old
    assert session.options == ("level", "mute", "hp", "dim", "mono")
    session.sample(dict(source.poll()[0], front_panel_focus="headphone"))
    assert session.options == ("level", "mute", "hp", "dim", "mono")  # Lower HP only.
    source.state = (136, True)
    session.sample(source.poll()[0])
    assert "mute" in session.options
    session.write.assert_not_called()


@pytest.mark.parametrize("field", ["monitor_mute", "monitor_dim", "monitor_mono"])
def test_driver_unmute_latch_does_not_supply_a_level(field):
    source = Panel()
    source.unmuted_at_zero = True
    source.state = (136, False)
    observer = SimpleNamespace(source=source, _push_to_clients=Mock())
    session = control.PanelControls(observer, None)
    session.activate(Mock())
    session.sample(dict(source.poll()[0], **{field: True}))
    assert session.resume == 0
    assert not {"dim", "mono"}.intersection(session.options)
    if field == "monitor_mute":
        assert "mute" not in session.options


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


def test_hidden_panel_change_revokes_mic_pad_offer(tmp_path, monkeypatch, caplog):
    source = Panel()
    source.generation_floor = 1
    observer = SimpleNamespace(source=source, _push_to_clients=Mock(), closing=False,
                               profile=SimpleNamespace(inputs=()))
    session = control.PanelControls(observer, tmp_path / "monitor.sock", desktop=True, desktop3=True)
    session.mic_controls = True
    session.server = Mock()
    permission = tmp_path / "line-controls"
    permission.touch()
    session.activate(Mock(side_effect=OSError(errno.ESTALE, "stale")), line_permission=permission)
    monkeypatch.setattr(control, "_peer_uid", lambda writer: control.os.getuid())

    def sample():
        observer.last_panel = dict(source.poll()[0], preamp_0_micline=False,
                                   preamp_0_gain=21, preamp_0_pad=True)
        session.sample(observer.last_panel)

    async def declined(nonce):
        line = f"{nonce} micpad1 0\n".encode()
        reader = asyncio.StreamReader()
        reader.feed_data(line)
        reader.feed_eof()
        writer = Mock(drain=AsyncMock())
        await session._accept(reader, writer)
        writer.write.assert_called_once_with(b"declined " + line)
        assert nonce not in caplog.text

    sample()
    first = session.nonce
    assert first and "micpad1" in session.options
    sample()
    assert session.nonce == first and session.generation == 1
    # A change and reversal between polls leaves every decoded value intact.
    source.generation_floor = 2
    sample()
    second = session.nonce
    assert second and second != first and session.generation == 3
    asyncio.run(declined(first))
    session.write.assert_not_called()
    assert "offer 3 current=False busy=False live=True available=True" in caplog.text

    queued = control.Change("micpad1", 0, 3, 1, desktop3=True, mic=True)
    assert session.permitted(queued)
    # A new floor may also arrive without a fresh readback. Even a worker
    # that already has the command must recheck before entering ALSA.
    source.generation_floor = 4
    assert not session.permitted(queued)
    asyncio.run(declined(second))
    assert "available=False" in caplog.text and "readback=3 floor=4" in caplog.text
    assert not session.nonce
    session.write.assert_not_called()
    source.generation_floor = 5
    sample()
    assert not session.nonce and not session.options
    sample()
    assert session.nonce and session.nonce != second and session.generation == 5
    asyncio.run(declined(session.nonce))
    assert "dispatch ESTALE" in caplog.text and "operation=micpad1" in caplog.text
    assert not session.invalid
    session.write.assert_called_once()


def test_pending_generation_preserves_confirmed_bench_input():
    source = Panel()
    source.generation_floor = 2
    observer = SimpleNamespace(source=source, _push_to_clients=Mock())
    session = control.PanelControls(observer, None, bench=True, bench_inputs=True)
    session.activate(Mock())
    values = dict(source.poll()[0], monitor_level_raw=0, monitor_mute=True,
                  hp1_level_raw=0, preamp_0_micline=False)
    session.confirmed_inputs = control.connections(values)
    session.sample(values)
    assert not session.nonce
    panel_audio.validate_panel(values, h5=True, controls=session)
    with pytest.raises(ValueError, match="input source"):
        panel_audio.validate_panel(dict(values, preamp_0_micline=True), h5=True, controls=session)


def test_shutdown_withholds_send_clear_until_current_generation(tmp_path):
    source = Panel()
    observer = SimpleNamespace(source=source, _push_to_clients=Mock(), profile=SimpleNamespace(inputs=()))
    session = control.PanelControls(observer, tmp_path / "monitor.sock", desktop=True, desktop3=True)
    permission = tmp_path / "line-controls"
    permission.touch()
    session.activate(Mock(), line_permission=permission)
    session.route = source.direct = "on"
    session.sample(source.poll()[0])
    assert session.nonce and "gain1" in session.options
    permission.rename(tmp_path / "controls-closing")
    source.generation_floor = 3
    session.sample(source.poll()[0])
    # Idle acknowledges withdrawal. The owner separately waits for a
    # fresh direct-off grant before attempting to clear either send.
    assert (tmp_path / "controls-idle").is_file() and not session.nonce
    observer._push_to_clients.assert_called_with(session.property_path, "")
    session.sample(source.poll()[0])
    assert session.generation == 3 and session.nonce and session.options == ("direct1", "direct2")
    assert session.permitted(control.Change("direct1", 0, 3, 1, desktop3=True))
    assert not session.permitted(control.Change("direct1", 0, 2, 1, desktop3=True))
    session.write.assert_not_called()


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
        codes = [*range(1, 10), *range(12, 23), 8, 9]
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
@pytest.mark.parametrize("owner,managed,name", [
    ("desktop", False, "monitor.sock"), ("h5", False, "monitor.sock"),
    ("desktop", True, "monitor.sock"), ("desktop", True, "m-123456789abc.sock"),
])
def test_stereo_lifetime(tmp_path, monkeypatch, owner, managed, name):
    from contextlib import contextmanager
    import time
    from ua_mixer_daemon import PanelObserver

    source = Panel()
    source.state = (0, True)
    source.last = time.monotonic()
    observer = PanelObserver(source, 0, tmp_path)
    runtime = tmp_path / "user"
    runtime.mkdir(mode=0o700)
    path = runtime / "open-apollo" / name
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
        if managed:
            await wait(lambda: observer.monitor.previous is not None)
            assert not observer.monitor.options and not observer.monitor.nonce
            (folder / control.LINE_PERMISSION).touch()
        await wait(lambda: observer.monitor.nonce)
        assert "hp" in observer.monitor.options
        meta = observer.state.get_prop_dict(observer.monitor.property_path)
        if managed and name != "monitor.sock":
            assert meta["panel_socket"] == name
        else:
            assert "panel_socket" not in meta
        marker = folder / control.LINE_PERMISSION if owner == "desktop" else None
        assert observer.monitor.line_permission == marker
        if marker:
            source.line_ceiling = (39, 39)
            marker.touch()
            edit = control.Change("gain1", 38, source.generation, 1)
            assert observer.monitor.line_allowed(edit)
            marker.unlink()
            with pytest.raises(OSError) as exc:
                observer.monitor.write(edit)
            assert exc.value.errno == errno.ESTALE and not source.applied
            if managed:
                with pytest.raises(OSError) as exc:
                    observer.monitor.write(control.Change("mute", 0, source.generation, 1))
                assert exc.value.errno == errno.ESTALE and not source.applied
                marker.touch()
        port = observer.server.sockets[0].getsockname()[1]
        if marker:
            assert (await cli(observer.monitor, port, "hp", "-96"))[0] == 0
        args = ("1", "direct", "on")
        result = await cli(observer.monitor, port, *args, verb="input")
        assert result[0] == 0, result
        assert source.direct == "input1"
        check()
        if managed:
            previous = observer.monitor.nonce
            marker.rename(folder / "controls-closing")
            await wait((folder / "controls-idle").is_file)
            assert observer.monitor.options == ("direct1",)
            assert observer.monitor.nonce != previous
            assert not observer.monitor.permitted(control.Change("direct1", 1, source.generation, 1))
            assert not observer.monitor.permitted(control.Change("mute", 0, source.generation, 1))
        result = await cli(observer.monitor, port, "1", "direct", "off", verb="input")
        assert result[0] == 0, result
        if managed:
            assert not observer.monitor.nonce and source.direct == "off"
        check()
        events.append("shutdown")

    monkeypatch.setattr(panel_alsa, "control", lease)
    monkeypatch.setattr(panel_audio, "serve", serve)
    source.last = time.monotonic()
    asyncio.run(panel_audio.run(observer, 3, owner=owner, monitor_socket=path, desktop_controls=managed))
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
