"""Twin MkII output requests using a synthetic observer and local socket peer."""

import asyncio
import json
import os
import socket
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from test_oa_daemon_client import TOOL, client, dispatch, observer


BEFORE = "a" * 32
AFTER = "b" * 32
KEYS = " outputs level mute hp dim mono"
MON = "/devices/0/outputs/4"
HP = "/devices/0/outputs/5"
START = 123_000_000_000
DEADLINE = 125_000_000_000


@pytest.fixture
def output_offer(observer, tmp_path):
    if os.getuid() == 0:
        pytest.skip("local outputs require an unprivileged user")
    grant = dict(type="string", value=BEFORE + KEYS, panel_control=True,
                 panel_backend="twin-mkii-outputs-v1", readonly=True)
    path = "/devices/0/PanelControls"
    observer.state.add_runtime_property(path, grant)
    observer.state.get_prop_dict(path).update(grant)
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(str(tmp_path / "out.sock"))
        os.chmod(listener.getsockname(), 0o600)
        listener.listen()
        listener.settimeout(2)
        yield listener, observer.state.get_prop_dict(path)


@pytest.mark.parametrize("key,setting,field,start,target,prop,result", [
    ("level", "-96", "monitor_level_raw", 1, 0, MON + "/CRMonitorLevel", -96.0),
    ("level", "0", "monitor_level_raw", 1, 192, MON + "/CRMonitorLevel", 0.0),
    ("hp", "-72.5", "hp1_level_raw", 44, 47, HP + "/CRMonitorLevel", -72.5),
    ("mute", "on", "monitor_mute", 0, 1, MON + "/Mute", True),
    ("mute", "off", "monitor_mute", 1, 0, MON + "/Mute", False),
    ("dim", "on", "monitor_dim", 0, 1, MON + "/DimOn", True),
    ("dim", "off", "monitor_dim", 1, 0, MON + "/DimOn", False),
    ("mono", "on", "monitor_mono", 0, 1, MON + "/MixToMono", True),
    ("mono", "off", "monitor_mono", 1, 0, MON + "/MixToMono", False),
])
def test_output_absolute_request_confirmed(client, monkeypatch, capsys, observer, output_offer,
                                           key, setting, field, start, target, prop, result):
    from hardware import monitor_hw_to_tapered

    listener, grant = output_offer
    lines = []
    commands = []
    values = observer.source.sample[0]
    values[field] = bool(start) if type(result) is bool else start
    if key == "level":
        values["monitor_level_tapered"] = monitor_hw_to_tapered(start)
    observer.refresh_panel()
    monkeypatch.setattr(client, "output_now_ns", lambda: START)

    def owner():
        with listener.accept()[0] as peer:
            peer.settimeout(2)
            with peer.makefile("rb") as stream:
                lines.append(stream.read())
            values[field] = result if type(result) is bool else target
            if key == "level":
                values["monitor_level_tapered"] = monitor_hw_to_tapered(target)
            grant["value"] = AFTER + KEYS
            observer.refresh_panel()
            peer.sendall(b"applied " + AFTER.encode() + b" " + lines[0])

    def progress(command):
        commands.append(command)
        if command == "subscribe /MeterPulse/value" or command.endswith("&func_id=2"):
            observer.refresh_panel()

    worker = threading.Thread(target=owner, daemon=True)
    worker.start()
    code = dispatch(client, monkeypatch, observer, "panel", "--output", listener.getsockname(),
                    key, setting, "--json", after_send=progress)
    worker.join(2)
    assert lines == [f"{BEFORE} {key} {start} {target} {DEADLINE}\n".encode()]
    assert code == 0
    assert json.loads(capsys.readouterr().out) == {
        "device": "0", "result": "confirmed", "snapshot": {prop + "/value": result},
    }
    assert all(c.startswith(("get /?", "subscribe ")) for c in commands)
    assert commands[-1].endswith("&func_id=3")
    listener.setblocking(False)
    with pytest.raises(BlockingIOError):
        listener.accept()


