# SPDX-License-Identifier: GPL-2.0-only
"""Private pair-specific profiles for a single stereo Teletronix optical at 48 kHz."""
import hashlib
import json
from typing import NamedTuple

import classic_table
from desktop_classics import Profile


class Optical(NamedTuple):
    KEY: str
    PROFILES: tuple[Profile, Profile]
    PAIRS = ((24, 25), (26, 27))

    @property
    def CODE(self):
        return self.PROFILES[0].code

    def _profile(self, pair):
        if type(pair) is not int or pair not in (0, 1):
            raise ValueError("expected Virtual pair 0 or 1")
        return self.PROFILES[pair]

    def startup(self, pair, data):
        profile = self._profile(pair)
        if hashlib.sha256(data).hexdigest() != profile.startup:
            raise ValueError(f"{self.KEY} stereo startup digest mismatch")
        calls = json.loads(data)
        if classic_table.stereo_pair(calls, profile.render_id) != self.PAIRS[pair]:
            raise ValueError(f"{self.KEY} stereo route differs")
        return calls

    def files(self, pair, data):
        recipe = self.startup(pair, data)[0][1]
        profile = self.PROFILES[pair]
        return {"startup.json": profile.startup, "controls.bin": profile.controls,
                **{sha + ".bill": sha for sha in recipe["resources"][5:]}}

    def load_table(self, pair, calls, bank):
        return classic_table.load_table(bank, self._profile(pair).controls, key=self.KEY, startup=calls)


def for_key(key):
    return Optical(key, _PINS[key])


_PINS = {
    "grayst": (
        Profile(42, 2130,
                "7936a10920b1647d795e7427d3aedcf4c0dad6f7710cf601b82c231df8faaad6",
                "fa8a538e3d116bff2922cd2de756cd8e3893231e5356431fe9f05f287892c738"),
        Profile(42, 2130,
                "e33bda4950b8f1c5d297ec3ebcda2121753fb469a514aaf01112803c1dba855d",
                "773a24baad4ceeb6664cf5401a331b3df96726a38ae116d55ca5c8a089c68515"),
    ),
    "silverst": (
        Profile(43, 2130,
                "3ae21c06a6bae2bb911ec4b5fb09cc99f8eadda4c86a3edfb6ebe86d924467f2",
                "2fedfe6e7f8f25390963ea9d4068635a3be0ae00e0c01513643f91025becda81"),
        Profile(43, 2130,
                "41780cf8989dca83efd596d8547b42056f90040da77f713115c3b878619dfddc",
                "803a397d095850d0576851fe573f86bd7282ce61ddc5f3bd81facff44007091d"),
    ),
    "la2st": (
        Profile(44, 2130,
                "8f47304c2a6fbd23ce07d70087239633075e822c6f3cf3d2896b3213b8a88793",
                "0dabe53d56f9b381969bd825c6f468445b825879bfccde39a08a9dd57317cf99"),
        Profile(44, 2130,
                "8968e5516742fe066e7862656e3929a166fa6985a2ebd88b61c8ef3a41baf5a4",
                "d4e309de971fc8360b00698d158ec104602d4ff808e67886fe8a4a17d13acac0"),
    ),
    "la2ast": (
        Profile(45, 2075,
                "efcbc1e460fa9a34c266ca0c54a260b3109167c3eb98e6cbcdb1ab8bf902921a",
                "b7519bf2369ebaf16e658d8f75cb616d3a58f4aca065a0d19392ac4654f81ba9"),
        Profile(45, 2075,
                "1f93d56eb3b23982047c79b1eb031062892f3b29a1b167b863e5e060639b9734",
                "f7a4b149bcf7dd14d7102b40e479a210986c66cd401ec0c9124b95e43c7624a8"),
    ),
}
