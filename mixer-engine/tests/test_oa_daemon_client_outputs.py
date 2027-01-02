"""Twin MkII output requests using a synthetic observer and local socket peer."""

import asyncio
import json
import os
import sys
import time

import pytest

from test_oa_daemon_client import TOOL, observer


MON = "/devices/0/outputs/4"
HP = "/devices/0/outputs/5"
ROUTES = ("off", "input1", "input2", "both")


@pytest.mark.parametrize("console", [None, "direct"], ids=["cli", "both-layouts"])
def test_direct_monitoring_with_live_fake_observer(observer, tmp_path, console):
    round_trip(observer, tmp_path, console, direct=True)


@pytest.mark.parametrize("console", [
    pytest.param(None, id="cli-engine"),
    pytest.param("panel", id="console-engine"),
    pytest.param("artwork", id="artwork-engine"),
    pytest.param("headphones", id="headphones-both-layouts"),
    pytest.param("override", id="manual-engine"),
    pytest.param("gains", id="gains-both-layouts"),
    pytest.param("relays", id="relays-both-layouts"),
    pytest.param("link", id="link-both-layouts"),
    pytest.param("defaults", id="defaults-both-layouts"),
])
def test_output_round_trip_with_live_fake_observer(observer, tmp_path, console):
    round_trip(observer, tmp_path, console)


