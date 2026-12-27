# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the actual observer, socket and CLI against synthetic panel samples."""
import asyncio
import json
import os
from pathlib import Path
import signal
import sys
import tempfile

import pytest

from panel_fixture import CLI, Panel, cli, running, wait
import panel_monitor as mon
from ua_mixer_daemon import PanelObserver


async def request(path, data):
    reader, writer = await asyncio.open_unix_connection(path)
    try:
        writer.write(data)
        writer.write_eof()
        await writer.drain()
        return await asyncio.wait_for(reader.read(128), 5)
    except ConnectionError:
        return b""
    finally:
        writer.close()


def test_refuse_shared_directory(tmp_path):
    async def run():
        folder = tmp_path / "shared"
        folder.mkdir()
        folder.chmod(0o755)
        with pytest.raises(RuntimeError, match="private"):
            async with mon.MonitorSession(None, folder / "mon.sock"):
                pytest.fail("accepted unsafe directory")
    asyncio.run(run())


unprivileged = pytest.mark.skipif(os.getuid() == 0, reason="only unprivileged sessions")


@unprivileged
@pytest.mark.parametrize("runtime", [False, True])
def test_local_endpoint_identifies_its_protocol(runtime):
    async def run():
        async with running(runtime=runtime) as (session, source, port):
            prop = session.observer.state.get_prop_dict(session.property_path)
            assert prop["panel_control"] is True
            assert prop["panel_backend"] == "twin-mkii-v1"
            assert prop["readonly"] and "panel_readback" not in prop
    asyncio.run(run())


@unprivileged
def test_direct_switch():
    async def run():
        async with running(direct=True) as (session, source, port):
            async def accept(index, authorize):
                authorize()
                source.direct = "changing"
                await asyncio.sleep(.1)
                source.direct = mon.DIRECT[index + 1][2]
                return True

            for channel, setting, target in mon.DIRECT_STEPS:
                step = asyncio.create_task(session.step(accept))
                await wait(lambda: session.offer)
                token = session.offer.encode() + b"\n"
                assert (await cli(session, port, "mute", "off"))[0] == 1
                args = ("--socket", session.path, "--input")
                assert (await cli(session, port, *args, str(3-channel), setting, verb="direct"))[0] == 1
                wrong = "off" if setting == "on" else "on"
                assert (await cli(session, port, *args, str(channel), wrong, verb="direct"))[0] == 1
                result, out, err = await cli(session, port, *args, str(channel), setting, verb="direct")
                assert not result and setting.upper() in out, (result, out, err)
                await step
                assert source.state == (0, True) and source.direct == target
                result, out, err = await cli(session, port, "--input", str(channel), "status", verb="direct")
                assert not result and f"Input {channel} monitor {setting.upper()}" in out
                assert not await request(session.path, token)
    asyncio.run(run())


@unprivileged
def test_direct_refuses_unmuted_or_unconfirmed():
    async def run():
        async with running(direct=True) as (session, source, port):
            async def unexpected(index, authorize):
                pytest.fail("unsafe direct request")

            source.state = (0, False)
            await wait(lambda: session.actual == (0, False, "off"))
            with pytest.raises(RuntimeError, match="initial MON"):
                await session.step(unexpected)
        async with running(direct=True) as (session, source, port):
            async def no_change(index, authorize):
                authorize()
                return True

            step = asyncio.create_task(session.step(no_change))
            await wait(lambda: session.offer)
            assert (await cli(session, port, "--socket", session.path, "--input", "1",
                              "on", verb="direct"))[0] == 1
            with pytest.raises(RuntimeError, match="target"):
                await step
    asyncio.run(run())


