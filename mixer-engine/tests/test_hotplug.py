"""Device hot-plug, network id persistence, helper identity, Bonjour."""

import asyncio
import errno
import json
import os
import struct
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

import bonjour
import hardware
import ua_mixer_daemon as umd
from conftest import ENGINE_DIR, FakeBackend, make_readback
from hardware import HardwareBackend, HardwareRouter
from helper_tree import HelperTree
from ua_mixer_daemon import (DEVICE_REOPEN_MAX, DEVICE_REOPEN_MIN,
                             DEVICE_SETTLE, MixerDaemon, fill_helper_identity,
                             load_network_id)

ONLINE = "/devices/0/DeviceOnline/value"


# ── HardwareBackend: loss detection and reopen ──────────────────────

@pytest.fixture
def node(tmp_path):
    """A regular file standing in for /dev/ua_apollo0 (ioctl -> ENOTTY,
    which the backend treats as a live device on an old driver)."""
    p = tmp_path / "ua_apollo0"
    p.write_bytes(b"")
    return p


class TestBackendProbe:
    def test_paused_backend_can_read_identity_but_cannot_write(self, node, monkeypatch):
        be = HardwareBackend(str(node))
        assert be.open()
        be.paused = True
        be._features = hardware.UA_FEAT_SYSTEM_INFO

        def ioctl(fd, request, buf, *args):
            assert fd == be.fd
            if request == hardware.UA_IOCTL_GET_DEVICE_INFO:
                return struct.pack("<8I", 1, 0x1F, 0, 4, 1, 1, 0, 0) + bytes(32)
            assert request == hardware.UA_IOCTL_GET_SYSTEM_INFO
            return bytes(48) + b"UNIT_A" + bytes(len(buf) - 54)

        monkeypatch.setattr(hardware.fcntl, "ioctl", ioctl)
        try:
            assert be.probe()
            info = umd.read_device_info(be)
            assert info["device_type"] == 0x1F and info["serial_str"] == "UNIT_A"
            assert not be.reg_write(0, 0)
        finally:
            be.close()

    def test_alive_on_old_driver(self, node):
        be = HardwareBackend(str(node))
        assert be.open()
        assert be.probe()

    def test_node_removed(self, node):
        be = HardwareBackend(str(node))
        be.open()
        node.unlink()
        assert not be.probe()

    def test_node_replaced(self, node, tmp_path):
        be = HardwareBackend(str(node))
        be.open()
        # Keep the old inode alive so the new file cannot reuse its number
        node.rename(tmp_path / "old")
        node.write_bytes(b"")
        assert not be.probe()

    @pytest.mark.parametrize("err", [errno.ENODEV, errno.EIO])
    def test_driver_reports_removed(self, node, monkeypatch, err):
        be = HardwareBackend(str(node))
        be.open()

        def gone(*a, **k):
            raise OSError(err, "gone")
        monkeypatch.setattr(hardware.fcntl, "ioctl", gone)
        assert not be.probe()

    def test_other_errors_are_not_loss(self, node, monkeypatch):
        be = HardwareBackend(str(node))
        be.open()

        def busy(*a, **k):
            raise OSError(errno.EBUSY, "busy")
        monkeypatch.setattr(hardware.fcntl, "ioctl", busy)
        assert be.probe()

    def test_probe_closed(self):
        assert not HardwareBackend("/nonexistent").probe()


