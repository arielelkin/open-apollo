# SPDX-License-Identifier: GPL-2.0-only
"""Observer startup, isolated backend selection and shutdown."""
import asyncio
import json
import sys

import pytest

import panel_readback as panel
import ua_mixer_daemon as daemon
from panel_fixture import TEXT


def test_observe_mode(monkeypatch):
    from unittest.mock import Mock

    runner = Mock()
    monkeypatch.setattr(daemon, "observe_panel", runner)
    monkeypatch.setattr(daemon, "make_backend", lambda *a: pytest.fail("opened a device"))
    monkeypatch.setattr(sys, "argv", ["daemon", "--observe-panel", "4"])
    daemon.main()
    runner.assert_called_once_with(4, daemon.DEFAULT_PORT)


@pytest.mark.parametrize("args", [["-1"], ["1", "--port", "0"], ["1", "--host", "example.invalid"]])
def test_bad_arguments(monkeypatch, args):
    monkeypatch.setattr(daemon, "observe_panel", lambda *a: pytest.fail("started an observer"))
    monkeypatch.setattr(sys, "argv", ["daemon", "--observe-panel", *args])
    with pytest.raises(SystemExit) as error:
        daemon.main()
    assert error.value.code == 2


def test_isolated_guard(monkeypatch, tmp_path):
    import hardware
    from unittest.mock import Mock

    path = tmp_path / "fake"
    path.touch()
    backend = hardware.HardwareBackend(str(path))
    monkeypatch.setattr(hardware, "PANEL_BDF", tmp_path / "parameter")
    for value in ("", "(null)", "10000:01:00.0", "unexpected", "0000:01:00.0"):
        hardware.PANEL_BDF.write_text(value)
        assert hardware.isolated_panel_probe() == (value not in ("", "(null)"))
    with monkeypatch.context() as m:
        opening = Mock(side_effect=AssertionError("opened test probe"))
        m.setattr(hardware.os, "open", opening)
        assert not backend.open()
        assert not backend.reopen()
        opening.assert_not_called()


@pytest.mark.parametrize("option", ["--preserve-hardware", "--usb"])
def test_daemon_rejects_pci_fallback(monkeypatch, option):
    monkeypatch.setattr(daemon, "isolated_panel_probe", lambda: True)
    if option == "--usb":
        monkeypatch.setattr(daemon, "hardware_usb", None)
    monkeypatch.setattr(daemon, "make_backend", lambda *a: pytest.fail("opened test probe"))
    monkeypatch.setattr(sys, "argv", ["daemon", option])
    with pytest.raises(SystemExit) as error:
        daemon.main()
    assert error.value.code == 2


def test_isolated_pci_probe_allows_explicit_usb(monkeypatch):
    class SelectedUSB(Exception):
        pass

    def select_usb(**kwargs):
        raise SelectedUSB

    monkeypatch.setattr(daemon, "isolated_panel_probe", lambda: True)
    monkeypatch.setattr(daemon.hardware_usb, "HardwareUSB", select_usb)
    monkeypatch.setattr(daemon, "HardwareBackend", lambda *a, **k: pytest.fail("PCI backend"))
    monkeypatch.setattr(sys, "argv", ["daemon", "--usb"])
    with pytest.raises(SelectedUSB):
        daemon.main()