def round_trip(observer, tmp_path, console, *, direct=False):
    from panel_outputs import PanelOutputs
    from hardware import monitor_hw_to_tapered

    if os.getuid() == 0:
        pytest.skip("local outputs require an unprivileged user")
    binary = os.getenv("OA_TEST_PANEL_LOCAL")
    if console and not binary:
        pytest.skip("set OA_TEST_PANEL_LOCAL to the matching Console binary")
    source = observer.source
    source.link_eligible = None
    source.relay_mask = 0
    values, meters = source.sample
    values.update(preamp_0_48v=False, preamp_1_48v=False, preamp_0_link=False, preamp_1_link=False)
    if console == "gains":
        source.gain_mask = 3
        values.update(front_panel_focus="monitor",
                      preamp_0_micline=False, preamp_0_gain=38, preamp_0_gain_raw=29,
                      preamp_1_micline=True, preamp_1_gain=0, preamp_1_gain_raw=0)
    if direct or console in ("relays", "link"):
        source.gain_mask = source.relay_mask = 3
        values.update(front_panel_focus="unset", front_panel_input=1,
                      monitor_mute=True, monitor_mono=False, monitor_dim=False,
                      preamp_0_micline=True, preamp_0_pad=False, preamp_0_gain=47, preamp_0_gain_raw=38,
                      preamp_1_micline=True, preamp_1_pad=False, preamp_1_gain=37, preamp_1_gain_raw=28)
    if direct or console == "link":
        values.update(preamp_0_gain=37, preamp_0_gain_raw=28, preamp_0_lowcut=False, preamp_1_lowcut=False,
                      preamp_0_phase=False, preamp_1_phase=False)
        source.link_eligible = True
    if direct:
        source.send_revision = 1
        source.send_eligible = True
        requests = []
        dispatch = observer._dispatch_cmd

        def record(client, cmd):
            if cmd.verb in ("set", "post") and cmd.path != "/Sleep":
                requests.append((cmd.verb, cmd.path, cmd.value))
            return dispatch(client, cmd)

        observer._dispatch_cmd = record
    if console in ("artwork", "headphones"):
        values.update(monitor_level_raw=32, monitor_level_tapered=monitor_hw_to_tapered(32))
    if console == "override":
        values.update(monitor_level_raw=4, monitor_level_tapered=monitor_hw_to_tapered(4))
    source.generation = 0
    source.outputs_since = source.manual_generation = 1
    writes = []
    path = tmp_path / "out.sock"
    sampled = asyncio.Event()
    hp_withdrawn = asyncio.Event()
    actions = [("hp", "-72.5", HP + "/CRMonitorLevel", -72.5, (5, 47))]
    if not console:
        actions += [
            ("level", "-94", MON + "/CRMonitorLevel", -94.0, (1, 4)),
            ("mute", "on", MON + "/Mute", True, (2, 1)),
            ("dim", "on", MON + "/DimOn", True, (6, 1)),
            ("mono", "off", MON + "/MixToMono", False, (7, 0)),
        ]

    def poll():
        source.generation += 1
        source.sample_ns = time.clock_gettime_ns(time.CLOCK_BOOTTIME)
        sampled.set()
        return values, meters

    source.poll = poll

    async def run_client(*cmd, env=None, observe_hp=False):
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env)
        try:
            if observe_hp:
                while line := await proc.stdout.readline():
                    if line == b"hp-withdrawn\n":
                        hp_withdrawn.set()
                        break
            out, err = await proc.communicate()
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        assert proc.returncode == 0, (out.decode(), err.decode())
        return out

    async def check():
        loop = asyncio.get_running_loop()

        async def finish_write(operation, target):
            # Keep one old sample in flight during the write. A successful
            # ALSA return already implies the device has seen the target.
            sampled.clear()
            await sampled.wait()
            if console == "headphones" and operation == 5 and target == 42:
                # The held drag must end on withdrawal, while the level
                # still has its previous value. Do not race a timer here.
                await hp_withdrawn.wait()
            if operation in (3, 4):
                mask = ROUTES.index(values["direct_monitor"])
                bit = 1 << (operation - 3)
                assert bool(mask & bit) != bool(target)
                values["direct_monitor"] = ROUTES[mask ^ bit]
                source.send_revision += 2
                source.relay_mask = observer.profile.possible_relays(values)
                source.link_eligible = observer.profile.possible_link(values)
                source.outputs_since = source.generation + 1
                return
            field = {1: "monitor_level_raw", 2: "monitor_mute", 5: "hp1_level_raw",
                     6: "monitor_dim", 7: "monitor_mono",
                     8: "preamp_0_gain", 9: "preamp_1_gain",
                     12: "preamp_0_lowcut", 13: "preamp_1_lowcut",
                     14: "preamp_0_phase", 15: "preamp_1_phase",
                     16: "preamp_0_micline", 17: "preamp_1_micline",
                     18: "preamp_0_pad", 19: "preamp_1_pad", 20: "preamp_0_link"}[operation]
            values[field] = target if operation in (1, 5, 8, 9) else bool(target)
            if operation == 20:
                values["preamp_1_link"] = bool(target)
                # Both bits can arrive before the operation completes.
                # Force that interval across the ordinary mixer's 100 ms
                # metadata refresh without letting a new grant escape.
                source.outputs_since = source.gain_mask = source.relay_mask = 0
                source.link_eligible = False
                for _ in range(4):
                    sampled.clear()
                    await sampled.wait()
                source.link_eligible = True
                source.gain_mask = 0 if target else 3
            if operation in (8, 9):
                values[field + "_raw"] = target - 9
            if operation == 1:
                if console == "override":
                    # The physical knob moves after the driver's confirmation
                    # but before the daemon's next read. It must win.
                    source.manual_generation = source.generation + 1
                    target = values["monitor_level_raw"] = 2
                values["monitor_level_tapered"] = monitor_hw_to_tapered(target)
            if console in ("relays", "link"):
                source.relay_mask = observer.profile.possible_relays(values)
            source.outputs_since = source.generation + 1

        def write(operation, target, generation, deadline):
            if operation == 23 and direct:
                return target != 0 and target == ROUTES.index(values["direct_monitor"])
            writes.append((operation, target, generation, deadline))
            asyncio.run_coroutine_threadsafe(finish_write(operation, target), loop).result(timeout=2)
            return True

        preamps = direct or console in ("gains", "relays", "link")
        async with PanelOutputs(observer, path, write, preamps=preamps, direct=direct) as owner:
            service = asyncio.create_task(observer.start())
            try:
                while observer.server is None or not owner.server.is_serving():
                    await asyncio.sleep(.01)
                env = dict(os.environ, XDG_CONFIG_HOME=str(tmp_path / "config"),
                           CONSOLE_RESOURCES=str(TOOL.parent.parent /
                                                 "console-rs/tools/drive/fixtures/panel"))
                if console == "defaults":
                    import pipewire_state
                    from unittest.mock import patch

                    observer.observe_defaults(0)
                    for layout, before, after in (
                        ("panel", "input Apollo OS default output Apollo", "input — OS default output Apollo"),
                        ("console", "input + output Apollo", "output Apollo"),
                    ):
                        script = tmp_path / f"defaults-{layout}.drive"
                        script.write_text(f"await text OS default {before}\n"
                                          f"await text OS default {after}\n"
                                          f"notext OS default {before}\n")
                        # The desktop switches input during the connection.
                        inputs = iter(["apollo_mic_1"])
                        with patch.object(pipewire_state, "local_defaults", lambda card: {
                            "DefaultSink": "apollo_monitor", "DefaultSource": next(inputs, "")}):
                            await run_client(binary, "--engine-socket", path, "--layout", layout,
                                             "--drive", script, env=env)
                    return
                if direct:
                    await exercise_direct(run_client, binary if console else None, path, env)
                    return
                cli = ["--engine-socket", path, "panel", "--set-output"]
                for key, setting, prop, value, _ in actions:
                    out = await run_client(sys.executable, "-B", TOOL, *cli, key, setting, "--json")
                    assert json.loads(out) == {
                        "device": "0", "result": "confirmed", "snapshot": {prop + "/value": value},
                    }
                if not console:
                    return
                if console == "headphones":
                    await exercise_headphones(run_client, binary, path, env)
                    return
                layout = "console" if console == "artwork" else "panel"
                if console == "link":
                    out = await run_client(sys.executable, "-B", TOOL, "--engine-socket", path,
                                           "panel", "--set-preamp", "1", "link", "on", "--json")
                    assert json.loads(out) == {
                        "device": "0", "result": "confirmed",
                        "snapshot": {f"/devices/0/inputs/{i}/Stereo/value": True for i in [0, 1]},
                    }
                    for layout, sequence in [
                        ("panel", """await hits panel:Link(0) 1
await hits panel:Gain(0) 0
await hits panel:Gain(1) 0
click panel:Link(0)
await controls ready
text Mixer controls
await hits panel:Gain(1) 1
"""),
                        ("console", """await hits panel:Gain(0) 1
rclick /devices/0/inputs/1:Name
menu Link
await controls ready
text Mixer controls
await hits panel:Gain(0) 0
rclick /devices/0/inputs/0:Name
menu Link
await controls ready
text Mixer controls
await hits panel:Gain(1) 1
"""),
                    ]:
                        script = tmp_path / f"link-{layout}.drive"
                        script.write_text(sequence)
                        out = await run_client(binary, "--engine-socket", path, "--writes",
                                               "--layout", layout, "--drive", script, env=env)
                        if layout == "panel":
                            # The two buttons have distinct rectangles but share one action.
                            assert len({line for line in out.splitlines() if line.startswith(b"hit panel:Link(0) [")}) == 2
                    return
                if console == "relays":
                    async def preamp(lane, key, value, prop, measured):
                        out = await run_client(sys.executable, "-B", TOOL, "--engine-socket", path,
                                               "panel", "--set-preamp", str(lane), key, value, "--json")
                        reading = f"/devices/0/inputs/{lane - 1}/{prop}/value"
                        assert json.loads(out) == {
                            "device": "0", "result": "confirmed", "snapshot": {reading: measured},
                        }

                    await preamp(1, "source", "mic", "IOType", "Mic")
                    await preamp(1, "pad", "on", "preamps/0/Pad", True)
                    for layout, sequence in [
                        ("panel", """await hits panel:MicPad(0) 1
await hits panel:MicPad(1) 0
click panel:MicPad(0)
await controls ready
text Mixer controls
click panel:MicLine(0)
await controls ready
text Mixer controls
await hits panel:MicPad(0) 0
click panel:MicLine(1)
await controls ready
text Mixer controls
await hits panel:MicPad(1) 1
"""),
                        ("console", """await hits panel:MicPad(1) 1
click panel:MicPad(1)
await controls ready
text Mixer controls
rclick /devices/0/inputs/1:PreampPlate
menu LINE
await controls ready
text Mixer controls
await hits panel:MicPad(1) 0
click /devices/0/inputs/0:Preamp("input_source")
click panel:MicLine(0)
await controls ready
text Mixer controls
await hits panel:MicPad(0) 1
"""),
                    ]:
                        script = tmp_path / f"relays-{layout}.drive"
                        script.write_text(sequence)
                        await run_client(binary, "--engine-socket", path, "--writes",
                                         "--layout", layout, "--drive", script, env=env)
                    return
                if console == "gains":
                    out = await run_client(sys.executable, "-B", TOOL, "--engine-socket", path,
                                           "panel", "--set-gain", "1", "37", "--json")
                    assert json.loads(out) == {
                        "device": "0", "result": "confirmed",
                        "snapshot": {"/devices/0/inputs/0/preamps/0/Gain/value": 37.0},
                    }
                    for lane, field, enabled in ((2, "LowCut", False), (1, "Phase", True)):
                        out = await run_client(sys.executable, "-B", TOOL, "--engine-socket", path,
                                               "panel", "--set-preamp", str(lane), field.lower(),
                                               "on" if enabled else "off", "--json")
                        reading = f"/devices/0/inputs/{lane - 1}/preamps/0/{field}/value"
                        assert json.loads(out) == {
                            "device": "0", "result": "confirmed", "snapshot": {reading: enabled},
                        }
                    # The next presenter starts on the previous one's last
                    # measured result. A downward step at zero must do nothing.
                    for layout, before, line in (("panel", 37, 10), ("console", 36, 11)):
                        script = tmp_path / f"gain-{layout}.drive"
                        script.write_text(f"""await hits panel:Gain(0) 1
await hits panel:Gain(1) 1
await text {before} dB
wheel panel:Gain(1) -1
await controls ready
wheel panel:Gain(1) 1
await controls ready
await text {line} dB
drag panel:Gain(0) 0 5 1
await controls ready
await text {before - 1} dB
await hits panel:LowCut(1) 1
click panel:LowCut(1)
await controls ready
await hits panel:Phase(0) 1
click panel:Phase(0)
await controls ready
""")
                        if layout == "console":
                            with script.open("a") as drive:
                                drive.write("""rclick /devices/0/inputs/0:PreampPlate
menu Phase
await controls ready
rclick /devices/0/inputs/1:PreampPlate
menu Low Cut
await controls ready
""")
                        await run_client(binary, "--engine-socket", path, "--writes",
                                         "--layout", layout, "--drive", script, env=env)
                    return
                if console == "artwork":
                    script = tmp_path / "artwork.drive"
                    # Check the artwork readout and the measured output while
                    # stationary, then move down by two half-dB steps.
                    script.write_text("""await text -80.0 dB
await hits panel:Level 1
monitor false true -80.0 dB
drag panel:Level 0 0 1
await hits panel:Level 1
monitor false true -80.0 dB
drag panel:Level 0 3 1
await monitor false true -81.0 dB
await hits panel:Mono 1
click panel:Mono
await monitor false false -81.0 dB
await hits panel:Mute 1
click panel:Mute
await monitor true false -81.0 dB
""")
                else:
                    script = tmp_path / "outputs.drive"
                    hits = "\n".join(f"await hits panel:{name} 1" for name in
                                     ("Level", "Headphones(1)", "Dim", "Mute", "Mono"))
                    if console == "override":
                        script.write_text(f"""{hits}
press @700,183
move @700,154
await text -95.0 dB
await controls ready
move @700,147
release
await controls ready
await text -95.0 dB
""")
                    else:
                        # The output profile only grants MON, HP, MUTE, DIM
                        # and MONO. A fresh grant must follow every gesture.
                        script.write_text(f"""{hits}
text -72.5 dB
click @750,321
await controls ready
await text MON UNMUTE
wheel @700,183 1
await controls ready
await text -94.0 dB
press @700,183
move @700,158
await controls ready
await text -86.0 dB
move @700,171
release
await controls ready
await text -90.0 dB
wheel @846,423 -1
await controls ready
await text -74.5 dB
click @530,446
await controls ready
click @720,446
await controls ready
{hits}
click @750,321
await controls ready
await text MON MUTE
""")
                await run_client(binary, "--engine-socket", path, "--writes",
                                 "--layout", layout, "--drive", script, env=env)
            finally:
                service.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await service

    asyncio.run(asyncio.wait_for(check(), 20 if console else 5))
    changes = [(op, target) for op, target, _, _ in writes]
    if direct:
        lane = 0 if console else 1
        cycles = 2 if console else 1
        base = f"/devices/0/inputs/{lane}"
        assert requests == [
            ("set", base + "/InputMonitoring/value", True),
            ("set", base + "/MonitorMute/value", True),
            ("set", base + "/InputMonitoring/value", False),
            ("set", base + "/MonitorMute/value", False),
        ] * cycles
        assert changes == [(3 + lane, 1), (3 + lane, 0)] * cycles
        assert source.send_revision == 1 + 4 * cycles
        assert values["direct_monitor"] == "off"
    elif console == "defaults":
        assert not changes
    elif console == "headphones":
        assert changes == [(5, 47), (5, 48), (5, 47), (5, 46), (5, 42)]
        assert values["monitor_level_raw"] == 32
    elif console == "artwork":
        assert changes == [(5, 47), (1, 30), (7, 0), (2, 1)]
    elif console == "gains":
        assert changes == [(5, 47), (8, 37), (13, 0), (14, 1),
                           (9, 10), (8, 36), (13, 1), (14, 0),
                           (9, 11), (8, 35), (13, 0), (14, 1), (14, 0), (13, 1)]
    elif console == "link":
        assert changes == [(5, 47), (20, 1), (20, 0), (20, 1), (20, 0)]
    elif console == "relays":
        assert changes == [(5, 47), (16, 0), (18, 1),
                           (18, 0), (16, 1), (17, 0),
                           (19, 1), (17, 1), (16, 0)]
        assert values["preamp_1_pad"] is True  # stored and unavailable on LINE
    elif console == "override":
        assert changes[0] == (5, 47)
        assert len(changes) == 2 and changes[1][0] == 1 and changes[1][1] > 4
    elif console:
        assert changes[:3] == [(5, 47), (2, 1), (1, 4)]
        assert changes[-4:] == [(5, 43), (6, 1), (7, 0), (2, 0)]
        # A drag can coalesce intermediate positions but must continue on
        # fresh grants up to the exact goal, then reverse without a jump.
        assert all(op == 1 for op, _ in changes[2:-4])
        levels = [target for _, target in changes[2:-4]]
        peak = levels.index(20)
        assert 1 < peak < len(levels) - 2
        assert levels[-1] == 12
        assert levels[:peak + 1] == sorted(set(levels[:peak + 1]))
        assert levels[peak:] == sorted(set(levels[peak:]), reverse=True)
    else:
        assert changes == [change for _, _, _, _, change in actions]
    assert all(generation > 0 and deadline > 0 for _, _, generation, deadline in writes)
    assert not path.exists()


