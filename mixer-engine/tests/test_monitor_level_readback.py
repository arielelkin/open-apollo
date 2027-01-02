"""Monitor / headphone level readback publishes dB and tapered on every raw
step (ported from the Codex daemon's 286eee4, test_monitor_level_sync.py).

Below -55.5 dB a 0.5 dB step moves the tapered value by 0.00044, under the
old 0.002 threshold, so a slow knob turn there never reached Console.
"""

import pytest

from conftest import make_readback
from hardware import monitor_hw_to_tapered
from ua_mixer_daemon import MixerDaemon

MON = "/devices/0/outputs/18"


@pytest.fixture
def daemon(router, tree, backend):
    d = MixerDaemon(tree, router)
    writes = []
    tree.on_set = lambda *a: writes.append(a)
    d.writes = writes
    return d


def sync(d, backend, router, last=None, **kw):
    backend.readback = (1, make_readback(**kw))
    rb = router.poll_hw_readback()
    d._sync_hw_readback(rb, last if last is not None else {})
    return rb


def test_half_db_step_updates_both_without_writes(daemon, backend, router):
    sync(daemon, backend, router, mon_raw=106)
    assert daemon.state.get_value(f"{MON}/CRMonitorLevel/value") == -43.0
    assert daemon.state.get_value(f"{MON}/CRMonitorLevelTapered/value") == \
        monitor_hw_to_tapered(106)
    assert daemon.writes == [] and backend.mixer_params == []


@pytest.mark.parametrize("returned", [False, True])
def test_last_physical_move_survives_set_suppression(
        daemon, backend, router, monkeypatch, returned):
    """The poller keeps advancing last_rb, even while delivery is paused."""
    clock = 100.0
    monkeypatch.setattr("ua_mixer_daemon.time.monotonic", lambda: clock)
    pre = "/devices/0/inputs/0/preamps/0"
    hp = "/devices/0/outputs/19"
    alt = "/devices/0/AltMonSelection"
    for prop in ("CRMonitorLevel", "CRMonitorLevelTapered"):
        daemon.state.add_runtime_property(f"{hp}/{prop}", {"type": "float", "value": 0.0})
    values = (f"{MON}/CRMonitorLevel", f"{hp}/CRMonitorLevel", f"{pre}/Gain", alt)
    initial = dict(mon_raw=70, hp1_raw=60, gains_c=(11, 12, 13, 14), altmon=0)
    changed = dict(mon_raw=72, hp1_raw=61, gains_c=(12, 12, 13, 14), altmon=2)
    prev = sync(daemon, backend, router, **initial)
    # A client SET has already changed the UI. Mix base and /value aliases.
    requested = (-40.0, -30.0, 27.0, 1)
    for path, target in zip(values, requested):
        daemon._push_to_clients(path, target)
    pending = (values[0] + "Tapered/value", values[1], values[2] + "Tapered", alt + "/value")
    daemon._readback_suppress.update(dict.fromkeys(pending, clock))
    clock += 0.1
    prev = sync(daemon, backend, router, last=prev, **changed)
    final = initial if returned else changed
    clock += 1.8
    prev = sync(daemon, backend, router, last=prev, **final)
    get = lambda: tuple(daemon.state.get_value(p + "/value") for p in values)
    assert get() == requested
    clock += 0.2
    last = sync(daemon, backend, router, last=prev, **final)
    expected = (-61, -66, 20, 0) if returned else (-60, -65.5, 21, 2)
    assert get() == expected
    assert daemon.state.get_value(values[0] + "Tapered") == monitor_hw_to_tapered(final["mon_raw"])
    assert router._gain_last[0][0] == expected[2]
    assert all(p not in daemon._readback_suppress for p in pending)
    # One reconciliation only. Neither repeat nor write through the DSP.
    pushes = []
    monkeypatch.setattr(daemon, "_push_to_clients", lambda p, v: pushes.append((p, v)))
    sync(daemon, backend, router, last=last, **final)
    assert not pushes and not daemon.writes and not backend.mixer_params


def test_slow_turn_below_minus_55_db_is_published(daemon, backend, router):
    first = sync(daemon, backend, router, mon_raw=50)
    seen = []
    daemon.state.register_callback("c", lambda p, v: seen.append((p, v)))
    daemon.state.subscribe("c", f"{MON}/CRMonitorLevel/value")
    sync(daemon, backend, router, last=first, mon_raw=51)
    assert seen == [(f"{MON}/CRMonitorLevel/value", -70.5)]


def test_unchanged_raw_pushes_nothing(daemon, backend, router):
    first = sync(daemon, backend, router, mon_raw=120)
    seen = []
    daemon.state.register_callback("c", lambda p, v: seen.append(p))
    daemon.state.subscribe("c", MON)
    sync(daemon, backend, router, last=first, mon_raw=120)
    assert not [p for p in seen if "CRMonitorLevel" in p]


def test_client_set_suppresses_the_level_readback(daemon, backend, router):
    first = sync(daemon, backend, router, mon_raw=120)
    daemon._readback_suppress[f"{MON}/CRMonitorLevel/value"] = \
        __import__("time").monotonic()
    sync(daemon, backend, router, last=first, mon_raw=140)
    assert daemon.state.get_value(f"{MON}/CRMonitorLevel/value") == -36.0


def test_headphone_levels_publish_db_too(daemon, backend, router, tree):
    for out in (19, 20):
        for ctl, val in (("CRMonitorLevel", -96.0),
                         ("CRMonitorLevelTapered", 0.0)):
            tree.add_runtime_property(f"/devices/0/outputs/{out}/{ctl}",
                                      {"type": "float", "value": val})
    sync(daemon, backend, router, mon_raw=100, hp1_raw=120, hp2_raw=60)
    get = daemon.state.get_value
    assert get("/devices/0/outputs/19/CRMonitorLevel/value") == -36.0
    assert get("/devices/0/outputs/20/CRMonitorLevel/value") == -66.0
    assert get("/devices/0/outputs/20/CRMonitorLevelTapered/value") == \
        monitor_hw_to_tapered(60)
    assert daemon.writes == []