class TestBackendReopen:
    def test_autodiscovery_keeps_the_first_node_after_loss(
            self, node, tmp_path, monkeypatch):
        be = HardwareBackend()
        second = tmp_path / "ua_apollo1"
        second.touch()
        find = Mock(side_effect=[str(node), str(second)])
        monkeypatch.setattr(be, "_find_device", find)
        assert be.open()
        be.mark_lost()
        node.unlink()
        assert not be.reopen()
        assert be.device_path == str(node)
        find.assert_called_once_with()

    def test_mark_lost_then_reopen(self, node):
        be = HardwareBackend(str(node))
        be.open()
        be._cli_enabled = True
        be._cli_frozen = True
        be.mark_lost("test")
        assert not be.connected and be.lost and be.fd == -1
        assert be.reopen()
        assert be.connected and not be.lost and be.fd >= 0
        assert not be._cli_enabled and not be._cli_frozen
        be.close()

    def test_reopen_while_node_absent(self, node):
        be = HardwareBackend(str(node))
        be.open()
        be.mark_lost()
        node.unlink()
        assert not be.reopen()
        assert not be.connected

    def test_reopen_never_seen(self, tmp_path, monkeypatch):
        be = HardwareBackend(None)
        monkeypatch.setattr(be, "_find_device", lambda: None)
        assert not be.reopen()
        p = tmp_path / "ua_apollo0"
        p.write_bytes(b"")
        monkeypatch.setattr(be, "_find_device", lambda: str(p))
        assert be.reopen()
        assert be.device_path == str(p)
        be.close()

    def test_reopen_rejects_dead_driver(self, node, monkeypatch):
        be = HardwareBackend(str(node))

        def gone(*a, **k):
            raise OSError(errno.ENODEV, "gone")
        monkeypatch.setattr(hardware.fcntl, "ioctl", gone)
        assert not be.reopen()
        assert be.fd == -1

    def test_readback_error_marks_lost(self, node, monkeypatch):
        be = HardwareBackend(str(node))
        be.open()

        def gone(*a, **k):
            raise OSError(errno.ENODEV, "gone")
        monkeypatch.setattr(hardware.fcntl, "ioctl", gone)
        assert be.get_hw_readback() is None
        assert be.lost and not be.connected


# ── Daemon: the watchdog state machine ──────────────────────────────

class HotplugBackend(FakeBackend):
    """FakeBackend with a switchable device."""

    def __init__(self, present=True):
        super().__init__(connected=present)
        self.present = present
        self.reopen_calls = 0
        self.info = {"device_type": 0x1F, "fw_version": 7, "serial": 0xABCD,
                     "fw_v2": False}

    def probe(self):
        return self.connected and self.present

    def mark_lost(self, reason=""):
        self.connected = False

    def reopen(self):
        self.reopen_calls += 1
        if self.present:
            self.connected = True
        return self.present

    def get_device_info(self):
        return self.info if self.connected else None


@pytest.fixture
def hp_backend():
    return HotplugBackend()


@pytest.fixture
def hp_daemon(hp_backend, tree):
    d = MixerDaemon(tree, HardwareRouter(hp_backend, tree))
    d.init_calls = 0
    real = d._push_defaults_to_hardware

    def counted():
        d.init_calls += 1
        real()
    d._push_defaults_to_hardware = counted
    return d