async def exercise_headphones(run_client, binary, path, env):
    async def drive(layout, sequence, *flags):
        script = path.with_name(f"hp-{layout}.drive")
        script.write_text(sequence)
        await run_client(binary, "--engine-socket", path, "--layout", layout,
                         *flags, "--drive", script, env=env,
                         observe_hp=layout == "console" and "--writes" in flags)

    await drive("console", """await monitor false true -80.0 dB
await text -72.5 dB
hits panel:Headphones(1) 0
""")
    # At 1920x1050 the HP knob centre is (1872, 689). Keep the drag
    # held across the panel's wheel edit. Further motion must be ignored.
    await asyncio.gather(
        drive("console", """await hits panel:Headphones(1) 1
text HP 1 -72.5 dB
press panel:Headphones(1)
move @1872,687
controls pending
hits panel:Headphones(1) 1
move @1872,689
release
controls pending
hits panel:Headphones(1) 0
await controls ready
text HP 1 -72.5 dB
press panel:Headphones(1)
move @1872,691
controls pending
hits panel:Headphones(1) 1
await hits panel:Headphones(1) 0
text HP 1 -73.0 dB
notext HP 1 -75.0 dB
echo hp-withdrawn
await text HP 1 -75.0 dB
await controls ready
move @1872,711
release
await controls ready
text HP 1 -75.0 dB
monitor false true -80.0 dB
""", "--writes"),
        drive("panel", """await text -73.0 dB
await hits panel:Headphones(1) 1
wheel panel:Headphones(1) -1
await controls ready
await text -75.0 dB
monitor false true -80.0 dB
""", "--writes"),
    )


