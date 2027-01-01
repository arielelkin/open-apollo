# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the real Console, local supervisor and CLI on a synthetic panel."""
import asyncio
import errno
import json
import os
from pathlib import Path
import sys
import threading
import unittest

from panel_fixture import cli, running
from hardware import monitor_hw_to_tapered
from panel_monitor import DIRECT_STEPS

CONSOLE = os.environ.get("OA_TEST_UACONSOLE")
INPUT_CHOICES = [dict(id="1176-rec", name="1176LN Legacy · REC"),
                 dict(id="1176-mon", name="1176LN Legacy · MON")]
CONTROLS = [
    ("Set MON to −28 dB", False, -28),
    ("Mute MON", True, -28),
    ("Unmute MON", False, -28),
    ("Restore MON to −22 dB", False, -22),
]


def exercise(refuse, disconnect=False, idle=False, direct=False):
    async def run():
        async with running(direct=direct) as (session, source, port):
            folder = session.path.parent
            script = folder / "test.drive"
            lines = ["await text SUPERVISED", "await text Input monitoring",
                     "notext Direct monitoring", "notext Enable direct"]
            if not direct:
                lines.append("await monitor false false -22.0 dB")
            lines += ["hits panel- 0", "echo connected"]
            controls = ([(f"Input {ch} monitor", True, -96) for ch, _, _ in DIRECT_STEPS]
                        if direct else CONTROLS)
            count = 0 if idle else 1 if refuse else len(controls)
            for index, (label, mute, level) in enumerate(controls[:count]):
                lines += ["await text " + label]
                click = "click @750,524"
                if direct:
                    # The other strip and the old global hit area are inert.
                    left = DIRECT_STEPS[index][0] == 1
                    click = "click @130,442" if left else "click @350,442"
                    lines += ["hits panel- 1", "click @750,524",
                              "click @350,442" if left else "click @130,442", "text " + label]
                lines += [click, "text Checking", click]
                if refuse:
                    lines += ["await text Change unconfirmed", "notext Verified on the panel",
                              "hits panel- 0"]
                elif direct:
                    lines += ["await text Driver confirmed", "notext Verified on the panel",
                              f"echo confirmed-{index}"]
                else:
                    lines += ["await text Verified on the panel",
                              f"await monitor {str(mute).lower()} false {level:.1f} dB"]
            if idle:
                lines += ["await text Supervised session ended", "notext Do not retry",
                          "hits panel- 0"]
            elif not refuse and not direct:
                lines += ["echo finished", "await monitor true false -22.0 dB",
                          "echo muted", "await monitor false false -22.0 dB",
                          "notext Verified on the panel", "hits panel- 0", "echo restored",
                          "await text Supervised session ended", "notext Do not retry",
                          "hits panel- 0"]
            script.write_text("\n".join(lines) + "\n")
            env = dict(PATH="/usr/bin:/bin", HOME=str(folder), XDG_RUNTIME_DIR=str(folder),
                       XDG_CONFIG_HOME=str(folder), XDG_CACHE_HOME=str(folder),
                       CONSOLE_RESOURCES=str(folder / "absent"))
            gui = await asyncio.create_subprocess_exec(
                Path(CONSOLE).resolve(strict=True), "--panel", "--engine", f"127.0.0.1:{port}",
                "--monitor-socket", session.path, "--drive", script, env=env, cwd=folder,
                stdout=asyncio.subprocess.PIPE)
            calls = []

            async def accept(index, authorize):
                authorize()
                calls.append(index)
                _, mute, level = controls[index]
                if direct:
                    source.direct = DIRECT_STEPS[index][2]
                source.state = (192 + 2 * level, mute)
                await asyncio.sleep(.2)
                if disconnect:
                    source.observer_task.cancel()
                    await asyncio.sleep(2)
                return not refuse

            try:
                # The connection predates the offer. Even a re-rendered or
                # repeated click must only consume that single offer.
                async def wait_for(message):
                    while True:
                        line = await asyncio.wait_for(gui.stdout.readline(), 15)
                        assert line, f"Console exited before {message!r}"
                        if message in line:
                            return

                await wait_for(b"connected")
                for index in range(count):
                    if refuse:
                        try:
                            await session.step(accept, timeout=6)
                        except RuntimeError as err:
                            assert ("observer lost" if disconnect else "missing independent") in str(err)
                        else:
                            raise AssertionError("verified a failed operation")
                    else:
                        await session.step(accept, timeout=6)
                        code, out, err = await cli(session, port, "--observer", "--json", verb="panel")
                        assert code == 0, (out, err)
                        values = json.loads(out)
                        base = "/devices/0/outputs/4/"
                        _, muted, level = controls[index]
                        if direct:
                            # The next offer replaces this transient status.
                            await wait_for(f"confirmed-{index}".encode())
                            assert values["/devices/0/DirectMonitor/value"] == source.direct
                            for i in (0, 1):
                                armed = source.direct in ("on", f"input{i + 1}")
                                path = f"/devices/0/inputs/{i}/DirectMonitor/value"
                                assert values[path] == ("on" if armed else "off")
                        assert values[base + "Mute/value"] is muted
                        assert values[base + "CRMonitorLevel/value"] == level
                    assert calls == list(range(index + 1))
                if idle:
                    source.observer_task.cancel()
                elif not refuse and not direct:
                    await wait_for(b"finished")
                    source.state = (148, True)
                    await wait_for(b"muted")
                    source.state = (148, False)
                    await wait_for(b"restored")
                    source.observer_task.cancel()
                assert await asyncio.wait_for(gui.wait(), 8) == 0
            finally:
                if gui.returncode is None:
                    gui.terminate()
                    await gui.wait()
            assert not list(folder.rglob("uaconsole.toml"))
    asyncio.run(run())