class TestWatchdog:
    def test_unplug_reports_offline(self, hp_daemon, hp_backend, tree):
        seen = []
        tree.register_callback("c1", lambda p, v: seen.append((p, v)))
        tree.subscribe("c1", ONLINE)
        assert tree.get_value(ONLINE) in (True, False)
        hp_daemon._set_device_online(True)
        seen.clear()

        hp_backend.present = False
        assert hp_daemon._device_watchdog_step(10.0)
        assert tree.get_value(ONLINE) is False
        assert (ONLINE, False) in seen
        assert not hp_backend.connected

    def test_replug_reinitialises_and_reports_online(self, hp_daemon,
                                                     hp_backend, tree):
        seen = []
        tree.register_callback("c1", lambda p, v: seen.append((p, v)))
        tree.subscribe("c1", ONLINE)
        hp_backend.readback = (1, make_readback(mon_raw=150))
        hp_backend.driver_values[hardware.DRIVER_PARAM_SAMPLE_RATE] = 96000

        hp_backend.present = False
        hp_daemon._device_watchdog_step(10.0)
        seen.clear()
        init_before = hp_daemon.init_calls

        # Still gone: the retry delay doubles up to the cap
        t = 10.0 + DEVICE_REOPEN_MIN
        delays = []
        for _ in range(8):
            hp_daemon._device_watchdog_step(t)
            delays.append(hp_daemon._next_reopen - t)
            t = hp_daemon._next_reopen
        assert delays[0] == 2 * DEVICE_REOPEN_MIN
        assert delays == sorted(delays) and delays[-1] == DEVICE_REOPEN_MAX
        assert hp_daemon.init_calls == init_before

        # Node returns: reopened, but init waits for the settle time
        hp_backend.present = True
        hp_daemon._device_watchdog_step(t)
        assert hp_backend.connected
        assert tree.get_value(ONLINE) is False
        hp_daemon._device_watchdog_step(t + DEVICE_SETTLE - 0.1)
        assert hp_daemon.init_calls == init_before
        hp_daemon._device_watchdog_step(t + DEVICE_SETTLE + 0.1)

        assert hp_daemon.init_calls == init_before + 1
        assert tree.get_value(ONLINE) is True
        assert (ONLINE, True) in seen
        assert tree.get_value("/SampleRate/value") == 96000
        assert hp_daemon._hw_online

    def test_vanishes_while_settling(self, hp_daemon, hp_backend, tree):
        hp_backend.present = False
        hp_daemon._device_watchdog_step(1.0)
        hp_backend.present = True
        hp_daemon._device_watchdog_step(5.0)        # reopened
        hp_backend.present = False
        hp_daemon._device_watchdog_step(6.0)        # gone again
        assert hp_daemon._ready_at is None
        assert hp_daemon.init_calls == 0
        assert tree.get_value(ONLINE) is False

    def test_starts_without_device(self, tree):
        be = HotplugBackend(present=False)
        d = MixerDaemon(tree, HardwareRouter(be, tree))
        assert tree.get_value(ONLINE) is False
        assert d._hw_init_done          # the watchdog owns the first init
        init = []
        d._push_defaults_to_hardware = lambda: init.append(1)
        d._device_watchdog_step(0.0)    # nothing there yet
        be.present = True
        d._device_watchdog_step(1.0)
        d._device_watchdog_step(1.0 + DEVICE_SETTLE + 0.1)
        assert init == [1]
        assert tree.get_value(ONLINE) is True

    def test_online_state_not_persisted(self, hp_daemon, hp_backend, tree):
        hp_backend.present = False
        hp_daemon._device_watchdog_step(1.0)
        assert ONLINE not in tree._dirty

    def test_pending_gains_dropped_on_loss(self, hp_daemon, hp_backend):
        hp_daemon.hw_router._gain_pending[0] = 33
        hp_backend.present = False
        hp_daemon._device_watchdog_step(1.0)
        assert not hp_daemon.hw_router._gain_pending

    def test_different_model_requests_restart(self, hp_backend, tree,
                                              monkeypatch):
        d = MixerDaemon(tree, HardwareRouter(hp_backend, tree),
                        loaded_map=Path("/maps/x4.json"))
        monkeypatch.setattr(umd, "find_device_map",
                            lambda t, pt=None: Path("/maps/x8p.json"))
        hp_backend.present = False
        d._device_watchdog_step(1.0)
        hp_backend.present = True
        d._device_watchdog_step(5.0)
        assert d._device_watchdog_step(5.0 + DEVICE_SETTLE + 0.1) is False

    def test_same_model_keeps_running(self, hp_backend, tree, monkeypatch):
        m = Path("/maps/x4.json")
        d = MixerDaemon(tree, HardwareRouter(hp_backend, tree), loaded_map=m)
        monkeypatch.setattr(umd, "find_device_map", lambda t, pt=None: m)
        hp_backend.present = False
        d._device_watchdog_step(1.0)
        hp_backend.present = True
        d._device_watchdog_step(5.0)
        assert d._device_watchdog_step(5.0 + DEVICE_SETTLE + 0.1) is True


