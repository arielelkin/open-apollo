# SPDX-License-Identifier: GPL-2.0-only
"""Pair-bound 48 kHz Neve 88RS Legacy profiles."""
import hashlib

from classic_table import stereo_pair
from desktop_classics import Paired, Profile
import neve_table as table

KEY = "neve88legst"
MONO = "neve88legacy"


class Legacy(Paired):
    def load_table(self, pair, calls, bank):
        profile = self._profile(pair)
        startup = table._startup_hash(calls)
        header = table._HEADER.pack(table._MAGIC, self.KEY.encode(), startup)
        if (startup.hex() != profile.startup or stereo_pair(calls, profile.render_id) != self.PAIRS[pair]
                or type(bank) is not bytes or hashlib.sha256(bank).hexdigest() != profile.controls
                or not bank.startswith(header)):
            raise ValueError("unexpected stereo 88RS Legacy bank or route")
        return table._Table(MONO, calls, bank)


def for_key(key):
    if key != KEY:
        raise KeyError(key)
    return Legacy(key, (
        Profile(52, 2080,
                "1755cf25d3484c7ae4a59557cec3ad6169f95640e098f10d584fe3499640e7fa",
                "a876ee79c0ffb23c87baea6439b16fa0442a503eede5091ae1ce924494af871e"),
        Profile(52, 2080,
                "734431bae69af36b10f94a036ef20f79d8d2d6e9e895627ac9976235cac82d20",
                "920b912c5ed4d6c9d5d795f7b3dee6ce099b66b4f7f85cee4eb86ecf2c6efb9b"),
    ))
