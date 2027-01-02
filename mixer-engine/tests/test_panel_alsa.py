# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the Twin control lease using only synthetic ALSA endpoints."""
import ctypes
import errno
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

import panel_alsa


SYNTHETIC_CARD = 9999
GENERATION = (1 << 40) + 17
DEADLINE = (1 << 48) + 31


@pytest.fixture
def synthetic_alsa(monkeypatch):
    results = {
        "snd_ctl_elem_id_sizeof": 80,
        "snd_ctl_elem_info_sizeof": 320,
        "snd_ctl_elem_value_sizeof": 1024,
        "snd_ctl_elem_id_set_interface": None,
        "snd_ctl_elem_id_set_name": None,
        "snd_ctl_elem_info_set_id": None,
        "snd_ctl_elem_value_set_id": None,
        "snd_ctl_hw_open": 0,
        "snd_ctl_elem_info": 0,
        "snd_ctl_elem_info_get_type": 6,
        "snd_ctl_elem_info_get_count": 4,
        "snd_ctl_elem_info_is_writable": 1,
        "snd_ctl_elem_info_is_volatile": 1,
        "snd_ctl_elem_info_is_readable": 0,
        "snd_ctl_elem_info_is_user": 0,
        "snd_ctl_elem_lock": 0,
        "snd_ctl_elem_value_set_integer64": None,
        "snd_ctl_elem_write": 1,
        "snd_ctl_close": 0,
    }
    lib = Mock(spec_set=list(results))
    for symbol, result in results.items():
        getattr(lib, symbol).return_value = result

    def open_control(handle_ptr, name, card, flags):
        assert (name, card, flags) == (b"hw:9999", SYNTHETIC_CARD, 0)
        ctypes.cast(handle_ptr, ctypes.POINTER(ctypes.c_void_p))[0] = 123
        return 0

    lib.snd_ctl_hw_open.side_effect = open_control
    loader = Mock(return_value=lib)
    monkeypatch.setattr(panel_alsa.c, "CDLL", loader)
    clock = Mock(return_value=DEADLINE - panel_alsa.OUTPUT_TIMEOUT_NS)
    monkeypatch.setattr(panel_alsa, "time", SimpleNamespace(
        CLOCK_BOOTTIME=7, clock_gettime_ns=clock))
    identity = object()
    source = SimpleNamespace(identity=identity, binding=Mock(return_value=identity))
    yield lib, source, clock
    loader.assert_called_once_with("libasound.so.2")


@pytest.mark.parametrize("age", [-1, 500_000_000, 1_999_999_999])
def test_stale_mute_after_card_check_cannot_enter_alsa(synthetic_alsa, age):
    lib, source, clock = synthetic_alsa
    with panel_alsa.control(SYNTHETIC_CARD, source) as mute:
        def verify():
            clock.return_value = DEADLINE - 2_000_000_000 + age
            return source.identity
        source.binding.side_effect = verify
        assert mute(GENERATION, DEADLINE) is False
    lib.snd_ctl_elem_write.assert_not_called()


def test_shutdown_during_card_verification_prevents_mute(synthetic_alsa):
    lib, source, _ = synthetic_alsa
    ready = Mock(return_value=True)
    with panel_alsa.control(SYNTHETIC_CARD, source, output_ready=ready) as mute:
        def verify():
            ready.return_value = False
            return source.identity
        source.binding.side_effect = verify
        assert mute(GENERATION, DEADLINE) is False
    lib.snd_ctl_elem_write.assert_not_called()