@pytest.fixture
def startup(monkeypatch, hp_backend, tmp_path):
    """Run main's real model, state and meter selection without starting services."""
    hp_backend.device_path = str(tmp_path / "ua_apollo1")
    hp_backend.info.update(subsystem_id=0, num_dsps=2, serial=0)
    hp_backend.system_info = {"serial": "UNIT_A", "public_type": 0x1A}
    hp_backend.open = lambda: hp_backend.connected
    monkeypatch.setattr(umd, "make_backend", lambda args: hp_backend)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    state_file_for = umd.state_file_for
    monkeypatch.setattr(umd, "state_file_for", lambda *args:
                        tmp_path / "state" / state_file_for(*args).name)
    monkeypatch.setattr(umd, "make_meter", lambda *args, **kw: umd.NullMeter())
    monkeypatch.setattr(umd.DriverEvents, "open", lambda *args: False)
    instances = []

    def make_daemon(*args, **kw):
        daemon = MixerDaemon(*args, **kw)
        daemon.init_calls = 0

        def init():
            daemon.init_calls += 1
        daemon._push_defaults_to_hardware = init
        instances.append(daemon)
        return daemon

    monkeypatch.setattr(umd, "MixerDaemon", make_daemon)

    def launch(*args):
        monkeypatch.setattr("sys.argv", ["daemon", "--no-bonjour",
                                         "--no-ua-catalogue", *args])
        with monkeypatch.context() as m:
            m.setattr(umd.asyncio, "run", lambda coro: coro.close())
            umd.main()
        return instances[-1]
    yield launch
    for daemon in instances:
        daemon.state.save_now()


def reopen(daemon, backend):
    backend.present = False
    assert daemon._device_watchdog_step(0.0)
    backend.present = True
    assert daemon._device_watchdog_step(1.0)


def replug(daemon, backend):
    reopen(daemon, backend)
    return daemon._device_watchdog_step(1.0 + DEVICE_SETTLE)