@unprivileged
def test_observer_cli(monkeypatch):
    async def run():
        async with running() as (session, source, port):
            calls = []

            async def accept(index, authorize):
                authorize()
                calls.append(index)
                source.state = mon.STATES[index + 1]
                await asyncio.sleep(.15)
                return True

            assert (await cli(session, port, "mute", "on"))[0] == 1
            old = b""
            for index, (action, value) in enumerate((
                    ("level", "-28"), ("mute", "on"), ("mute", "off"), ("level", "-22"))):
                step = asyncio.create_task(session.step(accept))
                await wait(lambda: session.offer)
                token = session.offer.encode() + b"\n"
                assert token != old
                if old:
                    assert not await request(session.path, old)
                else:
                    # An ordinary network write, even with the offer visible,
                    # cannot command this session.
                    with monkeypatch.context() as m:
                        m.setattr(mon, "_peer_uid", lambda writer: os.getuid() + 1)
                        assert not await request(session.path, token)
                    for verb in ("set", "post"):
                        reader, writer = await asyncio.open_connection("127.0.0.1", port)
                        try:
                            writer.write(f"{verb} {mon.OFFER}/value?func_id=17 true\0".encode())
                            while True:
                                msg = json.loads((await asyncio.wait_for(reader.readuntil(b"\0"), 2))[:-1])
                                if "error" in msg:
                                    assert "read-only" in str(msg["error"])
                                    break
                        finally:
                            writer.close()
                        assert session.offer.encode() + b"\n" == token
                    assert (await cli(session, port, "/devices/0/outputs/4/Mute/value",
                                      "true", verb="set"))[0] == 1
                    assert (await cli(session, port, "level", "-22"))[0] == 1
                    assert (await cli(session, port, "mute", "off"))[0] == 1
                    assert (await cli(session, port, "level", "nan"))[0] == 2
                    assert not await request(session.path, token + token)
                    assert not await request(session.path, b"x" + token[1:])
                    assert not calls
                code, out, err = await cli(session, port, action, value)
                assert code == 0 and "Verified MON" in out, (code, out, err)
                await step
                raw, muted = mon.STATES[index+1]
                assert f"{(raw-192)/2:.1f} dB" in out
                assert ("mute on" if muted else "mute off") in out
                assert calls == list(range(index+1)) and session.offer == ""
                assert not await request(session.path, token)
                old = token
            with pytest.raises(RuntimeError):
                await session.step(accept)
    asyncio.run(run())


@unprivileged
@pytest.mark.parametrize("failure", ["witness", "no_change", "freeze", "revert",
                                     "gain", "exception", "concurrent"])
def test_failed_proof_never_authorizes_another_step(failure):
    async def run():
        async with running() as (session, source, port):
            calls = []

            async def accept(index, authorize):
                authorize()
                calls.append(index)
                if failure == "exception":
                    raise RuntimeError("no device")
                if failure != "no_change":
                    source.state = mon.STATES[1]
                if failure == "freeze":
                    source.stalled = True
                await asyncio.sleep(.17)
                if failure == "gain":
                    source.gain += 1
                if failure == "revert":
                    source.state = mon.STATES[0]
                await asyncio.sleep(.12)
                return failure != "witness"

            step = asyncio.create_task(session.step(accept))
            await wait(lambda: session.offer)
            token = session.offer.encode() + b"\n"
            replies = await asyncio.gather(request(session.path, token), request(session.path, token))
            assert calls == [0]
            if failure == "concurrent":
                await step
                assert sorted(replies) == [b"", b"verified " + token]
            else:
                with pytest.raises(RuntimeError):
                    await step
                assert replies == [b"", b""]
                assert session.invalid
                with pytest.raises(RuntimeError):
                    await session.step(accept)
            assert calls == [0] and not session.offer
    asyncio.run(run())


@unprivileged
def test_withdraw_changed_or_expired_offer():
    async def run():
        async with running() as (session, source, port):
            step = asyncio.create_task(session.step(None, timeout=.2))
            await wait(lambda: session.offer)
            data = session.offer.encode() + b"\n"
            with pytest.raises(RuntimeError, match="expired"):
                await step
            assert not await request(session.path, data)
        async with running() as (session, source, port):
            step = asyncio.create_task(session.step(None))
            await wait(lambda: session.offer)
            source.state = mon.STATES[1]
            with pytest.raises(RuntimeError, match="changed"):
                await step
            assert not session.offer and session.invalid
    asyncio.run(run())