def test_lease_locks_and_writes_four_integer64_fields(synthetic_alsa):
    lib, source, clock = synthetic_alsa
    with panel_alsa.control(SYNTHETIC_CARD, source) as mute:
        lib.snd_ctl_elem_lock.assert_called_once()
        lib.snd_ctl_close.assert_not_called()
        assert mute(GENERATION, DEADLINE) is True
        lib.snd_ctl_close.assert_not_called()
    assert clock.call_args_list == [call(panel_alsa.time.CLOCK_BOOTTIME)] * 2

    handle, ident = lib.snd_ctl_elem_lock.call_args.args
    info, info_id = lib.snd_ctl_elem_info_set_id.call_args.args
    value, value_id = lib.snd_ctl_elem_value_set_id.call_args.args
    assert handle.value == 123
    assert info_id is value_id is ident
    assert tuple(map(ctypes.sizeof, (ident, info, value))) == (80, 320, 1024)
    lib.snd_ctl_elem_id_set_interface.assert_called_once_with(ident, 0)
    lib.snd_ctl_elem_id_set_name.assert_called_once_with(ident, b"Twin MkII MON Mute ON")
    lib.snd_ctl_elem_info.assert_called_once_with(handle, info)

    field_calls = lib.snd_ctl_elem_value_set_integer64.call_args_list
    fields = []
    for entry in field_calls:
        buffer, index, field = entry.args
        assert buffer is value
        assert type(field) is ctypes.c_longlong
        fields.append((index, field.value))
    assert fields == list(enumerate((2, 1, GENERATION, DEADLINE)))
    lib.snd_ctl_elem_write.assert_called_once_with(handle, value)
    lib.snd_ctl_close.assert_called_once_with(handle)
    lib.assert_has_calls([
        call.snd_ctl_elem_lock(handle, ident),
        *[call.snd_ctl_elem_value_set_integer64(*entry.args) for entry in field_calls],
        call.snd_ctl_elem_write(handle, value),
        call.snd_ctl_close(handle),
    ])


@pytest.mark.parametrize(("symbol", "unexpected"), [
    ("snd_ctl_elem_info_get_type", 2),
    ("snd_ctl_elem_info_get_count", 3),
    ("snd_ctl_elem_info_is_writable", 0),
    ("snd_ctl_elem_info_is_volatile", 0),
    ("snd_ctl_elem_info_is_readable", 1),
    ("snd_ctl_elem_info_is_user", 1),
])
def test_rejects_incompatible_control_before_locking(synthetic_alsa, symbol, unexpected):
    lib, source, _ = synthetic_alsa
    getattr(lib, symbol).return_value = unexpected
    with pytest.raises(ValueError, match="unexpected Twin control"):
        with panel_alsa.control(SYNTHETIC_CARD, source):
            pytest.fail("incompatible control was leased")
    lib.snd_ctl_elem_lock.assert_not_called()
    lib.snd_ctl_elem_write.assert_not_called()
    lib.snd_ctl_close.assert_called_once()


def test_lock_failure_closes_control(synthetic_alsa):
    lib, source, _ = synthetic_alsa
    lib.snd_ctl_elem_lock.return_value = -errno.EBUSY
    with pytest.raises(OSError) as exc:
        with panel_alsa.control(SYNTHETIC_CARD, source):
            pytest.fail("busy control was leased")
    assert exc.value.errno == errno.EBUSY
    lib.snd_ctl_elem_write.assert_not_called()
    lib.snd_ctl_close.assert_called_once()


def test_expired_deadline_refuses_before_writing(synthetic_alsa):
    lib, source, clock = synthetic_alsa
    clock.return_value = DEADLINE
    with panel_alsa.control(SYNTHETIC_CARD, source) as mute:
        assert mute(GENERATION, DEADLINE) is False
    lib.snd_ctl_elem_value_set_integer64.assert_not_called()
    lib.snd_ctl_elem_write.assert_not_called()
    lib.snd_ctl_close.assert_called_once()


@pytest.mark.parametrize("binding_error", [False, True])
def test_changed_binding_prevents_write(synthetic_alsa, binding_error):
    lib, source, _ = synthetic_alsa
    with pytest.raises(OSError, match="panel device changed"):
        with panel_alsa.control(SYNTHETIC_CARD, source) as mute:
            if binding_error:
                source.binding.side_effect = OSError(errno.ESTALE, "synthetic binding expired")
            else:
                source.binding.return_value = object()
            mute(GENERATION, DEADLINE)
    lib.snd_ctl_elem_write.assert_not_called()
    lib.snd_ctl_close.assert_called_once()


