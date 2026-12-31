# SPDX-License-Identifier: GPL-2.0-only
"""Private pair-specific profiles for a single stereo Teletronix LA-2A Gray at 48 kHz."""
import hashlib
import json

import classic_table
from desktop_classics import Profile

KEY = "grayst"
CODE = 42
PAIRS = ((24, 25), (26, 27))
PROFILES = (
    Profile(CODE, 2130,
            "7936a10920b1647d795e7427d3aedcf4c0dad6f7710cf601b82c231df8faaad6",
            "fa8a538e3d116bff2922cd2de756cd8e3893231e5356431fe9f05f287892c738"),
    Profile(CODE, 2130,
            "e33bda4950b8f1c5d297ec3ebcda2121753fb469a514aaf01112803c1dba855d",
            "773a24baad4ceeb6664cf5401a331b3df96726a38ae116d55ca5c8a089c68515"),
)


def _profile(pair):
    if type(pair) is not int or pair not in (0, 1):
        raise ValueError("expected Virtual pair 0 or 1")
    return PROFILES[pair]


def startup(pair, data):
    if hashlib.sha256(data).hexdigest() != _profile(pair).startup:
        raise ValueError("Gray stereo startup digest mismatch")
    calls = json.loads(data)
    if classic_table.stereo_pair(calls, 2130) != PAIRS[pair]:
        raise ValueError("Gray stereo route differs")
    return calls


def files(pair, data):
    recipe = startup(pair, data)[0][1]
    profile = PROFILES[pair]
    return {"startup.json": profile.startup, "controls.bin": profile.controls,
            **{sha + ".bill": sha for sha in recipe["resources"][5:]}}


def load_table(pair, calls, bank):
    return classic_table.load_table(bank, _profile(pair).controls, key=KEY, startup=calls)
