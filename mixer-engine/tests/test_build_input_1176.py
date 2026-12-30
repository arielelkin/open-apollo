# SPDX-License-Identifier: GPL-2.0-only
"""Console 1176LN Legacy startup over synthetic carriers, without a device."""
import pytest

from native_carrier import MIC_CARRIER
from test_native_chain_composer import providers  # noqa: F401
from test_plugin_twin_mkii import Effect
from tools.build_input_1176 import startup


def effect(providers, index):
    carrier = providers(1, index)[0].carrier
    carrier._arguments["render_id"] = 2054
    provider = Effect(carrier, "Test")
    provider.slot = carrier.slot
    return provider


@pytest.mark.parametrize("mode,strip,effect_tap", [("mon", 4, 0), ("rec", 0, 4)])
def test_shared_input_startup(providers, mode, strip, effect_tap):
    calls = []
    for index in (0, 1):
        steps = startup(effect(providers, index), index, mode)
        action, recipe = steps[0]
        assert action == "create" and recipe["chain"] and recipe["stage"]
        assert recipe["render_id"] == 2054 and recipe["dsp"] == 1
        assert recipe.pop("input_pair") == (index, 32)
        start = steps.index(["start"])
        for phase in (steps[1:start], steps[start + 1:]):
            assert all(step[0] == "read" for step in phase)
            assert ["read", 0, 7, (MIC_CARRIER,)] in phase
            assert ["read", 1, 4, (strip,)] in phase
            assert ["read", 10, 4, (effect_tap,)] in phase
        calls.append(steps)
    assert calls[0] == calls[1]


@pytest.mark.parametrize("index,mode", [
    (2, "mon"), (True, "rec"), (None, "rec"), (1, "mon"), (0, "other"),
])
def test_reject_unselected_input_or_tap(providers, index, mode):
    with pytest.raises(ValueError):
        startup(effect(providers, 0), index, mode)