@pytest.mark.parametrize("receipt", [0, -errno.ESTALE])
def test_replacement_during_write_makes_receipt_ambiguous(synthetic_alsa, receipt):
    lib, source, _ = synthetic_alsa

    def replace_device(handle, value):
        source.binding.return_value = object()
        return receipt

    lib.snd_ctl_elem_write.side_effect = replace_device
    with pytest.raises(OSError, match="panel device changed"):
        with panel_alsa.control(SYNTHETIC_CARD, source) as mute:
            mute(GENERATION, DEADLINE)
    lib.snd_ctl_elem_write.assert_called_once()
    lib.snd_ctl_close.assert_called_once()


@pytest.mark.parametrize("receipt", [-errno.ESTALE, -errno.EALREADY, -errno.EBUSY])
def test_kernel_refusal_with_stable_binding_is_definitive(synthetic_alsa, receipt):
    lib, source, _ = synthetic_alsa
    lib.snd_ctl_elem_write.return_value = receipt
    with panel_alsa.control(SYNTHETIC_CARD, source) as mute:
        assert mute(GENERATION, DEADLINE) is False
    lib.snd_ctl_elem_write.assert_called_once()
    lib.snd_ctl_close.assert_called_once()


def test_other_write_errors_raise_and_close_control(synthetic_alsa):
    lib, source, _ = synthetic_alsa
    lib.snd_ctl_elem_write.return_value = -errno.EIO
    with pytest.raises(OSError) as exc:
        with panel_alsa.control(SYNTHETIC_CARD, source) as mute:
            mute(GENERATION, DEADLINE)
    assert exc.value.errno == errno.EIO
    lib.snd_ctl_elem_write.assert_called_once()
    lib.snd_ctl_close.assert_called_once()


def test_output_lease_uses_distinct_element_and_original_deadline(synthetic_alsa):
    lib, source, clock = synthetic_alsa
    ready = Mock(return_value=True)
    with panel_alsa.control(SYNTHETIC_CARD, source, outputs=True, output_ready=ready) as write:
        clock.return_value = DEADLINE - 1_500_000_000
        assert write(5, 192, GENERATION, DEADLINE) is False
        clock.return_value = DEADLINE - 2_000_000_000
        ready.return_value = False
        assert write(5, 192, GENERATION, DEADLINE) is False
        lib.snd_ctl_elem_write.assert_not_called()
        lib.snd_ctl_elem_value_set_integer64.reset_mock()
        ready.return_value = True
        assert write(5, 192, GENERATION, DEADLINE) is True
        lib.snd_ctl_elem_lock.assert_called_once()
        lib.snd_ctl_close.assert_not_called()
    handle, ident = lib.snd_ctl_elem_lock.call_args.args
    lib.snd_ctl_elem_id_set_name.assert_called_once_with(ident, b"Twin MkII Outputs")
    fields = [entry.args[2].value for entry in lib.snd_ctl_elem_value_set_integer64.call_args_list]
    assert fields == [5, 192, GENERATION, DEADLINE]
    lib.snd_ctl_elem_write.assert_called_once()
    lib.snd_ctl_close.assert_called_once_with(handle)


@pytest.mark.parametrize("outputs,preamps,direct", [
    (False, False, False), (True, False, False), (True, True, False), (True, True, True),
])
def test_engine_leases_only_explicit_profile(synthetic_alsa, monkeypatch, outputs, preamps, direct):
    from pathlib import Path
    import panel_readback
    import panel_socket
    import ua_mixer_daemon as daemon
    from panel_mute import PanelMute
    from panel_outputs import PanelOutputs

    lib, source, _ = synthetic_alsa
    endpoint = Path("/mock/engine")
    monkeypatch.setattr(panel_readback, "Panel", lambda card: source)
    observer = Mock(source=source, profile=SimpleNamespace(mon="/mon", hp="/hp", inputs=("/a", "/b")))
    observer.state.get_prop_dict.side_effect = lambda path: {}
    monkeypatch.setattr(daemon, "PanelObserver", Mock(return_value=observer))

    async def run(monitor):
        assert monitor.path == endpoint
        assert type(monitor) is (PanelOutputs if outputs else PanelMute)
        if outputs:
            assert monitor.preamps is preamps
        lib.snd_ctl_elem_lock.assert_called_once()
        lib.snd_ctl_close.assert_not_called()

    monkeypatch.setattr(panel_socket, "run_with_monitor", run)
    daemon.observe_panel(SYNTHETIC_CARD, 4710, engine_socket=endpoint, panel_outputs=outputs,
                         panel_preamps=preamps, panel_direct=direct)
    handle, ident = lib.snd_ctl_elem_lock.call_args.args
    name = panel_alsa.OUTPUTS_NAME if outputs else panel_alsa.NAME
    if preamps:
        name = b"Twin MkII Mixer" if direct else b"Twin MkII Preamps"
    lib.snd_ctl_elem_id_set_name.assert_called_once_with(ident, name)
    lib.snd_ctl_elem_write.assert_not_called()
    lib.snd_ctl_close.assert_called_once_with(handle)