def test_slow_output_endpoint_check_does_not_refresh_a_pending_turn(
        client, monkeypatch, capsys, observer, output_offer):
    listener, _ = output_offer
    clock = [START]
    monkeypatch.setattr(client, "output_now_ns", lambda: clock[0])
    check = client.output_socket_path

    def slow_check(path):
        clock[0] += 250_000_000
        return check(path)

    monkeypatch.setattr(client, "output_socket_path", slow_check)
    received = []

    def sink():
        with listener.accept()[0] as peer:
            peer.settimeout(2)
            received.append(peer.recv(128))

    def progress(command):
        if command == "subscribe /MeterPulse/value":
            observer.refresh_panel()

    worker = threading.Thread(target=sink, daemon=True)
    worker.start()
    code = dispatch(client, monkeypatch, observer, "panel", "--output", listener.getsockname(),
                    "hp", "0", "--json", after_send=progress)
    worker.join(2)
    assert received == [b""]
    assert code == 1
    assert json.loads(capsys.readouterr().out)["result"] == "unavailable"


@pytest.mark.parametrize("scenario,status", [
    ("declined", "declined"), ("changed", "changed"), ("lost", "unknown"),
    ("bad echo", "unknown"), ("extra bytes", "unknown"), ("old nonce", "unknown"), ("late", "unknown"),
    ("wrong readback", "unknown"), ("wrong grant", "unknown"), ("withdrawn", "unknown"),
    ("stalled", "unknown"), ("superseded", "unknown"),
])
def test_output_failure_never_retries(client, monkeypatch, capsys, observer, output_offer,
                                      scenario, status):
    listener, grant = output_offer
    requests = []

    def owner():
        with listener.accept()[0] as peer:
            peer.settimeout(2)
            with peer.makefile("rb") as stream:
                line = stream.read()
            requests.append(line)
            if scenario in ("declined", "changed"):
                peer.sendall(scenario.encode() + b" " + line)
            elif scenario != "lost":
                observer.source.sample[0]["monitor_mute"] = scenario != "wrong readback"
                grant["value"] = {
                    "old nonce": BEFORE + KEYS, "wrong grant": "c" * 32 + KEYS, "withdrawn": "",
                }.get(scenario, AFTER + KEYS)
                observer.refresh_panel()
                nonce = BEFORE if scenario == "old nonce" else AFTER
                if scenario == "bad echo":
                    line = line.replace(b" mute ", b" mono ")
                if scenario == "extra bytes":
                    line += b"\n"
                peer.sendall(b"applied " + nonce.encode() + b" " + line)

    def progress(command):
        if command == "subscribe /MeterPulse/value":
            observer.refresh_panel()
        elif command.endswith("&func_id=2") and scenario != "stalled":
            if scenario == "superseded":
                # Another physical change can leave the target value intact.
                grant["value"] = "c" * 32 + KEYS
            observer.refresh_panel()

    observer.source.sample[0]["monitor_mute"] = False
    observer.refresh_panel()
    clock = [START]
    monkeypatch.setattr(client, "output_now_ns", lambda: clock[0])
    if scenario == "late":
        recv = socket.socket.recv

        def delayed_eof(peer, *args):
            part = recv(peer, *args)
            if not part:
                # The CLI's four-second default must not extend the wire deadline.
                clock[0] = DEADLINE + 500_000_000
            return part

        monkeypatch.setattr(socket.socket, "recv", delayed_eof)
    worker = threading.Thread(target=owner, daemon=True)
    worker.start()
    code = dispatch(client, monkeypatch, observer, "panel", "--output", listener.getsockname(),
                    "mute", "on", "--json", after_send=progress)
    worker.join(2)
    assert requests == [f"{BEFORE} mute 0 1 {DEADLINE}\n".encode()]
    assert code == 1
    assert json.loads(capsys.readouterr().out) == {"device": "0", "result": status, "snapshot": {}}
    listener.setblocking(False)
    with pytest.raises(BlockingIOError):
        listener.accept()


