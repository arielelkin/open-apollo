# SPDX-License-Identifier: GPL-2.0-only
"""Separate startup and control pins per 48 kHz stereo 1176 and Virtual pair."""
from desktop_classics import Paired, Profile
import fet_table


class FET(Paired):
    def load_table(self, pair, calls, bank):
        return fet_table.load_table(bank, self._profile(pair).controls, key=self.KEY, startup=calls)


def for_key(key):
    return FET(key, _PINS[key])


_PINS = {
    "1176sest": (
        Profile(46, 2070,
                "80d38b2e37eb93f3317b9085f156051255edbb762d958d0018ff112a6dc4c6e6",
                "20070ff1e54565f4ca65581b1686dfaba1ed951ddd35e5732eb5df158b83ef0b"),
        Profile(46, 2070,
                "ddf319503db0f21c22636d7d10873e3447f3c0301a6093e724509dec50f4cfdd",
                "5fc802fe27672c48dac6489f13fd60a05838dbc529fe4151ad31bd8c82fa4924"),
    ),
    "revast": (
        Profile(47, 2120,
                "8ea2b4e577aa1db524f8f0a2370c99068317e86785eea8926d0b5d6cf97a02af",
                "b9c9a3b93f2e80e9d6ad9c26daf743e9ffe3244f94c17b2bcdabafb9d1040b71"),
        Profile(47, 2120,
                "30daf133a1e979d67606f3e7b5b861872e30f3d53eda329d5fb61508908abfd0",
                "dd322db86d2ce1e7d01b83fa66ed8ee32222b919c6bb56315f61c22bca4c109d"),
    ),
    "aest": (
        Profile(48, 2120,
                "24bdc3277fab0cc06840b9719ed1dd74af8a784dc3edfe540b7ad2030b9d3bf1",
                "1bbb48493ab60e1561c516db201c3160337a11133e8d1bbbf26aba3e16d6c796"),
        Profile(48, 2120,
                "c058e64a7f4d369ff826fc6df38ac42b6d4aee4f32e0614bf53964214627e677",
                "3bac400ba861ebf178358b3b87ed25175f067b93642407508affc7e7251a797e"),
    ),
}
