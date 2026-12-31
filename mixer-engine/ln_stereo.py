# SPDX-License-Identifier: GPL-2.0-only
"""Factory 1176LN Legacy on either aligned 48 kHz Virtual pair."""
import json

from desktop_classics import Paired, Profile
import legacy_1176_table as legacy


class _FactoryPair(legacy._Table):
    # The paired CREATE uses Virtual rows, without the two mono drive edits.
    _initial = legacy.INPUT_INITIAL


class LegacyLN(Paired):
    def load_table(self, pair, calls, bank):
        # The bank itself has no route header. Recheck the supplied transcript
        # against the selected pair, including its pre- and post-START widths.
        self.startup(pair, json.dumps(calls, sort_keys=True, separators=(",", ":"),
                                      allow_nan=False).encode())
        legacy._check_data(bank, self._profile(pair).controls)
        table = _FactoryPair(bank, 16)
        staged = {(r, o + i): word for _, r, o, words in calls[1:calls.index(["start"])]
                  for i, word in enumerate(words)}
        if (staged.get((1, 16)) != 200 or
                any(staged.get((r, o + i)) != word for r, o, words in table.observations
                    for i, word in enumerate(words))):
            raise ValueError("unexpected stereo LN factory observations")
        return table


_BANK = "ed485d5759c62967822f0fd0791d1f80a32ab4d5a40faa7c38b4ba0131f5583e"
_PINS = (
    Profile(49, 2054, "bf4c95dd6ca839989cd6f88a3b0fedbe85b7c5bf95d696d82c2733ef0d69db69", _BANK),
    Profile(49, 2054, "94f99ebc64241d10cf9684cc3b77a6596c53a6b49de081a875768edda55b197a", _BANK),
)


def for_key(key):
    if key != "lnst":
        raise KeyError(key)
    return LegacyLN(key, _PINS)