@unprivileged
@pytest.mark.parametrize("reason", ["timeout", "cancel", "observer", "instant", "push", "skip"])
def test_proof_lifetime(monkeypatch, reason):
    async def run():
        async with running() as (session, source, port):
            entered = asyncio.Event()
            draining = asyncio.Event()
            drained = asyncio.Event()

            async def accept(index, authorize):
                if reason == "skip":
                    return True
                authorize()
                source.state = mon.STATES[1]
                if reason == "instant":
                    return True
                entered.set()
                try:
                    await asyncio.sleep(10)
                except asyncio.CancelledError:
                    draining.set()
                    await asyncio.sleep(.02)
                    await asyncio.sleep(.02)
                    drained.set()
                    # A mistaken success after catching cancellation is invalid.
                    return True

            if reason == "timeout":
                monkeypatch.setattr(mon, "PROOF_TIME", .25)
            step = asyncio.create_task(session.step(accept))
            await wait(lambda: session.offer)
            if reason == "push":
                def fail(*args):
                    if args == (mon.OFFER, ""):
                        raise RuntimeError("publisher failed")
                monkeypatch.setattr(session.observer, "_push_to_clients", fail)
            reply = asyncio.create_task(request(session.path, session.offer.encode() + b"\n"))
            if reason in ("cancel", "observer"):
                await asyncio.wait_for(entered.wait(), 2)
                if reason == "cancel":
                    step.cancel()
                    await asyncio.wait_for(draining.wait(), 2)
                    step.cancel()
                    assert not session.idle.is_set()
                else:
                    source.observer_task.cancel()
            if reason == "instant":
                await step
                assert (await reply).startswith(b"verified ")
            else:
                with pytest.raises(asyncio.CancelledError if reason == "cancel" else RuntimeError):
                    await step
                assert not await reply
                assert session.invalid
                if reason in ("observer", "timeout", "cancel"):
                    assert drained.is_set()
            assert not session.busy and not session.offer and session.idle.is_set()
    asyncio.run(run())


@unprivileged
def test_pending_shutdown_and_failed_cli():
    async def run():
        async with running() as (session, source, port):
            step = asyncio.create_task(session.step(None))
            await wait(lambda: session.offer)
            session.close()
            with pytest.raises(RuntimeError):
                await step
        async with running() as (session, source, port):
            async def fail(index, authorize):
                authorize()
                return False
            step = asyncio.create_task(session.step(fail))
            await wait(lambda: session.offer)
            code, out, err = await cli(session, port, "level", "-28")
            assert code == 1 and not out and "Do not retry" in err
            with pytest.raises(RuntimeError):
                await step
    asyncio.run(run())


@unprivileged
def test_socket_startup_cleanup(tmp_path, monkeypatch):
    async def run():
        folder = tmp_path.resolve()
        folder.chmod(0o700)
        path = folder / "mon.sock"
        observer = PanelObserver(Panel(), 0, folder)
        path.write_text("already exists")
        with pytest.raises(OSError, match="confirming no session is running"):
            async with mon.MonitorSession(observer, path):
                pytest.fail("overwrote a file")
        assert path.read_text() == "already exists"
        path.unlink()

        def fail(*args):
            raise RuntimeError("initialization failed")

        monkeypatch.setattr(observer.state, "add_runtime_property", fail)
        with pytest.raises(RuntimeError, match="initialization failed"):
            async with mon.MonitorSession(observer, path):
                pytest.fail("unexpected start")
        assert observer.monitor is None and not path.exists()
    asyncio.run(run())


@unprivileged
@pytest.mark.parametrize("reason", ["repeat", "child", "moved", "stall", "late"])
def test_authorization_bound_to_task_and_state(reason, monkeypatch):
    async def run():
        async with running() as (session, source, port):
            sent = []

            async def accept(index, authorize):
                if reason == "repeat":
                    authorize()
                if reason == "child":
                    async def child():
                        authorize()
                    await asyncio.create_task(child())
                if reason == "moved":
                    source.state = mon.STATES[1]
                    await asyncio.sleep(.2)
                if reason == "stall":
                    source.stalled = True
                    await asyncio.sleep(.7)
                if reason == "late":
                    try:
                        await asyncio.sleep(1)
                    except asyncio.CancelledError:
                        pass
                authorize()
                sent.append(index)
                return True

            if reason == "late":
                monkeypatch.setattr(mon, "PROOF_TIME", .2)
            step = asyncio.create_task(session.step(accept))
            await wait(lambda: session.offer)
            assert not await request(session.path, session.offer.encode() + b"\n")
            with pytest.raises(RuntimeError):
                await step
            assert not sent and session.invalid
    asyncio.run(run())


@unprivileged
@pytest.mark.parametrize("proved", [False, True])
def test_cli_interrupt_reports_uncertainty(proved):
    async def run():
        async with running() as (session, source, port):
            accepted = asyncio.Event()
            finish = asyncio.Event()

            async def accept(index, authorize):
                authorize()
                accepted.set()
                await finish.wait()
                source.state = mon.STATES[1]
                return proved

            step = asyncio.create_task(session.step(accept))
            await wait(lambda: session.offer)
            args = [sys.executable, CLI, "--host", "127.0.0.1", "--port", str(port),
                    "--timeout", "4", "monitor", "--socket", session.path, "level", "-28"]
            proc = await asyncio.create_subprocess_exec(*args, stderr=asyncio.subprocess.PIPE)
            try:
                await asyncio.wait_for(accepted.wait(), 5)
                proc.send_signal(signal.SIGINT)
                _, err = await asyncio.wait_for(proc.communicate(), 4)
                assert proc.returncode == 1 and b"Do not retry" in err
            finally:
                finish.set()
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
            with pytest.raises(RuntimeError):
                await step
            assert session.invalid
            with pytest.raises(RuntimeError, match="unavailable"):
                await session.step(accept)
    asyncio.run(run())