async def desktop(record, *, interrupted=False):
    """Drive the existing panel while a fake local owner reads its commands."""
    async with running() as (session, source, port):
        source.state = (0, True)
        folder = session.path.parent
        if record:
            # Front jack overrides the first preamp. The second fixture
            # has a fixed LINE source and must not invent a MIC option.
            source.applied = dict(preamp_0_hiz=True)
            session.observer.state.get_prop_dict("/devices/0/inputs/1/IOType")["values"] = ["Line"]
            session.observer.refresh_panel()
        script = folder / "desktop.drive"
        script.write_text("\n".join([
            # The observer is already running. A local connection alone must
            # never expose a device, live meters or switch states while idle.
            "await text No Apollo connected", "notext Offline", "notext Beta",
            "notext INPUT", "notext MONITOR", "notext Direct monitoring",
            "notext Twin", "notext kHz", "notext Test instruction",
            "notext Sound Settings", "notext Connect", "notext 1176", "hits desktop- 0", "echo absent",
            "await text 1176 for DAWs", "hits desktop- 1", "fill @480,348 54,65,77", "click @480,348",
            "await fill @480,348 97,227,181", "hits desktop- 1", "click @480,348",
            "await text Apollo detected", "notext INPUT", "notext MONITOR", "notext Twin",
            "notext Sound Settings", "notext Connect", "notext 1176", "hits desktop- 0", "echo detected",
            "await text Audio inactive", "notext Twin", "hits desktop- 0", "echo inactive",
            "await text Waiting for Apollo power cycle", "notext INPUT", "echo power",
            "await text System audio in use", "notext INPUT", "echo busy",
            "await text Driver installation cancelled", "notext Twin", "echo declined",
            "await text Driver service unavailable", "notext INPUT", "echo service",
            "await text Driver update required", "notext INPUT", "echo update",
            "await text Mixer already in use", "notext INPUT", "echo mixer",
            "await text Audio unavailable", "notext Test instruction", "echo unknown",
            "await text Connected · Read only", "text INPUT", "text MONITOR", "text Input monitoring",
            *(["text HI-Z", "text LINE", "notext MIC"] if record else ["text MIC LINE"]),
            "notext Beta", "hits desktop- 0", "hits panel- 0", "echo observing",
            "await text Couldn’t verify input monitoring", "echo monitor-uncertain",
            "await text No Apollo connected", "notext Twin", "notext MUTE",
            "notext verify input monitoring", "notext Lower MON", "echo unplugged",
            "await text Starting audio…", "echo starting",
            "await text System input unassigned", "text OS input Not selected OS output Apollo", "notext Sound Settings", "echo selecting",
            "await text System output above 100%", "echo above",
            *(["await text System input muted", "echo input-muted",
               "await text requires system input at 100%", "echo input-level",
               "await text System output muted", "echo output-muted",
               "await text requires system output at 100%", "echo output-level"] if record else []),
            "await text Connected", "notext Direct monitoring", "text Input monitoring", "text 48 kHz",
            "notext Sound Settings", "notext Beta", "notext Disconnect", "notext Mixer ready",
            "hits desktop- 0",
            *(["notext OS volume"] if record else [
                "text Control room", "text 1176", "notext 1176 for DAWs", "echo ready",
                "await text 1176 stopped", "text Connected", "echo insert-stopped",
                "await text Audio FX", "notext DAW plug-ins", "hits input-menu- 2",
                "fill @135,369 97,227,181", "fill @355,369 97,227,181",
                "click @190,369", "await fill @190,369 54,65,77",
                "click @90,400", "text Search plug-ins…", "text Print effects into the recording",
                "key text 1176x", "text No matching plug-ins", "key backspace", "text 1176LN Legacy",
                "hits desktop- 3", "key enter", "await text Changing insert…", "echo staging",
                "await text 1176LN Legacy", "fill @190,369 194,45,62", "click @300,400",
                "text Keep the recording dry", "key down", "key enter", "await text Change declined", "text REC",
                "echo refused", "await text Insert state unknown", "notext 1176LN Legacy",
                "echo uncertain",
                "await text Neve 88RS", "click @90,400",
                "text Input 1 UAD REC · Print FX", "hits panel- 0",
                "click physical-insert/1176/0/7:PluginStep(4,1)",
                "await controls fx-pending 0 7", "text UAD REC · Print FX", "notext Waiting for confirmation",
                "notext Drag or scroll", "notext Adjusting effect", "echo rec-edit-pending",
                "await text Change declined", "notext Removal declined", "echo rec-edit-refused",
                "key escape", "click @300,400",
                "text Input 2 UAD MON · Record dry", "text FOUR-BAND EQ", "hits panel- 0",
                "click physical-insert/eq/1/9:PluginStep(4,1)",
                "await controls fx-pending 1 9", "text UAD MON · Record dry", "notext Waiting for confirmation",
                "notext Tab and arrows", "notext Adjusting effect", "echo mon-edit-pending",
                "await text Insert state unknown", "notext FOUR-BAND EQ", "echo editor-lost",
                "await text Neve 88RS", "click @54,400", "await text Bypassed",
                "fill @190,369 54,65,77", "click @90,400", "text Bypassed · Record dry",
                # The bypassed editor exposes only its body, dismissal and Options.
                # No parameter gesture can leak through the disabled face.
                "hits physical-insert/ 3", 'hits physical-insert/1176/0/7:Desktop("options") 1',
                "hits physical-insert/1176/0/7:Plugin 0",
                'click physical-insert/1176/0/7:Desktop("options")', "text Enable", "click @125,471",
                "await text Changing insert…", "echo enabling",
                "await text DSP capacity exceeded", "text Bypassed · Record dry",
                "text Direct dry · Record dry", "hits physical-insert/1176/0/7:Plugin 0", "echo no-space",
                "await text Direct silent · Record dry", "text DSP capacity exceeded",
                'click physical-insert/1176/0/7:Desktop("options")', "text Enable",
                'hits physical-insert/1176/0/7:Desktop("power 1',
                "key escape", "key escape", "click @185,400",
                "text Bypassed · Recording dry", "key text 88 legacy", "key enter",
                "await text Neve 88RS Legacy", "text Bypassed", "click @54,400",
                "await fill @190,369 194,45,62", "click @208,400", "await text Add plug-in",
                "fill @135,369 97,227,181", "echo returned-dry",
                "await text App on another output", "notext 1176", "text OS volume 70%", "echo other-sink",
                "await text App on another input", "echo other-source",
                "await text OS input muted", "text OS volume · Muted 70%", "echo muted-source",
                "await text OS input at 0%", "echo zero-source",
                "await text One OS input at 0%", "echo partial-source",
                "await text One OS output at 0%", "echo partial-sink",
                "await text OS input unassigned", "echo unassigned-source",
                "await text OS input Apollo", "notext L 100%", "notext R 65%", "text App on another output", "echo input-levels",
                "await text OS input Apollo · Muted", "text Connected", "echo input-muted",
                "await text OS input Not selected", "notext L 100%", "text Connected", "echo input-absent",
                "await text OS output Apollo OS volume L 72% R 55%", "echo balance",
                "await text OS output Not selected", "notext OS volume", "hits desktop- 0", "echo inactive-output",
                "await text OS input Apollo OS output Apollo OS volume 70%", "notext L 90%", "notext R 90%",
                # All three OS fields and the previous footer area are inert.
                "hits desktop- 0", "notext − +", "click @526,39", "click @696,39", "click @878,39",
                "click @801,524", "echo read-only", "await text OS volume · Muted 75%", "hits desktop- 0", "echo os-muted",
                "await text OS volume 75%", "hits desktop- 0",
            ]),
            *([
                "echo active", "await text Audio interrupted", "text MON UNMUTE",
                "click @180,524", "click @455,524", "click @650,38", "click @821,38",
                "await text Disconnecting", "text MON UNMUTE", "echo stopping",
                "await text Closing audio", "notext MUTE", "notext kHz", "echo expired",
            ] if interrupted else [
                "close", "await text Disconnect pending", "hits desktop- 0",
                "text MON unmuted", "echo live", "await text Waiting for MON",
                "hits desktop- 0", "echo focus", "await text MON above minimum",
                "click @821,38", "echo pending", "await text DIM or MONO on",
                "hits desktop- 0", "click @821,38", "echo effects",
                "await text Confirmation pending", "click @801,524",
                "text MONITOR", "notext Test instruction", "click @455,524", "click @821,38",
            ]),
            "await text Disconnected", "notext INPUT", "notext MONITOR", "notext UNKNOWN",
            *(["text Other devices left muted"] if interrupted else ["notext Other devices left muted"]),
            "notext MUTE", "notext Twin", "notext Test instruction", "hits desktop- 0",
        ]) + "\n")
        env = dict(PATH="/usr/bin:/bin", HOME=str(folder), XDG_RUNTIME_DIR=str(folder),
                   XDG_CONFIG_HOME=str(folder), XDG_CACHE_HOME=str(folder),
                   CONSOLE_RESOURCES=str(folder / "absent"))
        gui = await asyncio.create_subprocess_exec(
            Path(CONSOLE).resolve(strict=True), "--panel", "--desktop-session",
            "--engine", f"127.0.0.1:{port}", "--drive", script, env=env, cwd=folder,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        revision = 0

        async def expect(event):
            while True:
                line = await asyncio.wait_for(gui.stdout.readline(), 10)
                assert line, f"Console exited before {event}"
                if not line.startswith(b"hit "):
                    assert line == f"{event}\n".encode(), line
                    return

        async def send(phase, response=None, **fields):
            nonlocal revision
            revision += 1
            status = dict(id=revision, phase=phase, rate=48000, record=record,
                          message="Test instruction", **fields)
            gui.stdin.write((json.dumps(status) + "\n").encode())
            await gui.stdin.drain()
            if response:
                await expect(f"desktop-{revision} {response}")

        try:
            for phase, detail in [("absent", None), ("detected", None), ("detected", "inactive"),
                                  ("detected", "power"),
                                  ("error", "busy"), ("error", "declined"), ("error", "service"),
                                  ("error", "update"), ("error", "mixer"),
                                  ("error", "unknown")]:
                await send(phase, detail=("Test instruction" if detail == "unknown" else detail))
                await expect(detail or phase)
                if phase == "absent":
                    await send("absent", "legacy1176", legacy1176=False)
                    await send("absent", "legacy1176", legacy1176=True)
            await send("observer")
            await expect("observing")
            await send("hold", detail="direct")
            await expect("monitor-uncertain")
            await send("absent", detail="direct")
            await expect("unplugged")
            await send("starting")
            await expect("starting")
            await send("select", input_selected=False, output_selected=True)
            await expect("selecting")
            await send("select", input_selected=True, output_selected=True, detail="sink_above")
            await expect("above")
            if record:
                for detail, step in (("source_muted", "input-muted"), ("source_level", "input-level"),
                                     ("sink_muted", "output-muted"), ("sink_level", "output-level")):
                    await send("select", input_selected=True, output_selected=True, detail=detail)
                    await expect(step)
                await send("ready", "stop")
            else:
                await send("ready", volume=70, muted=False, legacy1176=True)
                await expect("ready")
                await send("ready", volume=70, muted=False, legacy1176=False)
                await expect("insert-stopped")
                empty = dict(active=None, mode="mon", bypassed=False, choices=INPUT_CHOICES, reason=None)
                pending = dict(empty, state="pending", reason="Changing insert…")
                armed = dict(empty, mode="rec")
                wet = dict(armed, active="1176-rec")
                await send("ready", "input-fx 0 mode-rec", input_fx=[empty, empty])
                await send("ready", "input-fx 0 1176-rec", input_fx=[armed, empty])
                await send("ready", input_fx=[pending, dict(empty, reason="Changing insert…")])
                await expect("staging")
                await send("ready", "input-fx 1 1176-mon", input_fx=[wet, empty])
                await send("ready", input_fx=[wet, dict(empty, state="declined", reason="Change declined")])
                await expect("refused")
                await send("ready", input_fx=[dict(wet, unknown=True), empty])
                await expect("uncertain")
                choices = INPUT_CHOICES + [
                    dict(id="neve88legacy-rec", name="Neve 88RS Legacy · REC"),
                    dict(id="neve88legacy-mon", name="Neve 88RS Legacy · MON"),
                    dict(id="neve88-rec", name="Neve 88RS · REC"),
                    dict(id="neve88-mon", name="Neve 88RS · MON"),
                ]
                rec_editor = dict(generation=7, positions=[16384, 20480, 16384, 21823, 0],
                                  sample=8, needle=32768, pending=False, reason=None)
                mon_editor = dict(generation=9, positions=[16384, 16384, 16384, 16384, 0],
                                  sample=0, needle=None, pending=False, reason=None)
                rec = dict(wet, choices=choices, editor=rec_editor)
                mon = dict(empty, choices=choices, active="neve88-mon", editor=mon_editor)
                await send("ready", "input-control 0 7 set 4 1", input_fx=[rec, mon])
                rec_pending = dict(rec, reason="Adjusting effect…", adjusting=True, editor=dict(rec_editor, pending=True))
                await send("ready", input_fx=[rec_pending, mon])
                await expect("rec-edit-pending")
                rec_refused = dict(rec, editor=dict(rec_editor, reason="Change declined"))
                await send("ready", input_fx=[rec_refused, mon])
                await expect("rec-edit-refused")
                await expect(f"desktop-{revision} input-control 1 9 set 4 1")
                mon_pending = dict(mon, reason="Adjusting effect…", adjusting=True, editor=dict(mon_editor, pending=True))
                await send("ready", input_fx=[rec, mon_pending])
                await expect("mon-edit-pending")
                await send("ready", input_fx=[rec, dict(mon, unknown=True)])
                await expect("editor-lost")
                await send("ready", "input-fx 0 bypass", input_fx=[rec, mon])
                bypassed = dict(rec, bypassed=True, editor=dict(rec_editor, reason="Bypassed"))
                await send("ready", "input-fx 0 resume", input_fx=[bypassed, mon])
                await send("ready", input_fx=[dict(wet, state="pending", reason="Changing insert…"), mon])
                await expect("enabling")
                refused = dict(bypassed, alert="DSP capacity exceeded")
                await send("ready", input_fx=[dict(refused, signal="Direct dry · Record dry",
                                                   state="declined", reason="Insufficient DSP capacity"), mon])
                await expect("no-space")
                await send("ready", "input-fx 0 neve88legacy-rec",
                           input_fx=[dict(refused, signal="Direct silent · Record dry"), mon])
                replacement = dict(rec, active="neve88legacy-rec",
                                   editor=dict(mon_editor, generation=10))
                await send("ready", "input-fx 0 resume", input_fx=[dict(replacement, bypassed=True), mon])
                await send("ready", "input-fx 0 off", input_fx=[replacement, mon])
                await send("ready", input_fx=[empty, mon])
                await expect("returned-dry")
                await send("ready", volume=70, muted=False, detail="other_sink")
                await expect("other-sink")
                await send("ready", volume=70, muted=False, detail="other_source")
                await expect("other-source")
                for detail, step in (("source_muted", "muted-source"), ("source_zero", "zero-source"),
                                     ("source_partial", "partial-source"), ("sink_partial", "partial-sink"),
                                     ("source_unassigned", "unassigned-source")):
                    await send("ready", volume=70, muted=step == "muted-source", detail=detail)
                    await expect(step)
                for step, detail in [("input-levels", "other_sink"), ("input-muted", "source_muted"),
                                     ("input-absent", "source_unassigned")]:
                    await send("ready", volume=70, muted=False, detail=detail,
                               input_selected=step != "input-absent", input_muted=step == "input-muted",
                               input_volume=[100, 65])
                    await expect(step)
                await send("ready", volume=72, output_volume=[72, 55], muted=False, output_selected=True)
                await expect("balance")
                await send("ready", volume=72, output_volume=[72, 55], muted=True, output_selected=False)
                await expect("inactive-output")
                await send("ready", volume=70, muted=False, input_selected=True,
                           input_muted=False, input_volume=[90, 90])
                await expect("read-only")
                await send("ready", volume=75, muted=True)
                await expect("os-muted")
                await send("ready", None if interrupted else "stop", volume=75, muted=False)
            if interrupted:
                await expect("active")
                await send("interrupt", "off")
                await send("stopping")
                await expect("stopping")
                source.stalled = True
                await expect("expired")
            else:
                await send("finish", parked=False, detail="monitor_live")
                await expect("live")
                await send("finish", parked=False, detail="monitor_focus")
                await expect("focus")
                await send("finish", parked=False, detail="monitor_level")
                await expect("pending")
                await send("finish", parked=False, detail="monitor_effects")
                await expect("effects")
                await send("finish", "off", parked=True)
            await send("closed", detail="muted" if interrupted else None)
            assert await asyncio.wait_for(gui.wait(), 8) == 0
        finally:
            if gui.returncode is None:
                gui.terminate()
                await gui.wait()


async def runtime_console(*, desktop, bench, managed=False, desktop3=False,
                          source_switch=False, mic_controls=False, mic_gain=False, preamp_edits=False,
                          preamp_focus=None, input_fx=False, manual_phantom=False):
    """Use the same panel and local socket as a session owner, without hardware."""
    async with running(runtime=True, bench=bench, bench_inputs=bench, managed=managed,
                       desktop3=desktop3, source_switch=source_switch,
                       mic_controls=mic_controls, mic_gain=mic_gain,
                       preamp_edits=preamp_edits) as (session, source, port):
        folder = session.path.parent
        script = folder / "controls.drive"
        lines = ["await text Monitor MUTE" if manual_phantom else "await text Input monitoring",
                 "notext Hardware knob", "notext OFF", "notext MON >", "text MON UNMUTE",
                 "text Stereo link", "text 48V", "notext Mic 48", "notext Lower only",
                 "text Speakers / ALT Main"]
        if desktop:
            lines += ["notext Mixer ready", "notext Disconnect"]
            if manual_phantom:
                # Empty chains have a mode switch plus two menu targets per strip.
                lines += ["hits desktop- 2", "hits input-menu- 4"]
            else:
                lines += ["hits desktop- 4" if input_fx else "hits desktop- 0"]
        relays = source_switch and mic_controls and preamp_edits
        if manual_phantom:
            # Use the compact chain layout and the actual local owner. The
            # panel is synthetic, no audio device or power supply is opened.
            source.input_fx = source.input_fx_source = ("none", "none")
            source.applied = dict(source.current, relay_parked_pair=True, phantom_manual=True,
                                  preamp_0_micline=False, preamp_1_micline=False,
                                  front_panel_focus="unset", front_panel_input=1)
            session.observer.refresh_panel()
            write, writes = session.write, []

            def record(change):
                writes.append((change.operation, change.target))
                write(change)

            session.write = record
            lines += [
                "await controls ready", "await fill @63,276 54,65,77",
                "click @63,276 double", "await controls ready", "await fill @63,276 255,202,109",
                "fill @283,276 54,65,77", "echo powered", "await fill @63,276 54,65,77",
                "click @283,276", "await controls ready", "await fill @283,276 255,202,109",
                "click @283,276", "await controls ready", "await fill @283,276 54,65,77",
                "notext 48V may be on",
            ]
        elif relays:
            line = dict(source.current, hp1_level_raw=0, hp1_level_tapered=0.,
                        preamp_0_gain=47, preamp_1_gain=47,
                        preamp_1_lowcut=False, preamp_1_phase=False)
            if preamp_focus == "headphone":
                line.update(front_panel_focus="headphone", hp1_level_raw=163,
                            hp1_level_tapered=monitor_hw_to_tapered(163), relay_parked_pair=True)
                lines += ["await controls ready", "text -14.5 dB", "notext Lower HP"]
            elif preamp_focus is not None:
                # The same gestures must reach each strip without taking
                # over the physical knob on either preamp.
                line.update(front_panel_focus="unset", front_panel_input=preamp_focus,
                            relay_preamp_focus=True)
            source.applied = line.copy()
            if preamp_focus is None:
                # Playback on HP with one dynamic mic. The dimmed switches
                # explain their own prerequisites without changing the mix.
                source.applied.update(front_panel_focus="headphone", hp1_level_raw=163,
                                      hp1_level_tapered=monitor_hw_to_tapered(163),
                                      preamp_0_micline=False, preamp_0_gain=33, preamp_1_gain=44)
                lines += [
                    "await controls ready", "notext Lower HP", "click @176,290", "controls idle",
                    "text Lower HP from -14.5 dB to minimum", "text Then select MON on the Apollo",
                    "click @180,386", "controls idle", "text PAD · Lower HP from -14.5 dB",
                    "click @306,290", "controls idle", "text Input 1 is on MIC. Select LINE there first",
                    "click @88,354", "controls idle", "text Stereo link · Input 1 is on MIC",
                    "key escape", "notext Select LINE there first", "echo parked",
                    "await fill @86,290 54,65,77",
                ]
            session.observer.refresh_panel()
            write, writes = session.write, []

            def record(change):
                writes.append((change.operation, change.target))
                write(change)

            session.write = record
            lines += [
                "await controls ready", "notext Read only in Console", "click @130,322",
                "controls idle", "text Read only in Console", "click @180,386", "controls idle",
                "text Select MIC on input 1 first", "notext Read only in Console",
            ]
            for x in (0, 220):
                # The MIC gain must survive losing both relay grants and
                # recover them on the way back, without changing source.
                lines += [
                    f"click @{86+x},290", "await controls ready", f"fill @{86+x},290 97,227,181",
                    "notext Select MIC on input 1 first",
                    f"click @{88+x},354", "controls idle", "text is on MIC. Select LINE there first",
                    f"wheel @{130+x},170 1", "await controls ready", "text 48 dB",
                    f"click @{180+x},386", "controls idle", f"fill @{180+x},386 17,22,28",
                    "text gain is 48 dB. Set it to 10–47 dB",
                    f"click @{176+x},290", "controls idle", f"fill @{176+x},290 17,22,28",
                    "text gain is 48 dB. Set it to 10–47 dB",
                    f"wheel @{130+x},170 -1", "await controls ready",
                    f"click @{180+x},386", "await controls ready", f"fill @{180+x},386 97,227,181",
                    f"click @{180+x},386", "await controls ready", f"fill @{180+x},386 54,65,77",
                    f"click @{176+x},290", "await controls ready", f"fill @{176+x},290 97,227,181",
                ]
        elif mic_gain:
            # Keep the physical encoder on MON. Hold the first simulated
            # readback until all eight motion events have been delivered.
            source.applied = dict(preamp_0_micline=False, preamp_0_gain=37)
            session.observer.refresh_panel()
            write, writes = session.write, []
            moved = threading.Event()

            def record(change):
                writes.append((change.operation, change.target))
                if len(writes) == 1:
                    assert moved.wait(3)
                write(change)

            session.write = record
            lines += [
                "await controls ready", "await hits panel- 13", "text 37 dB",
                "fill @86,290 97,227,181", "fill @130,322 17,22,28",
                "click @85,386", "click @180,386", "controls idle",
                "press @130,170", "fill @72,166 29,36,44",
                "move @130,110", "text 48 dB", "fill @72,166 255,202,109", "echo moved",
                "await controls ready", "text 48 dB", "echo held",
                "move @130,170", "await controls ready", "text 37 dB", "release",
                "fill @72,166 29,36,44", "wheel @130,170 -1", "await controls ready",
                "text 36 dB", "fill @72,166 29,36,44",
                # The other channel is still a LINE input.
                "press @350,170", "move @350,230", "await controls ready", "text 28 dB", "release",
                "press @846,423", "move @846,348", "await controls ready", "text -50.0 dB",
                # The physical HP knob takes over. Moving or releasing
                # the old pointer must never put the level back.
                "echo physical", "await text -62.0 dB", "move @846,410", "release",
                "await controls ready", "text -62.0 dB",
            ]
        elif mic_controls:
            # Two independent MICs, with the first above the bench range
            # and the encoder on input 2. Playback levels stay untouched.
            source.state = (118, True)
            source.applied = dict(preamp_0_micline=False, preamp_1_micline=False,
                                  preamp_0_gain=58, front_panel_focus="unset", front_panel_input=1,
                                  hp1_level_raw=162, hp1_level_tapered=monitor_hw_to_tapered(162))
            session.observer.refresh_panel()
            lines += [
                "await controls ready", "await hits panel- 17", "text MIC", "text 58 dB", "text -15.0 dB",
                "fill @86,290 97,227,181", "fill @176,290 17,22,28",
                "click @176,290", "controls idle", "click @130,322", "controls idle",
                "wheel @130,170 -1", "await text 57 dB", "await controls ready",
                "drag @130,170 0 -150", "await controls ready", "text 65 dB",
                "click @180,386", "await controls ready", "fill @180,386 97,227,181",
                "click @85,386", "await controls ready", "fill @85,386 97,227,181",
                "click @180,354", "await controls ready", "fill @180,354 97,227,181",
                "click @400,386", "await controls ready", "fill @400,386 97,227,181",
                "click @310,386", "await controls ready", "fill @310,386 54,65,77",
                "click @400,354", "await controls ready", "fill @400,354 54,65,77",
                "wheel @350,170 1", "await text 40 dB", "await controls ready",
            ]
        elif source_switch:
            source.applied = dict(hp1_level_raw=0, hp1_level_tapered=0.)
            session.observer.refresh_panel()
            lines += [
                "await controls ready", "await hits panel- 17", "text MIC LINE",
                "fill @176,290 97,227,181", "fill @86,290 54,65,77",
                # The selected segment never toggles the source.
                "click @176,290", "controls idle", "hits panel- 17",
                "click @86,290", "await hits panel- 13", "fill @86,290 97,227,181",
                "click @86,290", "controls idle", "hits panel- 13",
                # Only one source can switch to MIC. The opposite channel
                # stays on LINE, with its normal controls available.
                "click @306,290", "controls idle", "fill @396,290 97,227,181",
                "wheel @350,170 1", "await controls ready", "text 40 dB",
                "click @176,290", "await hits panel- 17", "fill @176,290 97,227,181",
                "click @306,290", "await hits panel- 13", "fill @306,290 97,227,181",
                "click @396,290", "await hits panel- 17", "fill @396,290 97,227,181",
                # A nonzero HP level withdraws only the two source grants.
                "wheel @846,423 1 shift", "await hits panel- 15", "text -95.5 dB",
                "click @86,290", "controls idle", "fill @86,290 17,22,28",
                "text Lower HP from -95.5 dB to minimum",
            ]
        elif preamp_edits:
            line = dict(source.current, preamp_1_lowcut=False, preamp_1_phase=False,
                        front_panel_focus="unset", front_panel_input=1)
            source.applied = line.copy()
            session.observer.refresh_panel()
            lines += [
                "await controls ready", "fill @88,354 54,65,77", "fill @308,354 54,65,77",
                "click @88,354", "await controls ready", "fill @88,354 97,227,181",
                "fill @308,354 97,227,181", "click @308,354", "await controls ready",
                "fill @88,354 54,65,77", "fill @308,354 54,65,77", "echo unlinked",
                # The physical source selector changes while the encoder stays on input 2.
                "await fill @86,290 97,227,181", "await fill @180,386 17,22,28",
                "await controls ready", "click @180,386", "controls idle",
                "click @88,354", "controls idle",
                "wheel @130,170 1", "await controls ready", "text 40 dB",
                "click @85,386", "await controls ready", "fill @85,386 97,227,181",
                "click @180,354", "await controls ready", "fill @180,354 97,227,181",
            ]
        elif desktop3:
            # The owner declines one stale edit and immediately grants
            # another. The result and the new controls must coexist.
            write = session.write

            def refuse_once(change):
                session.write = write
                raise OSError(errno.ESTALE, "stale snapshot")

            session.write = refuse_once
            # Reproduce the two reported lockouts. MON is muted at -37 dB
            # and HP is already above the old ceiling with the knob on MON.
            source.state = (118, True)
            source.applied = dict(hp1_level_raw=170, hp1_level_tapered=monitor_hw_to_tapered(170),
                                  preamp_1_gain=0)
            session.observer.refresh_panel()
            lines += [
                "await controls ready", "await monitor true false -37.0 dB", "text -11.0 dB",
                "notext Max", "notext Up to", "notext Device limit", "hits panel- 15",
                # The first move is declined. Queued and continuing
                # movements must not reissue it against a fresh token.
                "press @700,190", "move @700,265", "await controls ready", "text Change declined",
                "move @700,255", "release", "controls idle",
                "monitor true false -37.0 dB", "hits panel- 15",
                # GainC zero is a readback below the first writable gain.
                # Neither downward motion nor a horizontal drag may raise it.
                "wheel @350,170 -1", "hits panel- 15", "text 0 dB",
                "drag @350,170 20 0", "hits panel- 15", "text 0 dB",
                "wheel @350,170 1", "await controls ready", "text 10 dB",
                "notext Change declined",
                # The last knob gets arrow keys even after its grant rotates.
                # A click alone only selects it. Hardware focus stays on MON.
                "key up", "await controls ready", "text 11 dB",
                "key escape", "key down", "hits panel- 15", "text 11 dB",
                "click @350,170", "hits panel- 15", "text 11 dB",
                "key down", "await controls ready", "text 10 dB",
                "monitor true false -37.0 dB",
                # A fresh software move no longer snaps either output to -22 dB.
                "wheel @846,423 -1", "text -13.0 dB", "notext Target", "hits panel- 3",
                # Switch colours stay stable, without authorizing a tap during readback.
                "fill @535,446 54,65,77", "fill @130,462 54,65,77", "fill @130,322 17,22,28",
                "wheel @846,423 -1", "text -13.0 dB",
                # The submitted HP edit and a held MON preview coexist.
                # Both an early release and a held preview crossing the
                # receipt are discarded. A new gesture can then send.
                "drag @700,190 0 -75", "text -37.0 dB", "controls pending",
                "press @700,190", "move @700,265", "text -61.0 dB", "text -13.0 dB",
                "monitor true false -37.0 dB", "await controls ready", "text -37.0 dB",
                "move @700,250", "release", "controls idle", "monitor true false -37.0 dB",
                "drag @700,190 0 75", "await monitor true false -61.0 dB",
                "await controls ready", "text -13.0 dB",
                "drag @700,190 0 -75", "await monitor true false -37.0 dB", "await controls ready",
                "wheel @846,423 1 alt", "await text -11.0 dB", "await controls ready",
                # Ordinary notches move 2 dB, Shift and the arrows move one
                # half-dB tick, and a large scroll event stops at 6 dB.
                "wheel @700,190 1", "await monitor true false -35.0 dB", "await controls ready",
                "wheel @700,190 -1 shift", "await monitor true false -35.5 dB", "await controls ready",
                "key up", "await monitor true false -35.0 dB", "await controls ready",
                "wheel @700,190 50", "await monitor true false -29.0 dB", "await controls ready",
                "wheel @700,190 -50", "await monitor true false -35.0 dB", "await controls ready",
                "wheel @700,190 -1", "await monitor true false -37.0 dB", "await controls ready",
                # Actual readback must follow motion while still held. Equal
                # drag distances on either side of noon give equal dB changes.
                "press @700,190", "move @700,265", "text -61.0 dB",
                "await monitor true false -61.0 dB", "await controls ready",
                "move @700,190", "text -37.0 dB", "await monitor true false -37.0 dB", "await controls ready",
                "move @700,115", "text -13.0 dB", "await monitor true false -13.0 dB", "await controls ready",
                "release", "text -13.0 dB", "notext Target", "controls idle", "hits panel- 15",
                "click @535,446", "await controls ready", "fill @535,446 255,202,109",
                "click @721,446", "await controls ready", "monitor true true -13.0 dB",
                "click @700,321", "await controls ready", "monitor false true -13.0 dB",
                "click @130,422", "await controls ready", "fill @130,422 97,227,181",
                "click @350,422", "await controls ready", "fill @350,422 97,227,181",
                "drag @130,170 0 -150", "await controls ready", "text 65 dB",
                "click @310,386", "await controls ready", "fill @310,386 54,65,77",
                "click @400,354", "await controls ready", "fill @400,354 54,65,77",
                "click @130,460", "await controls ready", "fill @130,460 194,45,62",
                "fill @130,422 97,227,181", "monitor false true -13.0 dB",
                "drag @846,423 0 -75", "await controls ready", "text 0.0 dB",
                "click @535,446", "await controls ready", "fill @535,446 54,65,77",
                "click @700,321", "await controls ready", "monitor true true -13.0 dB",
                "notext Lower only", "notext MON >", "notext Hardware knob", "notext OFF",
            ]
        elif managed:
            source.applied = dict(hp1_level_raw=0, hp1_level_tapered=0.)
            session.observer.refresh_panel()
            if input_fx:
                # The menu sits above the shorter monitoring and mute rows.
                # Dismissing it over the second strip must never toggle mute.
                lines += [
                    "await text 1176LN Legacy", "text REC", "hits input-menu- 2",
                    "click @300,400", "text Keep the recording dry",
                    "click @350,462", "notext Search plug-ins…", "fill @350,462 54,65,77",
                    "text REC",
                ]
            lines += [
                "await controls ready", "text Input monitoring MUTE", "fill @130,422 54,65,77",
                "click @130,462", "await text Input monitoring UNMUTE", "fill @130,462 194,45,62",
                "await controls ready", "click @130,422", "await fill @130,422 97,227,181",
                "await controls ready", "text Input monitoring UNMUTE", "echo silent",
                "click @130,460", "await text Input monitoring MUTE", "await controls ready",
                "click @350,422", "await controls ready", "fill @350,422 97,227,181",
                "click @130,460", "await text Input monitoring UNMUTE", "await controls ready",
                "click @350,422", "await controls ready", "fill @350,422 54,65,77",
            ]
        elif desktop and bench:
            # Even an explicitly supplied bench socket must not grant the
            # desktop session access to the extra operations.
            lines += [
                "hits panel- 0", "click @130,442", "drag @700,190 0 -45", "echo linking",
                # Gain, focus and send status arrive on separate subscriptions.
                "await text 41 dB", "await fill @300,354 97,227,181",
                "await fill @350,442 97,227,181", "notext Unavailable", "hits panel- 0",
                "fill @80,354 97,227,181", "fill @130,442 17,22,28",
                "text 41 dB -12.0", "echo linked",
                "await fill @300,354 17,22,28", "fill @350,442 97,227,181",
                "fill @80,354 97,227,181", "text 41 dB", "notext Unavailable", "hits panel- 0",
            ]
        elif desktop:
            # Start with HP at minimum so both sends can be enabled.
            hp_min = dict(hp1_level_raw=0, hp1_level_tapered=0.)
            source.applied = hp_min.copy()
            session.observer.refresh_panel()
            lines += [
                "await controls ready", "hits panel- 3", "text MIN", "notext Device limit",
                "text -INF", "text 39 dB",
                "drag @700,190 0 -45", "controls idle",
                "click @700,321", "await monitor false false -INF", "await controls ready",
                "text MON MUTE", "text MIN", "echo low",
                # At hardware step 32, the general mixer taper mapped
                # one point down to *more* volume. Start from physical
                # readback, change fine mode and drift sideways too.
                "await monitor false false -80.0 dB", "await controls ready", "text 39 dB",
                "press @700,190", "move @700,191", "text -80.5 dB", "notext Target",
                "move @725,191 shift", "text -80.5 dB",
                "move @700,192 shift", "text -80.5 dB",
                "wheel @700,192 1 alt", "text -80.5 dB", "monitor false false -80.0 dB",
                "release", "text -80.5 dB", "notext Target", "hits panel- 0",
                "monitor false false -80.0 dB", "await monitor false false -80.5 dB", "await controls ready",
                "wheel @700,190 1 alt shift", "await monitor false false -80.0 dB",
                # A quieter physical setting during attenuation cancels
                # the old target, which would now be an increase.
                "await controls ready", "press @700,190", "move @700,191",
                "text -80.5 dB", "echo changing",
                "await monitor false false -86.0 dB", "await controls ready",
                "release", "notext -80.5 dB", "controls idle",
                "monitor false false -86.0 dB",
                "await controls ready", "drag @700,190 0 75",
                "await monitor false false -INF", "await controls ready",
                # Resizing or escaping cancels the gesture, including any
                # further motion before the mouse button is released.
                "press @700,190", "move @700,140", "text -90.0 dB",
                "size 640 400", "notext -90.0 dB", "move @700,115", "release",
                "controls idle", "monitor false false -INF",
                "press @700,190", "move @700,140", "text -90.0 dB",
                "key escape", "notext -90.0 dB", "move @700,115", "release",
                "controls idle", "monitor false false -INF",
                # A physical change rotates the token while dragging.
                "press @700,190", "move @700,140", "text -90.0 dB",
                "monitor false false -INF", "echo moving", "await text 38 dB",
                "release", "notext -90.0 dB", "monitor false false -INF",
                "click @700,321", "await monitor true false -INF", "await controls ready",
                # HP is at minimum without a restore grant. No LINE permission yet.
                "drag @846,423 0 30", "drag @130,170 0 -30", "click @180,386",
                "click @130,442", "controls pending", "hits panel- 0", "notext Device limit",
                "await controls ready", "fill @130,442 97,227,181", "fill @350,442 54,65,77",
                "text 38 dB", "text MIN",
                "click @350,442", "await controls ready", "fill @350,442 97,227,181",
                "click @130,442", "await controls ready", "fill @130,442 54,65,77",
                "fill @350,442 97,227,181",
                "click @700,321", "await monitor false false -INF", "await controls ready",
                # A healthy drag survives the former ten-second idle token refresh.
                "press @700,190", "move @700,145", "wait 10100", "text -90.0 dB",
                "monitor false false -INF", "release", "await monitor false false -90.0 dB",
                "await controls ready",
                "click @700,321", "await monitor true false -90.0 dB", "await controls ready",
                "notext Lower only", "drag @700,190 0 -45", "controls idle", "monitor true false -90.0 dB",
                "drag @700,190 0 45",
                "await monitor true false -INF", "await controls ready",
                "click @700,321", "await monitor false false -INF",
                "await controls ready", "wheel @700,190 1",
                "await monitor false false -94.0 dB", "await controls ready", "hits panel- 2",
                "wheel @700,190 -1 alt", "await monitor false false -INF",
                # Disable the last direct send before enabling either effect.
                "await controls ready", "click @700,321", "await controls ready",
                "click @350,442", "await controls ready", "fill @350,442 54,65,77",
                "click @700,321", "await controls ready", "hits panel- 2",
                "wheel @700,190 1 alt shift", "await controls ready",
                "monitor false false -95.5 dB", "hits panel- 4",
                # One effect at a time. Neither gesture can increase the level.
                "click @535,446", "await controls ready", "fill @535,446 255,202,109", "hits panel- 3",
                "text 38 dB", "text MIN",
                "notext Lower only", "click @721,446", "controls idle", "fill @721,446 17,22,28",
                "drag @700,190 0 -45", "controls idle",
                "wheel @700,190 1 alt", "controls idle", "monitor false false -95.5 dB",
                "click @535,446", "await controls ready", "fill @535,446 54,65,77", "hits panel- 4",
                "notext Lower only", "click @721,446", "await controls ready", "fill @721,446 97,227,181",
                "notext Lower only", "monitor false true -95.5 dB", "hits panel- 3",
                # Mute, attenuate to minimum, then clear MONO to recover controls.
                "click @700,321", "await controls ready", "monitor true true -95.5 dB",
                "hits panel- 2", "click @700,321", "controls idle",
                "wheel @700,190 -1 alt", "await controls ready", "monitor true true -INF",
                "hits panel- 1", "click @130,442", "controls idle",
                "click @721,446", "await controls ready", "fill @721,446 17,22,28",
                "monitor true false -INF", "hits panel- 3", "notext Verified on the panel",
                # Selecting HP leaves MON mute available. Raising HP requires
                # a physical ceiling, and sends cannot start above HP minimum.
                "echo hp-focus", "await text -74.0 dB", "await hits panel- 2",
                "text 38 dB", "notext Device limit",
                "key tab", "key up", "text -74.0 dB", "controls idle",
                "key down", "await text -74.5 dB", "await controls ready", "echo hp-limit",
                "await controls ready", "await fill @28,78 97,227,181", "key up",
                "await text -74.0 dB", "await controls ready", "notext Up to", "hits panel- 2",
                "drag @846,423 0 -45", "controls idle", "text -74.0 dB",
                "echo hp-live", "await monitor false false -28.0 dB",
                "await controls ready", "hits panel- 5",
                "wheel @846,423 -1 alt", "await text -76.0 dB", "await controls ready",
                "wheel @846,423 1 alt", "await text -74.0 dB", "await controls ready", "notext Up to",
                "monitor false false -28.0 dB",
                "echo line-permission", "await hits panel- 10", "text 38 dB", "text 39 dB",
                "fill @267,79 97,227,181", "drag @130,170 0 -45", "controls idle",
                "drag @130,170 0 45", "await controls ready", "text 37 dB",
                "drag @130,170 0 -45", "await controls ready", "text 38 dB",
                "click @310,386", "await controls ready", "fill @310,386 54,65,77",
                "click @400,354", "await controls ready", "fill @400,354 54,65,77",
                # The owner's 10 dB ceiling has no corresponding gain key.
                "echo line-min", "await text 10 dB", "text 38 dB", "await hits panel- 9",
                "drag @350,170 0 -45", "controls idle", "notext Target",
            ]
        else:
            lines += [
                "await controls ready", "hits panel- 13", "notext Lower only",
                # A direct send removes the bench grants. A knob that can
                # only attenuate must be inactive at the minimum level.
                "click @130,442", "await controls ready", "hits panel- 3",
                "drag @700,190 0 -45", "controls idle", "monitor true false -INF",
                "click @130,442", "await controls ready", "hits panel- 13",
                "drag @846,423 0 -45", "text -74.0 dB", "controls idle",
                "drag @846,423 0 75", "await controls ready", "text MIN", "hits panel- 15",
                "notext Up to", "drag @846,423 0 -45", "await controls ready",
                "notext Lower only", "notext Up to", "text -90.0 dB", "hits panel- 13",
                "drag @846,423 0 75", "await controls ready", "text MIN", "hits panel- 15",
                # Clear HP knob focus so Tab starts on input 1's MIC selector.
                # Only this MIC's source, pad and gain remain available.
                "key escape", "key tab", "key enter", "await controls ready", "hits panel- 3",
                "fill @86,290 97,227,181",
                "drag @130,170 0 45", "await controls ready", "text 38 dB",
                "drag @130,170 0 -45", "await controls ready", "notext 38 dB",
                "click @130,322", "controls idle", "text 48V",
                "click @180,386", "await controls ready", "fill @180,386 97,227,181",
                "click @180,386", "await controls ready", "fill @180,386 54,65,77",
                "click @176,290", "await controls ready", "hits panel- 15",
                "click @306,290", "await controls ready", "hits panel- 3", "fill @306,290 97,227,181",
                "click @396,290", "await controls ready", "hits panel- 15",
                # Link only matched inputs. Both strips refer to a single
                # pair operation and either side can release it.
                "click @310,386", "await controls ready", "fill @310,386 54,65,77",
                "click @400,354", "await controls ready", "fill @400,354 54,65,77",
                "click @88,354", "await controls ready", "fill @88,354 97,227,181",
                "fill @308,354 97,227,181", "hits panel- 1",
                "click @308,354", "await controls ready", "fill @308,354 54,65,77",
                # Use one readout through drag, release and hardware confirmation.
                "press @130,170", "move @130,107", "text 40 dB", "notext Target",
                "release", "text 40 dB", "hits panel- 0", "await controls ready", "text 40 dB",
                "drag @350,170 0 45", "await controls ready", "text 38 dB",
                "click @180,386", "controls idle", "text Mic pad", "fill @180,386 17,22,28",
                "click @130,322", "controls idle", "text 48V", "fill @130,322 17,22,28",
                "click @535,446", "await controls ready", "fill @535,446 255,202,109",
                "click @721,446", "await controls ready", "fill @721,446 97,227,181",
                "notext Verified on the panel",
            ]
        script.write_text("\n".join(lines) + "\n")
        gui = await asyncio.create_subprocess_exec(
            Path(CONSOLE).resolve(strict=True), "--panel", "--engine", f"127.0.0.1:{port}",
            "--monitor-socket", session.path, "--drive", script,
            *(["--desktop-session"] if desktop else []),
            env=dict(PATH="/usr/bin:/bin", HOME=str(folder), XDG_RUNTIME_DIR=str(folder)),
            cwd=folder, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        try:
            if desktop:
                ready = dict(phase="ready", id=1)
                if input_fx:
                    ready.update(rate=48000, input_selected=True, output_selected=True,
                                 volume=100, muted=False, daw_dynamic=True, active=True,
                                 input_fx=[dict(active=mode, mode="rec" if mode else "mon",
                                                bypassed=False, choices=INPUT_CHOICES, reason=None)
                                           for mode in ("1176-rec", None)])
                    if manual_phantom:
                        for item in ready["input_fx"]:
                            item.update(active=None, mode="mon", limit=4, slots=[])
                gui.stdin.write((json.dumps(ready) + "\n").encode())
                await gui.stdin.drain()
                if manual_phantom:
                    await asyncio.wait_for(gui.stdout.readuntil(b"powered\n"), 10)
                    assert writes == [("phantom1", 1)]
                    result = await cli(session, port, "--socket", session.path, "1", "48v", "off", verb="input")
                    assert result[0] == 0, result
                if mic_gain:
                    await asyncio.wait_for(gui.stdout.readuntil(b"moved\n"), 10)
                    moved.set()
                    await asyncio.wait_for(gui.stdout.readuntil(b"held\n"), 10)
                    assert writes[:2] == [("micgain1", 38), ("micgain1", 48)]
                    await asyncio.wait_for(gui.stdout.readuntil(b"physical\n"), 10)
                    assert source.current["hp1_level_raw"] == 92
                    source.applied = dict(source.current, hp1_level_raw=68, hp1_level_tapered=monitor_hw_to_tapered(68))
                    session.observer.refresh_panel()
                if relays and not manual_phantom and preamp_focus is None:
                    await asyncio.wait_for(gui.stdout.readuntil(b"parked\n"), 10)
                    assert not writes
                    source.applied = line.copy()
                    session.observer.refresh_panel()
                if preamp_edits and not relays:
                    await asyncio.wait_for(gui.stdout.readuntil(b"unlinked\n"), 10)
                    assert source.current == line
                    source.applied = dict(line, preamp_0_micline=False)
                    session.observer.refresh_panel()
                if managed:
                    if not desktop3:
                        await asyncio.wait_for(gui.stdout.readuntil(b"silent\n"), 10)
                elif bench:
                    await asyncio.wait_for(gui.stdout.readuntil(b"linking\n"), 10)
                    assert source.applied is None
                    linked = dict(preamp_0_link=True, preamp_1_link=True, preamp_1_gain=41,
                                  front_panel_focus="unset", front_panel_input=1,
                                  direct_monitor="input2")
                    source.applied = linked
                    await asyncio.wait_for(gui.stdout.readuntil(b"linked\n"), 10)
                    source.applied["preamp_1_link"] = False
                else:
                    await asyncio.wait_for(gui.stdout.readuntil(b"low\n"), 10)
                    assert source.state == (0, False)
                    source.applied = hp_min.copy()
                    source.state = (32, False)
                    await asyncio.wait_for(gui.stdout.readuntil(b"changing\n"), 10)
                    assert source.state == (32, False)
                    source.applied = hp_min.copy()
                    source.state = (20, False)
                    await asyncio.wait_for(gui.stdout.readuntil(b"moving\n"), 10)
                    assert source.state == (0, False)
                    source.applied = hp_min.copy()
                    source.gain = 38
                    await asyncio.wait_for(gui.stdout.readuntil(b"hp-focus\n"), 15)
                    source.applied = dict(source.current, front_panel_focus="headphone",
                                          hp1_level_raw=44, hp1_level_tapered=monitor_hw_to_tapered(44))
                    await asyncio.wait_for(gui.stdout.readuntil(b"hp-limit\n"), 10)
                    assert source.current["hp1_level_raw"] == 43
                    source.hp_ceiling = 44
                    source.applied["front_panel_focus"] = "unset"
                    source.applied["front_panel_input"] = 0
                    await asyncio.wait_for(gui.stdout.readuntil(b"hp-live\n"), 10)
                    # Preserve the physical HP limit while playing on MON
                    # with the front panel now selecting a preamp.
                    source.applied = dict(source.current, front_panel_focus="unset", front_panel_input=0,
                                          monitor_level_raw=136,
                                          monitor_level_tapered=monitor_hw_to_tapered(136),
                                          monitor_mute=False)
                    await asyncio.wait_for(gui.stdout.readuntil(b"line-permission\n"), 10)
                    assert source.state == (136, False)
                    assert source.current["hp1_level_raw"] == 44
                    session.line_permission = folder / "line-controls"
                    session.line_permission.touch()
                    source.line_ceiling = (38, 39)
                    source.applied = dict(source.current, front_panel_focus="unset", front_panel_input=1,
                                          monitor_level_raw=0, monitor_level_tapered=0.0,
                                          monitor_mute=True,
                                          hp1_level_raw=0, hp1_level_tapered=0.0)
                    await asyncio.wait_for(gui.stdout.readuntil(b"line-min\n"), 10)
                    source.line_ceiling = (38, 10)
                    source.applied = dict(source.current, preamp_1_gain=10)
            assert await asyncio.wait_for(gui.wait(), 30) == 0
            if manual_phantom:
                assert writes == [("phantom1", 1), ("phantom1", 0), ("phantom2", 1), ("phantom2", 0)]
                assert not session.invalid and not any(source.current[f"preamp_{i}_48v"] for i in range(2))
            elif relays:
                assert source.current == line and not session.invalid
                assert writes == [(op + n, value) for n in ("1", "2") for op, value in (
                    ("micline", 0), ("micgain", 48), ("micgain", 47),
                    ("micpad", 1), ("micpad", 0), ("micline", 1))]
            elif mic_gain:
                assert source.state == (0, True) and source.direct == "off" and not session.invalid
                assert source.current["front_panel_focus"] == "monitor"
                assert source.current["hp1_level_raw"] == 68
                assert source.current["preamp_0_gain"] == 36 and source.current["preamp_1_gain"] == 28
                assert [v for k, v in writes if k == "micgain1"].count(48) == 1
                assert {k for k, _ in writes} == {"micgain1", "gain2", "hp"}
            elif mic_controls:
                assert source.state == (118, True) and source.direct == "off" and not session.invalid
                assert source.current["hp1_level_raw"] == 162
                for i, gain in enumerate((65, 40)):
                    key = f"preamp_{i}_"
                    assert source.current[key + "gain"] == gain and source.current[key + "pad"]
                    assert source.current[key + "lowcut"] is (i == 0)
                    assert source.current[key + "phase"] is (i == 0)
                    assert not source.current[key + "micline"] and not source.current[key + "48v"]
            elif source_switch:
                assert source.state == (0, True) and source.direct == "off" and not session.invalid
                assert source.current["hp1_level_raw"] == 1
                assert source.current["front_panel_focus"] == "monitor"
                assert source.current["preamp_1_gain"] == 40
                assert all(source.current[f"preamp_{i}_micline"] for i in range(2))
            elif preamp_edits:
                assert source.current == dict(line, preamp_0_micline=False, preamp_0_gain=40,
                                              preamp_0_lowcut=True, preamp_0_phase=True)
                assert not session.invalid
            elif desktop3:
                assert source.state == (166, True) and source.direct == "input2" and not session.invalid
                assert not source.current["monitor_dim"] and source.current["monitor_mono"]
                assert source.current["hp1_level_raw"] == 192 and source.current["preamp_0_gain"] == 65
                assert source.current["preamp_1_gain"] == 10
                assert not source.current["preamp_1_lowcut"] and not source.current["preamp_1_phase"]
                assert [session._mix_state(b) for b in session.observer.profile.inputs] == [
                    (True, True), (True, False)]
            elif managed:
                assert source.direct == "off" and not session.invalid
                assert [session._mix_state(b) for b in session.observer.profile.inputs] == [
                    (True, True), (False, False)]
            elif desktop and bench:
                assert source.applied is linked
                assert source.state == (0, True) and source.direct == "off"
            elif desktop:
                assert source.direct == "off" and source.state == (0, True)
                assert not source.current["monitor_dim"] and not source.current["monitor_mono"]
                assert source.current["hp1_level_raw"] == 0
                assert not source.current["preamp_1_lowcut"] and not source.current["preamp_1_phase"]
                assert source.current["preamp_0_gain"] == 38
                assert not source.current["preamp_0_pad"]
            else:
                assert source.state == (0, True) and source.direct == "off"
                assert source.current["hp1_level_raw"] == 0
                assert source.current["preamp_0_gain"] == 40
                assert source.current["preamp_1_gain"] == 38
                assert source.current["monitor_dim"] and source.current["monitor_mono"]
        finally:
            if gui.returncode is None:
                gui.terminate()
                await gui.wait()


@unittest.skipUnless(sys.platform.startswith("linux") and CONSOLE and os.getuid() != 0,
                     "set OA_TEST_UACONSOLE to the built Linux Console as a desktop user")
class MonitorConsole(unittest.TestCase):
    def test_desktop_manual_phantom_with_cli_and_empty_chains(self):
        asyncio.run(runtime_console(desktop=True, bench=False, managed=True, desktop3=True,
                                    source_switch=True, mic_controls=True, preamp_edits=True,
                                    manual_phantom=True, input_fx=True))

    def test_desktop_guarded_relays_follow_live_mic_gain(self):
        for selected in (None, 0, 1, "headphone"):
            with self.subTest(preamp_focus=selected):
                asyncio.run(runtime_console(desktop=True, bench=False, managed=True, desktop3=True,
                                            source_switch=True, mic_controls=True, preamp_edits=True,
                                            preamp_focus=selected))

    def test_desktop_live_gain_only_on_mic_with_monitor_selected(self):
        asyncio.run(runtime_console(desktop=True, bench=False, managed=True, desktop3=True, mic_gain=True))

    def test_desktop_mic_edits_while_headphones_are_up(self):
        asyncio.run(runtime_console(desktop=True, bench=False, managed=True, desktop3=True, mic_controls=True))

    def test_desktop_source_selection_on_each_channel(self):
        asyncio.run(runtime_console(desktop=True, bench=False, managed=True, desktop3=True, source_switch=True))

    def test_desktop_stereo_line_link_and_independent_mic_edits(self):
        asyncio.run(runtime_console(desktop=True, bench=False, managed=True, desktop3=True, preamp_edits=True))

    def test_normal_desktop_controls_at_actual_listening_levels(self):
        asyncio.run(runtime_console(desktop=True, bench=False, managed=True, desktop3=True))

    def test_independent_input_monitoring_and_mute(self):
        asyncio.run(runtime_console(desktop=True, bench=False, managed=True))

    def test_insert_menu_keeps_monitoring_and_mute_independent(self):
        asyncio.run(runtime_console(desktop=True, bench=False, managed=True, input_fx=True))

    def test_runtime_desktop_controls(self):
        asyncio.run(runtime_console(desktop=True, bench=False))

    def test_runtime_desktop_rejects_bench(self):
        asyncio.run(runtime_console(desktop=True, bench=True))

    def test_runtime_bench_controls(self):
        asyncio.run(runtime_console(desktop=False, bench=True))

    def test_desktop_playback(self):
        asyncio.run(desktop(False))

    def test_desktop_recording(self):
        asyncio.run(desktop(True))

    def test_desktop_interruption_and_stalled_observer(self):
        asyncio.run(desktop(False, interrupted=True))

    def test_direct_on_then_off(self):
        exercise(False, direct=True)

    def test_success_and_session_end(self):
        exercise(False)

    def test_refused(self):
        exercise(True)

    def test_interrupted(self):
        exercise(True, disconnect=True)

    def test_idle_end(self):
        exercise(False, idle=True)


if __name__ == "__main__":
    result = unittest.main(exit=False).result
    if os.environ.get("OA_REQUIRE_MONITOR_TEST") == "1" and (result.skipped or not result.testsRun):
        raise SystemExit("the monitor tests require an unprivileged Linux user")
    sys.exit(0 if result.wasSuccessful() else 1)