class TestStartupIdentity:
    @pytest.mark.parametrize("public_type,slug", [
        (0x1A, "apollo-x4"), (0x16, "apollo-x8p"),
        (0x25, "apollo-twin-x-gen-2"), (0x12, "apollo-twin-mkii")])
    def test_public_type_selects_one_model(self, startup, hp_backend,
                                           monkeypatch, public_type, slug):
        hp_backend.info["device_type"] = 0
        hp_backend.system_info["public_type"] = public_type
        meters = []

        def meter(alsa, kind, path, model_desc):
            meters.append((path, model_desc))
            return umd.NullMeter()
        monkeypatch.setattr(umd, "make_meter", meter)
        d = startup()
        desc = umd.descriptor_json(slug)
        assert d.hw_router.model.slug == slug
        assert d.hw_router.model_data == d.model_data == desc
        assert meters == [(hp_backend.device_path, desc)]
        buses = d.hw_router._input_buses()
        names = [d.state.get_value(f"/devices/0/inputs/{i}/Name/value")
                 for i in range(len(buses))]
        assert buses[names.index("TALKBACK")] == desc["talkback_synch_in"]

    def test_first_device_matches_fallback_map(self, startup, hp_backend, monkeypatch,
                                               caplog):
        hp_backend.connected = False
        hp_backend.device_path = None
        with monkeypatch.context() as m:
            m.setattr(umd, "make_meter", lambda *a, **k: pytest.fail("unbound meter"))
            d = startup()
        assert d.loaded_map == umd.DEFAULT_DEVICE_MAP
        hp_backend.device_path = "/fake/ua_apollo1"
        assert d._device_watchdog_step(0.0)
        assert d._device_watchdog_step(DEVICE_SETTLE) is False
        assert "exit 75" in caplog.text and "manually" in caplog.text
        assert not d._hw_online and not d.init_calls
        fresh = startup()
        assert fresh.loaded_map == d.loaded_map
        assert fresh.port == umd.DEFAULT_PORT + umd.PORT_STRIDE
        assert fresh.state._save_path.name.endswith(".dev1-UNIT_A.state.json")
        assert fresh.hw_router.model_data["model"] == "Apollo x4"
        assert replug(fresh, hp_backend) is True
        assert fresh._hw_online and fresh.init_calls == 1

    def test_reopened_device_is_read_only_until_identified(self, startup, hp_backend):
        d = startup()
        hp_backend.system_info["serial"] = "UNIT_B"
        reopen(d, hp_backend)
        hp_backend.clear()
        mute = "/devices/0/inputs/0/Mute/value"
        d.state.set_value(mute, not d.state.get_value(mute))
        d.state.save_now()
        assert not hp_backend.bus_params
        d._native_attach = lambda: pytest.fail("native attach before identity")
        assert not d._native_hosting_try()
        rate = d.state.get_value("/SampleRate/value")
        hp_backend.driver_values[hardware.DRIVER_PARAM_SAMPLE_RATE] = 96000
        d._poll_dsp_load = d._poll_buffer_size = d._poll_pipewire = lambda: None
        d._poll_device_status()
        assert d.state.get_value("/SampleRate/value") == rate

    @pytest.mark.parametrize("phase", ["reopen", "pause", "startup"])
    def test_early_readback_does_not_change_saved_preamp_or_monitor(
            self, startup, hp_backend, monkeypatch, phase):
        gain = "/devices/0/inputs/0/preamps/0/Gain/value"
        path = umd.state_file_for(umd.DEFAULT_DEVICE_MAP, 1, "UNIT_A")
        path.parent.mkdir()
        path.write_text(json.dumps({gain: 25.0}))
        d = startup("--preserve-hardware")
        if phase == "reopen":
            hp_backend.system_info["serial"] = "UNIT_B"
            reopen(d, hp_backend)
        elif phase == "pause":
            d._hw_init_done = True
            d._on_device_paused()
        else:
            assert not d._hw_init_done and not d._preserve_session
            d._poll_device_status = lambda: None
        hp_backend.readback = (1, make_readback(mon_raw=150, gains_c=[40, 0, 0, 0]))
        d.state.save_now()
        saved = d.state._save_path.read_bytes()
        d._readback_start_time = 0
        d.state.register_callback("observer", lambda *args: None)
        ticks = 0

        async def tick(_):
            nonlocal ticks
            ticks += 1
            if ticks > 50:
                raise asyncio.CancelledError

        with monkeypatch.context() as m:
            m.setattr(asyncio, "sleep", tick)
            with pytest.raises(asyncio.CancelledError):
                asyncio.run(d._meter_pump())
        assert d.state.get_value(gain) == 25.0
        reader = AsyncMock()
        reader.read.return_value = b""
        writer = Mock(drain=AsyncMock(), wait_closed=AsyncMock())
        writer.get_extra_info.return_value = ("localhost", 4710)
        writer.is_closing.return_value = False
        asyncio.run(d._handle_text_client(reader, writer))
        d.state.save_now()
        assert d.state._save_path.read_bytes() == saved
        if phase == "startup":
            d._fire_init_complete()
            assert d.init_calls == 1

    def test_late_events_cannot_unpause_or_change_rate(self, startup, hp_backend):
        d = startup()
        reopen(d, hp_backend)
        hp_backend.driver_values[hardware.DRIVER_PARAM_SAMPLE_RATE] = 96000
        d._on_driver_event(umd.UA_EVT_RESUMED, umd.UA_PAUSE_DEVICE)
        d._on_driver_event(umd.UA_EVT_RATE_CHANGED, 4)
        assert d.hw_paused and d.hw_router.paused and hp_backend.paused
        assert d.state.get_value("/SampleRate/value") == 48000
        assert not d.init_calls

    def test_no_clock_or_pipewire_writes_while_settling(
            self, startup, hp_backend, monkeypatch):
        from ws_protocol import parse_ws_command
        from ws_server import WsServer

        ws = Mock()
        monkeypatch.setattr(umd, "WsServer", ws)
        monkeypatch.setattr(umd, "HAS_WEBSOCKETS", True)
        d = startup("--ws")
        reopen(d, hp_backend)
        force_rate = Mock(return_value=True)
        monkeypatch.setattr(hardware, "pipewire_force_rate", force_rate)
        d.pipewire.force = Mock(return_value={})
        client = Mock(id="client", helper=False, ubjson=False)
        d._handle_clock_set(client, "/SampleRate", 96000, {})
        d._handle_pipewire_set(client, "/openapollo/pipewire/ForceRate", 96000, {})
        server = WsServer(*ws.call_args.args, **ws.call_args.kwargs)
        reply = server._dispatch(client, parse_ws_command("set /SampleRate/value 96000"))
        force_rate.assert_not_called()
        d.pipewire.force.assert_not_called()
        assert json.loads(reply[0])["error"] == "Unable to set value."
        assert d.state.get_value("/SampleRate/value") == 48000

    @pytest.mark.parametrize("manual", [False, True])
    def test_replacement_does_not_inherit_the_first_serials_mix(
            self, startup, hp_backend, manual):
        args = ("--device-map", str(umd.DEFAULT_DEVICE_MAP)) if manual else ()
        legacy = umd.state_file_for(umd.DEFAULT_DEVICE_MAP, 1)
        legacy.parent.mkdir()
        fader = "/devices/0/inputs/0/FaderLevel/value"
        legacy.write_text(json.dumps({fader: -19.0}))
        first = startup(*args)
        assert first.state.get_value(fader) == -19.0
        hp_backend.system_info["serial"] = "UNIT_B"
        assert replug(first, hp_backend) is False
        assert not first._hw_online and not first.init_calls
        assert TestHelperIdentity().values(first.helper_tree)["serial_number"] == "UNIT_A"
        second = startup(*args)
        assert second.state._save_path.name.endswith(".dev1-UNIT_B.state.json")
        assert second.state.get_value(fader) != -19.0
        assert TestHelperIdentity().values(second.helper_tree)["serial_number"] == "UNIT_B"
        assert first.network_id != second.network_id
        assert json.loads(legacy.read_text())[fader] == -19.0
        assert replug(second, hp_backend) is True

    def test_pinned_map_still_checks_the_model(self, startup, hp_backend):
        hp_backend.info["device_type"] = 0
        args = ("--device-map", str(umd.DEFAULT_DEVICE_MAP))
        d = startup(*args)
        hp_backend.system_info["public_type"] = 0x12
        assert replug(d, hp_backend) is False
        assert not d.init_calls
        fresh = startup(*args)
        assert fresh.state._save_path == d.state._save_path
        assert fresh.hw_router.model.slug == "apollo-twin-mkii"
        assert replug(fresh, hp_backend) is True

    def test_primary_keeps_legacy_filename_but_rechecks_real_serial(
            self, startup, hp_backend, caplog):
        hp_backend.device_path = "/fake/ua_apollo0"
        hp_backend.info["serial"] = 0xAB
        d = startup()
        assert d.state._save_path == umd.state_file_for(umd.DEFAULT_DEVICE_MAP, 0)
        fader = "/devices/0/inputs/0/FaderLevel/value"
        d.state.set(fader, -19.0, hardware=False)
        d.state.save_now()
        hp_backend.system_info["serial"] = "UNIT_B"
        assert replug(d, hp_backend) is False
        assert not d.init_calls
        assert "shared state file" in caplog.text
        fresh = startup()
        assert fresh.state._save_path == d.state._save_path
        assert fresh.state.get_value(fader) == -19.0

    def test_unavailable_serial_waits_for_identification(self, startup, hp_backend,
                                                         caplog):
        d = startup()
        hp_backend.system_info = None
        assert replug(d, hp_backend) is True
        for now in (10.0, 15.0):
            assert d._device_watchdog_step(now) is True
        assert caplog.text.count("identity incomplete") == 1
        assert "serial" in caplog.text and "restart" in caplog.text
        assert not hp_backend.bus_params and not hp_backend.mixer_params
        assert not d._hw_online and not d.init_calls
        hp_backend.system_info = {"serial": "UNIT_A", "public_type": 0x1A}
        assert d._device_watchdog_step(20.0) is True
        assert d._hw_online and d.init_calls == 1
        assert not d.hw_router.paused

    @pytest.mark.parametrize("index,legacy", [(0, 0), (1, 0xAB)])
    def test_newly_readable_serial_retains_the_same_state_key(
            self, startup, hp_backend, index, legacy):
        hp_backend.device_path = f"/fake/ua_apollo{index}"
        hp_backend.system_info = None
        hp_backend.info["serial"] = legacy
        d = startup()
        saved = d.state._save_path
        hp_backend.system_info = {"serial": "UNIT_A", "public_type": 0x1A}
        assert replug(d, hp_backend) is True
        assert d.init_calls == 1 and d.state._save_path == saved
        assert d._startup_binding.serial_str == "UNIT_A"
        hp_backend.system_info["serial"] = "UNIT_B"
        assert replug(d, hp_backend) is False
        assert d.init_calls == 1

    def test_legacy_serial_and_no_system_info(self, startup, hp_backend):
        hp_backend.system_info = None
        hp_backend.info["serial"] = 0xAB
        d = startup()
        assert d.state._save_path.name.endswith(".dev1-000000ab.state.json")
        assert replug(d, hp_backend) is True
        hp_backend.info["serial"] = 0xCD
        assert replug(d, hp_backend) is False
        assert d.init_calls == 1

    def test_old_driver_without_identity_keeps_running(self, startup, hp_backend):
        hp_backend.info = None
        d = startup()
        assert replug(d, hp_backend) is True
        assert d._hw_online and d.init_calls == 1

    def test_usb_init_grace_keeps_pinned_map(self, startup, tmp_path, monkeypatch):
        from usb_fake import FakeApollo

        dev = FakeApollo()
        now = [0.0]
        be = umd.hardware_usb.HardwareUSB(
            opener=lambda pids: dev, init_stamp=str(tmp_path / "missing"),
            clock=lambda: now[0], auto_flush=False)
        monkeypatch.setattr(umd, "make_backend", lambda args: be)
        monkeypatch.delenv("UA_USB_QUIET_PROBE", raising=False)
        d = startup("--usb", "--device-map", str(umd.DEFAULT_DEVICE_MAP))
        assert not be.connected
        now[0] = 61.0
        assert d._device_watchdog_step(now[0])
        assert d._device_watchdog_step(now[0] + DEVICE_SETTLE)
        assert d._hw_online and d.init_calls == 1
        be.close()


