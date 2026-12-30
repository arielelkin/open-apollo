# SPDX-License-Identifier: GPL-2.0-only
"""Private pair-specific profiles for a single stereo EQP-1A Legacy at 48 kHz."""
import hashlib
import json

import eqp_table
from desktop_classics import Profile

KEY = "eqpst"
CODE = 12
PAIRS = ((24, 25), (26, 27))
PROFILES = (
    Profile(CODE, 2067,
            "7446cd352312829336add5647308a00d108f0380c11155f30330baca6b0f6dac",
            "842c18336a3c9410846cd33242f0b26b47db23f67478ee98206fe90005b1344c"),
    Profile(CODE, 2067,
            "5b5f1654006fcb647eb48c04f7b268a4995a30336bd7fd515e4d116e47e36e72",
            "dd206715b150b532ab7826404eceb4877e3d906b687c26580bb39b431fa6db53"),
)


def _profile(pair):
    if type(pair) is not int or pair not in (0, 1):
        raise ValueError("expected Virtual pair 0 or 1")
    return PROFILES[pair]


def startup(pair, data):
    if hashlib.sha256(data).hexdigest() != _profile(pair).startup:
        raise ValueError("EQP stereo startup digest mismatch")
    calls = json.loads(data)
    if eqp_table.stereo_pair(calls) != PAIRS[pair]:
        raise ValueError("EQP stereo route differs")
    return calls


def files(pair, data):
    recipe = startup(pair, data)[0][1]
    profile = PROFILES[pair]
    return {"startup.json": profile.startup, "controls.bin": profile.controls,
            **{sha + ".bill": sha for sha in recipe["resources"][5:]}}


def load_table(pair, calls, bank):
    return eqp_table.load_table(bank, _profile(pair).controls, key=KEY, startup=calls)