@pytest.mark.parametrize("detached", [False, True])
def test_observer_server_stops_on_loss(tmp_path, monkeypatch, detached):
    """Cover startup and teardown with a subscriber that never reads."""
    class Synthetic:
        model = "apollo-twin-mkii"
        lost = False

        def poll(self):
            if self.lost:
                raise ValueError("device lost")
            return panel.decode(TEXT)[1:]

    monkeypatch.setattr(daemon, "HardwareBackend", lambda *a: pytest.fail("device open"))
    monkeypatch.setattr(daemon, "make_meter", lambda *a: pytest.fail("audio stream"))
    monkeypatch.setattr(daemon.MixerDaemon, "_push_defaults_to_hardware",
                        lambda *a: pytest.fail("hardware init"))
    source = Synthetic()
    # Build the model before timing the asynchronous server lifecycle.
    # Loading the full map is synchronous and unrelated to socket shutdown.
    observer = daemon.PanelObserver(source, 0, tmp_path)

    async def run():
        task = asyncio.create_task(observer.observe())
        while not observer.server and not task.done():
            await asyncio.sleep(.01)
        assert not task.done()
        assert observer.host == "127.0.0.1" and not observer.helper_port
        assert observer.state.get_value("/initialized/value") is True
        port = observer.server.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            writer.write(b"subscribe /MeterPulse/value\0")
            writer.write(b"subscribe /devices/0/inputs/0/meters/0/MeterLevel/value\0")
            await writer.drain()
            while not observer.clients:
                await asyncio.sleep(.01)
            # Exercise the running server. Only a fresh observer read
            # should publish each pulse and its associated meter values.
            levels, pulses = [], []
            while len(pulses) < 3:
                reply = json.loads((await reader.readuntil(b"\0"))[:-1])
                if reply["path"] == "/MeterPulse/value":
                    pulses.append(reply["data"])
                elif reply["path"].endswith("/MeterLevel/value"):
                    levels.append(reply["data"])
            assert levels and all(level == pytest.approx(-6.02, abs=.05) for level in levels)
            assert pulses == list(range(pulses[0], pulses[0] + 3))
            assert observer.state.get_value("/devices/0/inputs/0/meters/1/MeterLevel/value") is None
            client = next(iter(observer.clients.values()))
            import socket
            # Bound loopback buffers so the kernel cannot accept the whole
            # pending reply and finish close before we exercise shutdown.
            client.writer.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 16384)
            writer.transport.pause_reading()
            payload = b"x" * (4 * 1024 * 1024)
            if detached:
                # Queue the reply after removal from clients, just before
                # close. An earlier write may stall the normal drain instead.
                close = client.writer.close

                def close_with_reply():
                    if not client.writer.is_closing():
                        client.writer.write(payload)
                    close()

                monkeypatch.setattr(client.writer, "close", close_with_reply)
                writer.write_eof()
                while observer.clients:
                    await asyncio.sleep(.01)
                assert client.writer in observer._panel_writers
                assert client.writer.transport.get_write_buffer_size() > 0
            else:
                client.writer.write(payload)
            source.lost = True
            with pytest.raises(ValueError, match="device lost"):
                await asyncio.wait_for(task, 3)
            assert not observer.server.is_serving()
            await asyncio.wait_for(client.writer.wait_closed(), 2)
            assert not observer._panel_writers
            # Simulate the first scheduler turn of a just-accepted client.
            from unittest.mock import Mock
            late = Mock()
            await observer._handle_text_client(None, late)
            late.transport.abort.assert_called_once()
            assert all(c.writer is not late for c in observer.clients.values())
            assert observer.state.get_value("/devices/0/DeviceOnline/value") is False
        finally:
            writer.transport.abort()

    asyncio.run(asyncio.wait_for(run(), 8))


def test_panel_sigterm_cancels_and_joins(monkeypatch):
    import signal

    stopped = []

    class Waiting:
        closing = False

        async def observe(self):
            try:
                await asyncio.Future()
            finally:
                await asyncio.sleep(0)
                stopped.append(True)

    async def run():
        loop = asyncio.get_running_loop()
        handlers = {}
        monkeypatch.setattr(loop, "add_signal_handler", handlers.__setitem__)
        monkeypatch.setattr(loop, "remove_signal_handler", handlers.pop)
        task = asyncio.create_task(daemon._run_panel_observer(Waiting()))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        handlers[signal.SIGTERM]()
        await asyncio.sleep(0)
        handlers[signal.SIGTERM]()
        await asyncio.wait_for(task, 1)
        assert not handlers and stopped == [True]

    asyncio.run(run())
