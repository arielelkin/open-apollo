# SPDX-License-Identifier: GPL-2.0-only
"""Lease just the Twin's volatile control while the prepared session runs."""
from contextlib import contextmanager
import ctypes as c
import errno
from functools import partial
import os
import time

NAME = b"Twin MkII MON Mute ON"
OUTPUTS_NAME = b"Twin MkII Outputs"
PANEL_NAME = b"Twin MkII Preamps"
MIXER_NAME = b"Twin MkII Mixer"
INTEGER64 = 6  # SND_CTL_ELEM_TYPE_INTEGER64
OUTPUT_MAX_AGE_NS = 500_000_000
OUTPUT_TIMEOUT_NS = 2_000_000_000


def fresh_dispatch(now, deadline):
    # The client fixes the deadline at dispatch, including all queueing time.
    return deadline < 1 << 63 and 0 <= now - (deadline - OUTPUT_TIMEOUT_NS) < OUTPUT_MAX_AGE_NS


def check(status):
    if status < 0:
        raise OSError(-status, os.strerror(-status))


@contextmanager
def control(card, source, *, outputs=False, preamps=False, direct=False, output_ready=None):
    """Use libasound's hardware backend directly, without config or plugins."""
    if direct and not preamps:
        raise ValueError("input monitoring requires panel preamps")
    if preamps and not outputs:
        raise ValueError("panel preamps require output control")
    lib = c.CDLL("libasound.so.2")
    handle = c.c_void_p()
    # ALSA's ID, info and value types are opaque. Let libasound size
    # and populate them, including the native alignment of INTEGER64.
    def allocate(kind):
        size = getattr(lib, f"snd_ctl_elem_{kind}_sizeof")
        size.restype = c.c_size_t
        return c.create_string_buffer(size())

    ident, info, value = map(allocate, ("id", "info", "value"))
    lib.snd_ctl_elem_id_set_interface(ident, 0)  # SND_CTL_ELEM_IFACE_CARD
    name = PANEL_NAME if preamps else OUTPUTS_NAME if outputs else NAME
    lib.snd_ctl_elem_id_set_name(ident, MIXER_NAME if direct else name)
    lib.snd_ctl_elem_info_set_id(info, ident)
    lib.snd_ctl_elem_value_set_id(value, ident)

    def verify():
        try:
            if source.binding() != source.identity:
                raise ValueError("panel device changed")
        except (OSError, ValueError) as error:
            raise OSError("panel device changed") from error

    def write(operation, target, generation, deadline):
        # Only the request itself may return a definitive refusal. Never
        # confuse an ESTALE from the binding checks with that receipt.
        verify()
        if not fresh_dispatch(time.clock_gettime_ns(time.CLOCK_BOOTTIME), deadline):
            return False
        fields = (operation, target, generation, deadline)
        for index, field in enumerate(fields):
            lib.snd_ctl_elem_value_set_integer64(value, index, c.c_longlong(field))
        # Card verification can stall after the worker leaves its queue.
        if ((output_ready is not None and not output_ready())
                or not fresh_dispatch(time.clock_gettime_ns(time.CLOCK_BOOTTIME), deadline)):
            return False
        rc = lib.snd_ctl_elem_write(handle, value)
        verify()
        if rc in (-errno.ESTALE, -errno.EALREADY, -errno.EBUSY):
            return False
        check(rc)
        return True

    verify()
    check(lib.snd_ctl_hw_open(c.byref(handle), f"hw:{card}".encode(), card, 0))
    try:
        verify()
        check(lib.snd_ctl_elem_info(handle, info))
        if (lib.snd_ctl_elem_info_get_type(info) != INTEGER64 or
                lib.snd_ctl_elem_info_get_count(info) != 4 or
                not lib.snd_ctl_elem_info_is_writable(info) or
                not lib.snd_ctl_elem_info_is_volatile(info) or
                lib.snd_ctl_elem_info_is_readable(info) or lib.snd_ctl_elem_info_is_user(info)):
            raise ValueError("unexpected Twin control")
        check(lib.snd_ctl_elem_lock(handle, ident))
        yield write if outputs else partial(write, 2, 1)
    finally:
        check(lib.snd_ctl_close(handle))
