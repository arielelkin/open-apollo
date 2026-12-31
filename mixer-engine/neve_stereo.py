# SPDX-License-Identifier: GPL-2.0-only
"""Pair-bound 48 kHz Neve 88RS profiles."""
import hashlib

from classic_table import stereo_pair
from desktop_classics import Paired, Profile
import neve_table as table

STEREO = {"neve88legst": "neve88legacy", "neve88st": "neve88"}


class Strip(Paired):
    def load_table(self, pair, calls, bank):
        profile = self._profile(pair)
        startup = table._startup_hash(calls)
        header = table._HEADER.pack(table._MAGIC, self.KEY.encode(), startup)
        if (startup.hex() != profile.startup or stereo_pair(calls, profile.render_id) != self.PAIRS[pair]
                or type(bank) is not bytes or hashlib.sha256(bank).hexdigest() != profile.controls
                or not bank.startswith(header)):
            raise ValueError("unexpected stereo 88RS bank or route")
        return table._Table(STEREO[self.KEY], calls, bank)


def for_key(key):
    return Strip(key, _PINS[key])


_PINS = {
    "neve88legst": (
        Profile(52, 2080,
                "1755cf25d3484c7ae4a59557cec3ad6169f95640e098f10d584fe3499640e7fa",
                "a876ee79c0ffb23c87baea6439b16fa0442a503eede5091ae1ce924494af871e"),
        Profile(52, 2080,
                "734431bae69af36b10f94a036ef20f79d8d2d6e9e895627ac9976235cac82d20",
                "920b912c5ed4d6c9d5d795f7b3dee6ce099b66b4f7f85cee4eb86ecf2c6efb9b"),
    ),
    "neve88st": (
        Profile(53, 2190,
                "6357edad6a1714ba460384a2652c77eb8ec0e03b69cfb944ab163b7a7c96866c",
                "115731a859b94e6903abf34c80cb62527c8834884dc30277ed7940c71bb7b183"),
        Profile(53, 2190,
                "19ed0afc068379e8103805eb9ffec7ac2e52c59bf9361f5a209c1a3da34ce4c5",
                "75d19dbd5b9c0b149ae629e03f479b01ce4fe8423bd6acc838344b56e72dd1ca"),
    ),
}
