# SPDX-License-Identifier: GPL-2.0-only
"""Private data validation for paired Virtual BX 20 rehearsals at 48 kHz.

This separate catalog deliberately does not enable mono or dual-lane admission.
The caller must select one physical pair before checking any data.
"""
import hashlib
import json

import bx20_table
from desktop_classics import Profile

KEY = "bx20st"
CODE = 11
PAIRS = ((24, 25), (26, 27))
PROFILES = (
    Profile(CODE, 2181,
            "e83e2aaf3b14cd6adc4dc4d4774ad700710803aa00a74aae9baad5a2a43b18e7",
            "8f52e719bdfe03142c9dd0998f4bf57c8357fd6fb2a6895c522eee9e012c9b4d"),
    Profile(CODE, 2181,
            "1c1d60511b509acd15910e39a8619f0106f0a9dbe949d65ddb32338e8c18f88e",
            "587bd435ea908dae458d61bc9d7143dfb68211b46a93e2f17d3bc1cef1f2d2e2"),
)


def _profile(pair):
    if type(pair) is not int or pair not in (0, 1):
        raise ValueError("expected Virtual pair 0 or 1")
    return PROFILES[pair]


def startup(pair, data):
    if hashlib.sha256(data).hexdigest() != _profile(pair).startup:
        raise ValueError("BX 20 stereo startup digest mismatch")
    calls = json.loads(data)
    if bx20_table.stereo_pair(calls) != PAIRS[pair]:
        raise ValueError("BX 20 stereo route differs")
    return calls


def files(pair, data):
    recipe = startup(pair, data)[0][1]
    profile = PROFILES[pair]
    return {"startup.json": profile.startup, "controls.bin": profile.controls,
            **{sha + ".bill": sha for sha in recipe["resources"][5:]}}


def load_table(pair, calls, bank):
    return bx20_table.load_table(bank, _profile(pair).controls, key=KEY, startup=calls)
