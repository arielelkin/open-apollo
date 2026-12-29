# SPDX-License-Identifier: GPL-2.0-only
"""Owner side of vst3/control_port.h. Run on the Virtual 1 lease thread.

The worker inherits one end of a local SOCK_SEQPACKET pair. Register the
other end with the owner's event loop only while duplex PCM is running.
Service one request per readiness event. A transport or readback error
terminates this session. The owner remains responsible for stopping PCM
before retiring the insert.
"""
import socket
import struct
import time


_REQUEST = struct.Struct('=8I')
_REPLY = struct.Struct('=5I')
NO_NEEDLE = 0xffffffff


class ControlPort:
    """Five requested positions in, one confirmed change at most per turn."""

    def __init__(self, sock, controls):
        if sock.family != socket.AF_UNIX or sock.type != socket.SOCK_SEQPACKET:
            raise ValueError('expected an inherited Unix seqpacket socket')
        self.sock = sock
        self.controls = controls
        self._meter_due = 0
        self._stream = None
        self._needle = NO_NEEDLE

    def service(self):
        """Return (ticket, edited ordinal, reached target, new meter sample).

        A sample is (vendor float, calibrated travel), or None between
        polls. Never hold a second request or schedule work after teardown.
        """
        data = self.sock.recv(_REQUEST.size + 1, socket.MSG_DONTWAIT)
        if len(data) != _REQUEST.size:
            raise ValueError('missing or malformed 1176 control request')
        fields = _REQUEST.unpack(data)
        ticket = fields[:3]
        if not all(ticket):
            raise ValueError('inactive 1176 control ticket')
        # Virtual1176 validates all five targets before the first I/O.
        # Bound the *whole* sequence, not each read and write separately.
        # Leave one final ioctl timeout before the PCM peer's two-second limit.
        deadline = time.monotonic() + 1.
        edited, reached = self.controls.service(fields[3:], deadline=deadline)
        sample = None
        now = time.monotonic()
        if self._stream != ticket[:2]:
            self._needle = NO_NEEDLE
        if now < deadline and (now >= self._meter_due or self._stream != ticket[:2]):
            sample = self.controls.meter(deadline=deadline)
            travel = sample[1]
            self._needle = NO_NEEDLE if travel is None else round(travel * 65536)
            # The worker already polls every eight periods at rest. Limit
            # only the extra reads during edits, with room for normal jitter.
            self._meter_due = now + 1 / 32
            self._stream = ticket[:2]
        response = _REPLY.pack(*ticket, int(reached), self._needle)
        if self.sock.send(response, socket.MSG_DONTWAIT | socket.MSG_NOSIGNAL) != len(response):
            raise RuntimeError('short 1176 control reply')
        return ticket, edited, reached, sample