# ── Network id ──────────────────────────────────────────────────────

class TestNetworkId:
    def test_stable_across_restarts(self, tmp_path):
        f = tmp_path / "x4.network.json"
        first = load_network_id(f)
        assert len(first) == 32
        assert load_network_id(f) == first

    def test_garbage_gets_replaced(self, tmp_path):
        f = tmp_path / "x4.network.json"
        f.write_text("not json")
        nid = load_network_id(f)
        assert load_network_id(f) == nid and len(nid) == 32
        f.write_text('{"network_id": "short"}')
        assert len(load_network_id(f)) == 32

    def test_unwritable_path_still_returns_id(self, tmp_path):
        blocker = tmp_path / "file"
        blocker.write_text("")
        assert len(load_network_id(blocker / "sub" / "n.json")) == 32

    def test_daemon_uses_given_id(self, router, tree):
        assert MixerDaemon(tree, router, network_id="ab" * 16).network_id \
            == "ab" * 16


# ── Helper tree identity ────────────────────────────────────────────

class TestHelperIdentity:
    def tree_with_identity(self):
        t = HelperTree()
        t.load(ENGINE_DIR / "device_maps" / "helper_tree.json")
        return t

    def values(self, t):
        found = {}

        def walk(n):
            props = n.get("properties", {})
            if "serial_number" in props:
                for k in ("serial_number", "firmware_version",
                          "expected_firmware_version",
                          "firmware_compatibility"):
                    found[k] = props[k]["value"]
            for c in n.get("children", []):
                walk(c)
        walk(t.root)
        return found

    def test_fields_filled(self):
        t = self.tree_with_identity()
        assert self.values(t)["serial_number"] == ""
        n = fill_helper_identity(t, {"serial": 0xABCD, "fw_version": 42})
        assert n == 3
        v = self.values(t)
        assert v["serial_number"] == "0000ABCD"
        assert v["firmware_version"] == "42"
        assert v["expected_firmware_version"] == "42"
        assert v["firmware_compatibility"] == 0   # unchanged: no false prompt

    def test_no_info_leaves_tree(self):
        t = self.tree_with_identity()
        assert fill_helper_identity(t, None) == 0
        assert fill_helper_identity(None, {"serial": 1, "fw_version": 1}) == 0
        assert self.values(t)["serial_number"] == ""

    def test_refilled_for_a_new_device(self, hp_daemon, hp_backend):
        hp_daemon.helper_tree = self.tree_with_identity()
        hp_backend.info = {"device_type": 0x1F, "fw_version": 9,
                           "serial": 0x1234, "fw_v2": False}
        hp_backend.present = False
        hp_daemon._device_watchdog_step(1.0)
        hp_backend.present = True
        hp_daemon._device_watchdog_step(5.0)
        hp_daemon._device_watchdog_step(5.0 + DEVICE_SETTLE + 0.1)
        assert self.values(hp_daemon.helper_tree)["serial_number"] == "00001234"