@pytest.mark.parametrize("scenario", [
    "public directory", "public endpoint", "legacy", "bad keys", "other offer", "wrong model",
    "missing marker", "bad switch", "duplicate monitor", "no heartbeat", "no-op", "other uid",
])
def test_output_requires_explicit_private_fresh_owner(
        client, monkeypatch, capsys, observer, output_offer, tmp_path, scenario):
    listener, grant = output_offer
    state = observer.state
    observer.source.sample[0]["monitor_mute"] = scenario == "no-op"
    observer.refresh_panel()
    if scenario == "public directory":
        tmp_path.chmod(0o750)
    elif scenario == "public endpoint":
        os.chmod(listener.getsockname(), 0o660)
    elif scenario == "legacy":
        grant["panel_mute_only"] = False
    elif scenario == "bad keys":
        grant["value"] += " gain"
    elif scenario == "other offer":
        state.add_runtime_property("/devices/0/PanelMonitorOffer",
                                   dict(type="string", value="", readonly=True))
    elif scenario == "wrong model":
        state.get_prop_dict("/devices/0/DeviceTypeID")["value"] = "Apollo x4"
    elif scenario == "missing marker":
        state.get_prop_dict(MON + "/Mute").pop("panel_readback")
    elif scenario == "bad switch":
        state.get_prop_dict(MON + "/Mute")["type"] = "int"
    elif scenario == "duplicate monitor":
        state.get_prop_dict(HP + "/IOType")["value"] = "Monitor"
    elif scenario == "other uid":
        monkeypatch.setattr(client, "struct", SimpleNamespace(unpack=lambda *_: (1, os.getuid() + 1, 1)))

    def progress(command):
        if command == "subscribe /MeterPulse/value" and scenario != "no heartbeat":
            observer.refresh_panel()

    assert dispatch(client, monkeypatch, observer, "panel", "--output", listener.getsockname(),
                    "mute", "on", "--json", after_send=progress) == 1
    assert json.loads(capsys.readouterr().out)["result"] == "unavailable"
    listener.setblocking(False)
    if scenario == "other uid":
        with listener.accept()[0] as peer:
            assert peer.recv(1) == b""
    else:
        with pytest.raises(BlockingIOError):
            listener.accept()


@pytest.mark.parametrize("options", [
    ["--output", "relative.sock", "level", "-6"],
    ["--output", "/owner.sock", "level", "-96.5"],
    ["--output", "/owner.sock", "level", "-6.25"],
    ["--output", "/owner.sock", "hp", "0.5"],
    ["--output", "/owner.sock", "hp", "nan"],
    ["--output", "/owner.sock", "mute", "true"],
    ["--output", "/owner.sock", "dim", "OFF"],
    ["--output", "/owner.sock", "mono", "1"],
    ["--output", "/owner.sock", "gain", "on"],
    ["--output", "/owner.sock", "mute", "on", "--mute-on", "/older.sock"],
    ["--output", "/owner.sock", "mute", "on", "--output", "/owner.sock", "dim", "on"],
    ["--output", "/owner.sock", "mute", "on", "--watch"],
    ["--output", "/owner.sock", "mute", "on", "--meters"],
    ["--output", "/owner.sock", "mute", "on", "--device", "1"],
])
def test_output_invalid_actions_rejected_before_connection(client, monkeypatch, options):
    monkeypatch.setattr(client, "Conn", lambda *_: pytest.fail("unexpected connection"))
    with pytest.raises(SystemExit) as exc:
        client.main(["panel", *options])
    assert exc.value.code == 2


