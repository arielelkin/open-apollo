# SPDX-License-Identifier: GPL-2.0-only
"""Cold mono profiles for the Twin desktop owner.

The board answers for a family. Pin the exact startup transcript and
control bank separately for each member. Only data generated from an
owner's installation is read here. The mapper runs outside the service.
"""
import hashlib
import json
from typing import NamedTuple


class Profile(NamedTuple):
    code: int
    render_id: int
    startup: str
    controls: str


# UAD 12.0.0.602, 48 kHz, Virtual 1. Provision individually for hardware
# validation. Inclusion here alone neither installs nor activates an effect.
PROFILES = {
    "la2a": Profile(1, 2075,
                    "ee53261b459a33af4843603ef62fad969ab0dac5f1589dd27f41e39d36c05100",
                    "07cf7345de4e86ab855939cd6838c2965176923fbbd7846194695d29ef5a7841"),
    "gray": Profile(2, 2130,
                    "505298f4d8ad4b63e1e1a9e6dc536572a26d2585ac661204c886af679c685c02",
                    "5fb3a266c3fc007f59cd498a8bcfa65be25471e61c95a3766893a2ea545f79bc"),
    "silver": Profile(3, 2130,
                      "8a4aac98cbed20adb2d18ebb93a43106e27735f45ad9cc48732b25308efd3ae3",
                      "9abd42481a66ce6df353d525f402652548eee2877e131719d3766e5de95adc06"),
    "la2": Profile(4, 2130,
                   "1b3aaf863604a8637dc6d544722685be32fe504ea356b34fb3901b34c9dbff73",
                   "7fd7c965f31e227abb6b7fd00ad11c76772b69fd9530740e36dda1c45ea4ced6"),
    "1176se": Profile(5, 2070,
                      "222b4cc68b960d610fbc150a9186c26a59b35c68488c5042866fa5d2263f50ab",
                      "a3416c4acbd0b64256855e5e4a747792a040029610de5b94bfc960344ea8f26d"),
    "reva": Profile(6, 2120,
                    "5238f1dc593085c5d623527c1df6840750736e2fd951db67aac5091a210cce77",
                    "37b850aa17091190a913e1fe8656ce8b8fcc9dff92d29d60406c44c4bec6d2fb"),
    "ae": Profile(7, 2120,
                  "6a1d8102bcc9307d427d1cc847614b8a368806e47f41a10379fc7f14566cf57e",
                  "239ef147086dceeaa354601a2517b1e33a7583a13fe11fbb7b81590a588b8ada"),
    "bx20": Profile(9, 2181,
                    "6e919854414c5322f4e8a1323ff259c095900ba53fd938814a18edb235b28ee5",
                    "a997fa2b87d92ace560959f6ce34241e73f109e35c7768fc1f5cf78028642e2a"),
    "eqp": Profile(10, 2067,
                   "8e4306269eeda9c1c50a93bc07a8d816a884c0ef1db4b84d928119af57e79f9c",
                   "2c678a4717a34e61297f31d469cad5dd64b9e0a3a249f7b75b845b26531eced7"),
    "neve88legacy": Profile(15, 2080,
                            "46adf085c9c84b5de89a532bd5cc1313940352bc9f7c17c162153ecb637bfe93",
                            "bb8f74e22bcb625bd881e9daf4f5be082b8f647b7e77b33723305e66e052d568"),
    "neve88": Profile(16, 2190,
                      "addb34b02e8c1452bb7f780bc1c962ea2d02565e0e07e6bd4ee269c459e76afd",
                      "283a2ef3751108864e60632eef02c0c84c7fbf438124077d5923ea753708fc7e"),
}

# Live-only recipes for the four-lane transport. Never accept these as a
# fixed cold-session insert on older installations.
LIVE_ONLY = frozenset(("neve88legacy", "neve88"))


def startup(key, data):
    profile = PROFILES[key]
    if hashlib.sha256(data).hexdigest() != profile.startup:
        raise ValueError(f"{key} startup digest mismatch")
    calls = json.loads(data)
    if calls[0][1]["render_id"] != profile.render_id:
        raise ValueError("wrong board family")
    return calls


def files(key, data):
    # The first five modules are the already pinned and resident strips.
    recipe = startup(key, data)[0][1]
    return {"startup.json": PROFILES[key].startup, "controls.bin": PROFILES[key].controls,
            **{sha + ".bill": sha for sha in recipe["resources"][5:]}}


def load_table(key, calls, bank):
    if key == "bx20":
        from bx20_table import load_table
    elif key == "eqp":
        from eqp_table import load_table
    elif key in LIVE_ONLY:
        from neve_table import load_table
    elif key in ("1176se", "reva", "ae"):
        from fet_table import load_table
    else:
        from classic_table import load_table
    return load_table(bank, PROFILES[key].controls, key=key, startup=calls)


def write_count(commands):
    """Count complete WRITE blocks, as ua_inst_cmd_copy does."""
    i = count = 0
    while i < len(commands):
        length = commands[i] & 0xffff
        if commands[i] >> 16 != 0x14 or not 4 <= length <= len(commands) - i:
            raise ValueError("invalid DSP write span")
        count += 1
        i += length
    return count