# ── Bonjour ─────────────────────────────────────────────────────────

class FakeZeroconf:
    registered = []
    closed = False

    def register_service(self, info):
        FakeZeroconf.registered.append(info)

    def unregister_service(self, info):
        FakeZeroconf.registered.remove(info)

    def close(self):
        FakeZeroconf.closed = True


class FakeServiceInfo:
    def __init__(self, stype, name, port, **kw):
        self.type, self.name, self.port, self.kw = stype, name, port, kw


@pytest.fixture
def fake_zc(monkeypatch):
    FakeZeroconf.registered = []
    FakeZeroconf.closed = False
    monkeypatch.setattr(bonjour, "HAS_ZEROCONF", True)
    monkeypatch.setattr(bonjour, "Zeroconf", FakeZeroconf, raising=False)
    monkeypatch.setattr(bonjour, "ServiceInfo", FakeServiceInfo, raising=False)
    monkeypatch.setattr(bonjour, "_local_ipv4_addresses",
                        lambda: ["192.0.2.5"])


class TestBonjour:
    def test_mixer_and_helper_advertised(self, fake_zc):
        b = bonjour.BonjourAnnouncer(4710, "Studio", helper_port=4720)
        assert b.start()
        got = {(i.type, i.port) for i in FakeZeroconf.registered}
        assert got == {("_uamixer._tcp.local.", 4710),
                       ("_uamixerhelper._tcp.local.", 4720)}
        assert all(i.name.startswith("Studio.") for i in FakeZeroconf.registered)
        assert all(i.kw["parsed_addresses"] == ["192.0.2.5"]
                   for i in FakeZeroconf.registered)
        b.stop()
        assert FakeZeroconf.registered == [] and FakeZeroconf.closed

    def test_background_start_registers_and_stop_waits_for_it(self, fake_zc):
        b = bonjour.BonjourAnnouncer(4710, "Studio", helper_port=4720)
        b.start_in_background()
        b.stop()    # joins the registration before unregistering
        assert FakeZeroconf.registered == [] and FakeZeroconf.closed
        assert b._thread is not None and not b._thread.is_alive()

    def test_no_helper_port(self, fake_zc):
        b = bonjour.BonjourAnnouncer(4710, "Studio")
        assert b.start()
        assert [i.type for i in FakeZeroconf.registered] == \
            ["_uamixer._tcp.local."]

    def test_missing_zeroconf_falls_back(self, monkeypatch):
        monkeypatch.setattr(bonjour, "HAS_ZEROCONF", False)
        b = bonjour.BonjourAnnouncer(4710, "Studio", helper_port=4720)
        assert b.start() is False
        b.stop()    # harmless

    def test_registration_failure_cleans_up(self, fake_zc, monkeypatch):
        def boom(self, info):
            raise RuntimeError("mdns down")
        monkeypatch.setattr(FakeZeroconf, "register_service", boom)
        b = bonjour.BonjourAnnouncer(4710, "Studio", helper_port=4720)
        assert b.start() is False
        assert b.zc is None
