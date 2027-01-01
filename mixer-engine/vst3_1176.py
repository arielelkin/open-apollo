# SPDX-License-Identifier: GPL-2.0-only
"""Desktop session publication and Virtual 1 owner control.

For vst3/control_port.h, the worker inherits one end of a local
SOCK_SEQPACKET pair. Register the other end with the owner's event loop
on the Virtual 1 lease thread only while duplex PCM is running.
Service one request per readiness event. A transport or readback error
terminates this session. The owner remains responsible for stopping PCM
before retiring the insert.
"""
import os
import re
import secrets
import socket
import stat
import struct
import time
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path


_REQUEST = struct.Struct('=8I')
_NAMED_REQUEST = struct.Struct('=9I')
_REPLY = struct.Struct('=5I')
NO_NEEDLE = 0xffffffff


@contextmanager
def published_session(runtime, session, peer_uid, *, key='1176'):
    """Publish a ready worker's locator for the lifetime of the context.

    Enter as the desktop user after verifying readiness of the worker
    with the matching session name and UID.
    """
    uid = os.getuid()
    if not uid or os.geteuid() != uid:
        raise PermissionError('use the unprivileged desktop account')
    if type(peer_uid) is not int or not 0 < peer_uid < 0xffffffff:
        raise ValueError('invalid 1176 worker UID')
    match = re.fullmatch(r'(?:insert|test)-[0-9a-f]{24}', session)
    if not match:
        raise ValueError('invalid 1176 session name')
    payload = f'{peer_uid} {match.group()}\n'.encode('ascii')

    runtime = Path(runtime)
    folder = 'open-apollo'
    if not isinstance(key, str) or not re.fullmatch('[a-z0-9]{1,12}', key):
        raise ValueError('invalid insert key')
    marker = key + '.active'
    if not runtime.is_absolute():
        raise ValueError('XDG runtime directory must be absolute')
    path = runtime / folder / marker
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        root_fd = os.open(runtime, flags)
        stack.callback(os.close, root_fd)
        root = os.fstat(root_fd)
        if root.st_uid != uid or stat.S_IMODE(root.st_mode) != 0o700:
            raise PermissionError('need a private XDG runtime directory')
        if len(os.fsencode(path)) >= os.fpathconf(root_fd, 'PC_PATH_MAX'):
            raise ValueError('1176 locator path is too long')

        with suppress(FileExistsError):
            os.mkdir(folder, 0o700, dir_fd=root_fd)
        folder_fd = os.open(folder, flags, dir_fd=root_fd)
        stack.callback(os.close, folder_fd)
        directory = os.fstat(folder_fd)
        if directory.st_uid != uid or stat.S_IMODE(directory.st_mode) != 0o700:
            raise PermissionError('need a private open-apollo runtime directory')

        temporary = '.1176-' + secrets.token_hex(12)
        file_fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                          0o600, dir_fd=folder_fd)
        stack.callback(os.close, file_fd)
        try:
            try:
                os.fchmod(file_fd, 0o600)
                if os.write(file_fd, payload) != len(payload):
                    raise OSError('short 1176 locator write')
                # The destination becomes visible only after a complete write.
                os.link(temporary, marker, src_dir_fd=folder_fd, dst_dir_fd=folder_fd,
                        follow_symlinks=False)
            finally:
                os.unlink(temporary, dir_fd=folder_fd)
            yield path
        finally:
            # Retain the descriptor so a replacement cannot reuse this inode.
            with suppress(FileNotFoundError):
                active = os.stat(marker, dir_fd=folder_fd, follow_symlinks=False)
                if os.path.samestat(os.fstat(file_fd), active):
                    os.unlink(marker, dir_fd=folder_fd)


class ControlPort:
    """Validated positions in, one confirmed change at most per turn."""

    def __init__(self, sock, controls, *, code=0):
        if sock.family != socket.AF_UNIX or sock.type != socket.SOCK_SEQPACKET:
            raise ValueError('expected an inherited Unix seqpacket socket')
        self.sock = sock
        self.controls = controls
        self._code = code
        self._request = _NAMED_REQUEST if code else _REQUEST
        if code:
            width = len(controls.values)
            if width > 64:
                raise ValueError("unsupported insert position count")
            if width > 5:
                self._request = struct.Struct(f"={4 + width}I")
        self._meter_due = 0
        self._stream = None
        self._needle = NO_NEEDLE

    def service(self):
        """Return (ticket, edited ordinal, reached target, new meter sample).

        A sample holds raw vendor data and normalized travel (or an 88RS
        frame packet divided by 65536), or None between polls. Never hold
        a second request or schedule work after teardown.
        """
        data = self.sock.recv(self._request.size + 1, socket.MSG_DONTWAIT)
        if len(data) != self._request.size:
            raise ValueError('missing or malformed insert control request')
        fields = self._request.unpack(data)
        if self._code:
            # A family licence can cover several incompatible DSP programs.
            if fields[0] != self._code:
                raise ValueError('wrong insert class')
            fields = fields[1:]
        ticket = fields[:3]
        if not all(ticket):
            raise ValueError('inactive 1176 control ticket')
        # The owner validates all targets before the first I/O.
        # Bound the *whole* sequence, not each read and write separately.
        # Leave the final one-second ioctl and a scheduling margin inside
        # the PCM peer's two-second limit.
        deadline = time.monotonic() + .85
        edited, reached = self.controls.service(fields[3:], deadline=deadline)
        sample = None
        now = time.monotonic()
        if self._stream != ticket[:2]:
            self._needle = NO_NEEDLE
        if (self.controls.meter is not None and now < deadline
                and (now >= self._meter_due or self._stream != ticket[:2])):
            sample = self.controls.meter(deadline=deadline)
            travel = sample[1]
            self._needle = NO_NEEDLE if travel is None else round(travel * 65536)
            # The worker already polls every eight periods at rest. Limit
            # only the extra reads during edits, with room for normal jitter.
            self._meter_due = now + 1 / 32
            self._stream = ticket[:2]
        response = _REPLY.pack(*ticket, int(reached), self._needle)
        try:
            sent = self.sock.send(response, socket.MSG_DONTWAIT | socket.MSG_NOSIGNAL)
        except (BrokenPipeError, ConnectionResetError):
            # The DSP operation already completed. Preserve its receipt for
            # the owner even when the last PCM worker just exited.
            return ticket, edited, reached, sample
        if sent != len(response):
            raise RuntimeError('short 1176 control reply')
        return ticket, edited, reached, sample