@pytest.mark.parametrize("exit_type", [KeyboardInterrupt, ValueError, OSError])
def test_direct_profile_only_clears_on_orderly_exit(synthetic_alsa, monkeypatch, exit_type):
    import panel_readback
    import panel_socket
    import ua_mixer_daemon as daemon
    from panel_outputs import PanelOutputs

    lib, source, _ = synthetic_alsa
    observer = Mock(source=source, profile=SimpleNamespace(mon="/mon", hp="/hp", inputs=("/a", "/b")))
    observer.state.get_prop_dict.side_effect = lambda path: {}
    monkeypatch.setattr(panel_readback, "Panel", lambda card: source)
    monkeypatch.setattr(daemon, "PanelObserver", Mock(return_value=observer))

    async def interrupt(monitor):
        raise exit_type

    released = Mock(side_effect=lambda: lib.snd_ctl_close.assert_not_called())
    monkeypatch.setattr(PanelOutputs, "release_sends", released)
    monkeypatch.setattr(panel_socket, "run_with_monitor", interrupt)
    with pytest.raises(exit_type):
        daemon.observe_panel(SYNTHETIC_CARD, 4710, engine_socket="/mock/engine",
                             panel_outputs=True, panel_preamps=True, panel_direct=True)
    if exit_type is KeyboardInterrupt:
        released.assert_called_once()
    else:
        released.assert_not_called()
    lib.snd_ctl_close.assert_called_once()


def test_passive_observer_skips_control_lease(monkeypatch):
    import panel_readback
    import ua_mixer_daemon as daemon

    control = Mock()
    monkeypatch.setattr(panel_alsa, "control", control)
    monkeypatch.setattr(panel_readback, "Panel", Mock())
    start = AsyncMock()
    monkeypatch.setattr(daemon, "PanelObserver", Mock(return_value=SimpleNamespace(start=start)))
    daemon.observe_panel(SYNTHETIC_CARD, 4710)
    start.assert_awaited_once()
    control.assert_not_called()


def test_preamp_lease_shares_outputs_and_rechecks_after_binding(synthetic_alsa):
    lib, source, _ = synthetic_alsa
    ready = Mock(return_value=True)
    with panel_alsa.control(SYNTHETIC_CARD, source, outputs=True, preamps=True, output_ready=ready) as write:
        edits = [(8, 65), (9, 10), (12, 1), (13, 0), (14, 0), (15, 1),
                 (16, 1), (17, 0), (18, 0), (19, 1), (2, 1)]
        for op, target in edits:
            assert write(op, target, GENERATION, DEADLINE)
            calls = lib.snd_ctl_elem_value_set_integer64.call_args_list
            assert [entry.args[2].value for entry in calls] == [op, target, GENERATION, DEADLINE]
            lib.snd_ctl_elem_value_set_integer64.reset_mock()
        ready.return_value = False
        assert write(8, 10, GENERATION, DEADLINE) is False
        assert write(16, 1, GENERATION, DEADLINE) is False
        assert lib.snd_ctl_elem_write.call_count == len(edits)
    lib.snd_ctl_elem_lock.assert_called_once()
    lib.snd_ctl_close.assert_called_once()


def test_preamps_without_outputs_never_opens_control(monkeypatch):
    loader = Mock()
    monkeypatch.setattr(panel_alsa.c, "CDLL", loader)
    with pytest.raises(ValueError):
        with panel_alsa.control(SYNTHETIC_CARD, None, preamps=True):
            pytest.fail("preamps require output permission")
    loader.assert_not_called()