async def exercise_direct(run_client, binary, path, env):
    channel = 1 if binary else 2
    base = f"/devices/0/inputs/{channel - 1}"

    async def edit(key, prop, enabled, effective):
        out = await run_client(sys.executable, "-B", TOOL, "--engine-socket", path, "panel",
                               "--set-preamp", str(channel), key, "on" if enabled else "off", "--json")
        assert json.loads(out) == {
            "device": "0", "result": "confirmed",
            "snapshot": {f"{base}/{prop}/value": enabled, base + "/DirectMonitor/value": effective},
        }

    for layout in (("panel", "console") if binary else (None,)):
        if layout:
            script = path.with_name(f"direct-{layout}.drive")
            if layout == "panel":
                enable = """await hits panel:InputMonitoring(0) 1
click panel:InputMonitoring(0)"""
            else:
                enable = """await hits panel:InputMute(0) 1
rclick /devices/0/inputs/0:Name
menu Input monitoring"""
            script.write_text(f"""{enable}
await controls ready
click panel:InputMute(0)
await controls ready
""")
            await run_client(binary, "--engine-socket", path, "--writes",
                             "--layout", layout, "--drive", script, env=env)
        else:
            await edit("monitoring", "InputMonitoring", True, "on")
            await edit("mute", "MonitorMute", True, "off")
        # A fresh client clears monitoring while muted, then unmutes.
        # Neither intent change should touch the already silent send.
        await edit("monitoring", "InputMonitoring", False, "off")
        await edit("mute", "MonitorMute", False, "off")