@unprivileged
def test_exit_immediately_after_last_receipt():
    async def run():
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work).resolve()
            source = Panel()
            observer = PanelObserver(source, 0, folder)
            async with mon.MonitorSession(observer, folder / "mon.sock") as session:
                observing = asyncio.create_task(observer.observe())
                await wait(lambda: session.count)

                async def client():
                    await wait(lambda: session.offer)
                    token = session.offer.encode() + b"\n"
                    assert await request(session.path, token) == b"verified " + token

                async def prove(index, authorize):
                    authorize()
                    source.state = mon.STATES[1]
                    return True

                reply = asyncio.create_task(client())
                await session.step(prove)
            try:
                await reply
            finally:
                observing.cancel()
                await asyncio.gather(observing, return_exceptions=True)
    asyncio.run(run())


@unprivileged
@pytest.mark.skipif(not hasattr(asyncio, "timeout"), reason="requires nested timeouts")
def test_cancellation_during_inner_timeout():
    async def run():
        async with running() as (session, source, port):
            draining = asyncio.Event()
            resumed = asyncio.Event()
            stopped = asyncio.Event()

            async def accept(index, authorize):
                authorize()
                try:
                    async with asyncio.timeout(.05):
                        try:
                            await asyncio.sleep(10)
                        finally:
                            draining.set()
                            await asyncio.sleep(.2)
                except TimeoutError:
                    resumed.set()
                try:
                    await asyncio.sleep(10)
                finally:
                    stopped.set()

            step = asyncio.create_task(session.step(accept))
            await wait(lambda: session.offer)
            reply = asyncio.create_task(request(session.path, session.offer.encode() + b"\n"))
            await asyncio.wait_for(draining.wait(), 2)
            step.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(step, 2)
            assert resumed.is_set() and stopped.is_set() and session.invalid
            assert not await reply
    asyncio.run(run())


@unprivileged
def test_cancel_exit_during_active_proof():
    async def run():
        draining = asyncio.Event()
        entered = asyncio.Event()
        release = asyncio.Event()
        done = asyncio.Event()

        async def accept(index, authorize):
            authorize()
            entered.set()
            try:
                await asyncio.sleep(10)
            finally:
                draining.set()
                await release.wait()
                done.set()

        context = running()
        session, source, port = await context.__aenter__()
        step = asyncio.create_task(session.step(accept))
        await wait(lambda: session.offer)
        reply = asyncio.create_task(request(session.path, session.offer.encode() + b"\n"))
        await asyncio.wait_for(entered.wait(), 2)
        exiting = asyncio.create_task(context.__aexit__(None, None, None))
        try:
            await asyncio.wait_for(draining.wait(), 2)
            exiting.cancel()
            await asyncio.sleep(.05)
            assert session.path.exists() and not exiting.done() and not session.idle.is_set()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await exiting
        with pytest.raises(RuntimeError):
            await step
        assert done.is_set() and session.idle.is_set() and not session.path.exists()
        assert not await reply
    asyncio.run(run())


async def _interrupt_test():
    async with running() as (session, source, port):
        async def accept(index, authorize):
            authorize()
            os.kill(os.getpid(), signal.SIGINT)
            try:
                await asyncio.sleep(10)
            finally:
                os.kill(os.getpid(), signal.SIGINT)
                await asyncio.sleep(.15)
                assert session.path.exists() and not session.idle.is_set()
                print("drained")

        async def client():
            await wait(lambda: session.offer)
            assert not await request(session.path, session.offer.encode() + b"\n")

        reply = asyncio.create_task(client())
        try:
            await session.step(accept)
        finally:
            assert session.idle.is_set() and session.invalid
            await reply
            print("idle")


@unprivileged
def test_repeated_real_sigint():
    import subprocess
    child = subprocess.run([sys.executable, "-B", __file__], capture_output=True,
                           timeout=12, text=True)
    assert child.returncode == 0, child.stderr
    assert child.stdout.splitlines()[-3:] == ["drained", "idle", "cancelled"]


if __name__ == "__main__":
    try:
        asyncio.run(mon.run_supervised(_interrupt_test))
    except asyncio.CancelledError:
        print("cancelled")