@pytest.mark.parametrize("engine,console", [
    pytest.param(False, False, id="cli-compat"),
    pytest.param(True, False, id="cli-engine"),
    pytest.param(False, True, id="console-compat"),
    pytest.param(True, True, id="console-engine"),
    pytest.param(True, "artwork", id="artwork-engine"),
    pytest.param(True, "override", id="manual-engine"),
])
def test_output_round_trip_with_live_fake_observer(observer, tmp_path, engine, console):
    from panel_outputs import PanelOutputs
    from hardware import monitor_hw_to_tapered

    if os.getuid() == 0:
        pytest.skip("local outputs require an unprivileged user")
    console_var = "OA_TEST_PANEL_LOCAL" if engine else "OA_TEST_PANEL_COMPAT"
    if console and not os.getenv(console_var):
        pytest.skip(f"set {console_var} to the matching Console binary")
    source = observer.source
    values, meters = source.sample
    values.update(preamp_0_48v=False, preamp_1_48v=False, preamp_0_link=False, preamp_1_link=False)
    if console == "artwork":
        values.update(monitor_level_raw=32, monitor_level_tapered=monitor_hw_to_tapered(32))
    if console == "override":
        values.update(monitor_level_raw=4, monitor_level_tapered=monitor_hw_to_tapered(4))
    source.generation = 0
    source.outputs_since = source.manual_generation = 1
    writes = []
    path = tmp_path / "out.sock"
    sampled = asyncio.Event()
    actions = [("hp", "-72.5", HP + "/CRMonitorLevel", -72.5, (5, 47))]
    if engine and not console:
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

    async def run_client(*cmd, env=None):
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env)
        try:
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
            field = {1: "monitor_level_raw", 2: "monitor_mute", 5: "hp1_level_raw",
                     6: "monitor_dim", 7: "monitor_mono"}[operation]
            values[field] = bool(target) if operation in (2, 6, 7) else target
            if operation == 1:
                if console == "override":
                    # The physical knob moves after the driver's confirmation
                    # but before the daemon's next read. It must win.
                    source.manual_generation = source.generation + 1
                    target = values["monitor_level_raw"] = 2
                values["monitor_level_tapered"] = monitor_hw_to_tapered(target)
            source.outputs_since = source.generation + 1

        def write(operation, target, generation, deadline):
            writes.append((operation, target, generation, deadline))
            asyncio.run_coroutine_threadsafe(finish_write(operation, target), loop).result(timeout=2)
            return True

        async with PanelOutputs(observer, path, write, engine=engine) as owner:
            service = asyncio.create_task(observer.start())
            try:
                while observer.server is None or not owner.server.is_serving():
                    await asyncio.sleep(.01)
                port = str(observer.server.sockets[0].getsockname()[1])
                cli = (["--engine-socket", path, "panel", "--set-output"] if engine else
                       ["--host", "127.0.0.1", "--port", port, "panel", "--output", path])
                for key, setting, prop, value, _ in actions:
                    out = await run_client(sys.executable, "-B", TOOL, *cli, key, setting, "--json")
                    assert json.loads(out) == {
                        "device": "0", "result": "confirmed", "snapshot": {prop + "/value": value},
                    }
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
                    env = dict(os.environ, XDG_CONFIG_HOME=str(tmp_path / "config"),
                               CONSOLE_RESOURCES=str(TOOL.parent.parent /
                                                     "console-rs/tools/drive/fixtures/panel"))
                    await run_client(os.environ[console_var], "--engine-socket", path, "--writes",
                                     "--layout", "console", "--drive", script, env=env)
                elif console:
                    script = tmp_path / "outputs.drive"
                    if engine:
                        hits = "\n".join(f"await hits panel:{name} 1" for name in
                                         ("Level", "Headphones(1)", "Dim", "Mute", "Mono"))
                        args = ["--engine-socket", path, "--writes", "--layout", "panel"]
                        env = dict(os.environ, XDG_CONFIG_HOME=str(tmp_path / "config"),
                                   CONSOLE_RESOURCES=str(TOOL.parent.parent /
                                                         "console-rs/tools/drive/fixtures/panel"))
                    else:
                        hits = "await hits panel- 5"
                        args = ["--panel", "--engine", f"127.0.0.1:{port}", "--monitor-socket", path]
                        env = None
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
                    await run_client(os.environ[console_var], *args, "--drive", script, env=env)
            finally:
                service.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await service

    asyncio.run(asyncio.wait_for(check(), 20 if console else 5))
    changes = [(op, target) for op, target, _, _ in writes]
    if console == "artwork":
        assert changes == [(5, 47), (1, 30), (7, 0), (2, 1)]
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
