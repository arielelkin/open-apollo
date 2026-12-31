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
            "572d096be1e42004e14ae9bb92fbc69359fd9331089c858bfee034352d8672b9",
            "5372d4f100c8cecd1b819110c48fdab334d362df6e5d50856d94eb3d36ff5422"),
    Profile(CODE, 2181,
            "b5565eba3f7066224ee5f88d7ca3ab7f12e5656566611a8e69bae0122f369685",
            "38f6fb460c092cda1fbc7f4c26c4df098473b946dc3d5728f33f7e9b8e7b487a"),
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
