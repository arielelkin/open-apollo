# SPDX-License-Identifier: GPL-2.0-only
"""Browser recording checks without running a browser or touching audio."""
from array import array
import socket

import pytest

import firefox_roundtrip as ff


def test_offline_guard(monkeypatch):
    attempted = []

    def blocked(family):
        attempted.append(family)
        raise PermissionError(13, "offline")

    monkeypatch.setattr(ff.socket, 'socket', blocked)
    ff.require_offline()
    assert attempted == [socket.AF_INET, socket.AF_INET6]

    class Available:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

    monkeypatch.setattr(ff.socket, 'socket', lambda family: Available())
    with pytest.raises(RuntimeError, match='offline service'):
        ff.require_offline()


def test_match_whole_intervals_and_silent_pauses(monkeypatch):
    # Smaller test timebase. Keep stereo samples distinct and non-periodic
    # over the search window.
    rate = 4800
    monkeypatch.setattr(ff, 'RATE', rate)
    phrase = array('h', (i % 30000 + 1 for i in range(8*rate))).tobytes()
    # Float conversion can change bits below the original S16 precision.
    source = array('i', ((v << 16) + 256 for v in array('h', phrase*3))).tobytes()
    gap = bytes(2*rate*8)
    pad = bytes(rate*8//2)
    a, b = 3*rate*8, 7*rate*8
    take = pad + source[:a] + gap + source[a:b] + gap + source[b:] + pad
    spans, offsets = ff.verify(take, phrase)
    assert len(spans) == 3 and offsets == [0, 0]
    resumed = pad + source[:a] + gap + source[a+8*128:b] + gap + source[b-8*64:] + pad
    assert ff.verify(resumed, phrase)[1] == [128, -64]
    with pytest.raises(RuntimeError, match='wrong pause duration at resume 1'):
        ff.verify(pad + source[:a] + gap + bytes(8*(rate//4+1)) +
                  source[a:b] + gap + source[b:] + pad, phrase)
    for bad in (
        take[:-1],
        take[:8*rate] + take[8*rate+8:],
        take[:8*rate] + take[8*rate:8*rate+8] + take[8*rate:],
        take[:8*rate] + take[8*rate+4:8*rate+8] + take[8*rate:8*rate+4] + take[8*rate+8:],
        pad + source[:a] + gap + source[a+8*129:b] + gap + source[b:] + pad,
        pad + source[:a] + gap[:8*rate] + gap + source[a:b] + gap + source[b:] + pad,
        pad + source[:a] + gap[:8*rate] + b'\1' + gap[8*rate+1:] + source[a:b] + gap + source[b:] + pad,
        pad + source[8:a] + gap + source[a:b] + gap + source[b:] + pad,
        take[:-len(pad)-8],
        bytes(len(take)),
    ):
        with pytest.raises(RuntimeError):
            ff.verify(bad, phrase)
