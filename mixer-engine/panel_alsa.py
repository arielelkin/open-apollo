# SPDX-License-Identifier: GPL-2.0-only
"""Lease just the Twin's volatile control while the prepared session runs."""
from contextlib import contextmanager
import ctypes as c
import os
import time

from panel_control import OPERATIONS

NAME = b"Twin MkII Panel Request"
INTEGER64 = 6  # SND_CTL_ELEM_TYPE_INTEGER64


def check(status):
    if status < 0:
        raise OSError(-status, os.strerror(-status))


@contextmanager
def control(card, source):
    """Use libasound's hardware backend directly, without config or plugins."""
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
    lib.snd_ctl_elem_id_set_name(ident, NAME)
    lib.snd_ctl_elem_info_set_id(info, ident)
    lib.snd_ctl_elem_value_set_id(value, ident)

    def verify():
        try:
            if source.binding() != source.identity:
                raise ValueError("panel device changed")
        except (OSError, ValueError) as error:
            raise OSError("panel device changed") from error

    def write(change):
        # Only the request itself may return a definitive refusal. Never
        # confuse an ESTALE from the binding checks with that receipt.
        verify()
        if time.clock_gettime_ns(time.CLOCK_BOOTTIME) >= change.deadline:
            raise OSError("panel change expired")
        fields = (OPERATIONS.index(change.operation) + 1, change.target,
                  change.generation, change.deadline)
        for index, field in enumerate(fields):
            lib.snd_ctl_elem_value_set_integer64(value, index, c.c_longlong(field))
        check(lib.snd_ctl_elem_write(handle, value))
        verify()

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
        yield write
    finally:
        check(lib.snd_ctl_close(handle))
