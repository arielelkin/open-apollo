"""State tree: thread-safe saves and internal change observers.

Ported from the Codex daemon (test_session_checkpoint.py,
test_session_dirty.py): the debounced save runs on a Timer thread while a
checkpoint (save_now) runs on the event loop; observers see changes without
being wire clients.
"""

import json
import threading
from unittest.mock import patch

import pytest

from console_commands import ConsoleCommands
from state_tree import StateTree

GAIN = "/devices/0/inputs/0/preamps/0/Gain/value"
FADER = "/devices/0/inputs/0/FaderLevel/value"


@pytest.fixture
def saved_tree(tree, tmp_path):
    path = tmp_path / "state.json"
    tree.enable_persistence(path)
    tree._save_delay = 3600         # no timer fires during a test
    yield tree, path
    if tree._save_timer is not None:
        tree._save_timer.cancel()


def test_save_now_waits_for_a_save_in_progress(saved_tree):
    tree, path = saved_tree
    tree.set(GAIN, 32.0)
    tree._save_timer.cancel()
    entered, release = threading.Event(), threading.Event()
    real_dump = json.dump

    def slow_dump(*args, **kwargs):
        entered.set()
        assert release.wait(3), "test write never released"
        return real_dump(*args, **kwargs)

    with patch("state_tree.json.dump", side_effect=slow_dump), \
            patch("state_tree.log.error") as errors:
        pending = threading.Thread(target=tree._save_state)
        pending.start()
        assert entered.wait(3)
        checkpoint = threading.Thread(target=tree.save_now)
        checkpoint.start()
        release.set()
        pending.join(3)
        checkpoint.join(3)
        assert not pending.is_alive() and not checkpoint.is_alive()
        errors.assert_not_called()      # no lost rename of a shared .tmp
    assert json.loads(path.read_text()) == {GAIN: 32.0}
    assert not path.with_suffix(".tmp").exists()


def test_failed_write_keeps_the_previous_file(saved_tree, caplog):
    tree, path = saved_tree
    tree.set(GAIN, 32.0)
    tree.save_now()
    before = path.read_bytes()
    tree.set(GAIN, 40.0)
    with patch("state_tree.Path.rename", side_effect=OSError("disk full")):
        tree.save_now()
    assert path.read_bytes() == before
    assert "disk full" in caplog.text


def test_save_encodes_a_snapshot(saved_tree):
    """A change on the event loop while the Timer thread encodes must not
    break the save (json.dump walks the dict in Python)."""
    tree, path = saved_tree
    tree.set(GAIN, 32.0)
    real_dump = json.dump

    def mutating_dump(obj, *args, **kwargs):
        tree._dirty[FADER] = -6.0           # what the event loop may do
        return real_dump(obj, *args, **kwargs)

    with patch("state_tree.json.dump", side_effect=mutating_dump):
        tree.save_now()
    assert json.loads(path.read_text()) == {GAIN: 32.0}


def test_observer_sees_changes_without_a_subscription(tree):
    seen = []
    tree.register_change_observer("obs", lambda p, v: seen.append((p, v)))
    tree.set(FADER, -4.0, source_client="obs")    # exclusion is for clients
    tree.add_runtime_property("/devices/0/inputs/97/FaderLevel",
                              {"type": "float", "value": 0.0})
    tree.set("/devices/0/inputs/97/FaderLevel/value", -1.0)
    tree.set(FADER, -4.0)                         # unchanged: no notification
    assert seen == [(FADER, -4.0),
                    ("/devices/0/inputs/97/FaderLevel/value", -1.0)]
    tree.unsubscribe_all("obs")
    tree.unregister_callback("obs")
    tree.set(FADER, -5.0)
    assert seen[-1] == (FADER, -5.0)
    tree.unregister_change_observer("obs")
    tree.set(FADER, -6.0)
    assert seen[-1] == (FADER, -5.0)


def test_failing_observer_keeps_client_delivery(tree, caplog):
    got = []
    tree.register_callback("client", lambda p, v: got.append((p, v)))
    tree.subscribe("client", FADER)

    def broken(path, value):
        raise RuntimeError("observer fixture failure")

    tree.register_change_observer("broken", broken)
    tree.set(FADER, -4.0)
    assert got == [(FADER, -4.0)]
    assert "observer fixture failure" in caplog.text


def test_hardware_false_still_notifies_observers(tree):
    writes, seen = [], []
    tree.on_set = lambda *a: writes.append(a)
    tree.register_change_observer("obs", lambda p, v: seen.append(p))
    tree.set(FADER, -3.0, hardware=False)
    assert writes == [] and seen == [FADER]


def test_new_tree_has_no_observers():
    assert StateTree()._change_observers == {}


TAP = "/devices/0/inputs/7/RecordPreEffects"
TAP_VALUE = TAP + "/value"


def tap_tree(path, **kwargs):
    tree = StateTree()
    tree.add_runtime_property(TAP, {"type": "bool", "value": False})
    tree.enable_persistence(path, **kwargs)
    return tree


@pytest.mark.parametrize("first,second", [
    (TAP_VALUE, TAP),
    (TAP, TAP_VALUE),
    ("devices//0/inputs/7//RecordPreEffects/values///", TAP),
])
def test_last_record_tap_edit_survives_restart(tmp_path, first, second):
    path = tmp_path / "state.json"
    tree = tap_tree(path)
    writes, seen = [], []
    tree.on_set = lambda p, v: writes.append((p, v))
    tree.register_callback("client", lambda p, v: seen.append((p, v)))
    tree.subscribe("client", first)
    tree.subscribe("client", second)
    edits = [(first, True), (second, False), (first, True)]
    for key, value in edits:
        assert tree.set(key, value)
    tree.save_now()
    assert writes == seen == edits
    assert tree._base == {TAP_VALUE: False}
    assert tap_tree(path).get_value(TAP) is True
    assert json.loads(path.read_text()) == {TAP_VALUE: True}


@pytest.mark.parametrize("policy", [True, False])
def test_matching_saved_taps_preserve_choice_and_deferred_intent(tmp_path, policy):
    path = tmp_path / "state.json"
    slot = "/devices/0/inputs/7/effects/0/EffectName/value"
    path.write_text(json.dumps({TAP: policy, TAP + "/values": policy, slot: "fx"}))
    tree = tap_tree(path, restore_filter=lambda p: p != slot)
    assert tree.get_value(TAP) is policy
    assert tree.restored == 1
    assert tree._deferred_saved == {slot: "fx"}
    tree.save_now()
    assert json.loads(path.read_text()) == {TAP_VALUE: policy, slot: "fx"}


@pytest.mark.parametrize("saved", [
    {TAP: True, TAP_VALUE: False},
    {TAP_VALUE: False, TAP: True},
    {TAP: 0}, {TAP: "false"}, {TAP: None}, {TAP: True, TAP_VALUE: 1},
])
def test_uncertain_saved_tap_warns_and_uses_mon_until_explicit_choice(tmp_path, caplog, saved):
    path = tmp_path / "state.json"
    path.write_text(json.dumps(saved))
    tree = tap_tree(path)
    assert tree.get_value(TAP) is True
    assert TAP in caplog.text and "UAD MON" in caplog.text
    tree.save_now()
    restarted = tap_tree(path)
    assert restarted.get_value(TAP) is True
    assert restarted.set(TAP, False)
    restarted.save_now()
    assert json.loads(path.read_text()) == {TAP_VALUE: False}
    assert tap_tree(path).get_value(TAP) is False


def test_record_tap_restore_is_scoped_to_each_resolved_input(tmp_path):
    path = tmp_path / "state.json"
    other = "/devices/1/inputs/7/RecordPreEffects"
    unrelated = "/devices/0/outputs/7/RecordPreEffects"
    path.write_text(json.dumps({TAP: False, TAP_VALUE: True, other: False,
                                unrelated: False}))
    tree = StateTree()
    for key in (TAP, other, unrelated):
        tree.add_runtime_property(key, {"type": "bool", "value": True})
    tree.enable_persistence(path)
    tree.save_now()
    assert tree.get_value(other) is False
    assert tree._base == {TAP_VALUE: True, other + "/value": True, unrelated: True}
    assert json.loads(path.read_text()) == {
        TAP_VALUE: True, other + "/value": False, unrelated: False,
    }


@pytest.mark.parametrize("saved", [
    {TAP: True, TAP_VALUE: False},
    {TAP_VALUE: False, TAP: True},
])
def test_new_session_uses_map_tap_after_conflicting_restore(tmp_path, saved):
    path = tmp_path / "state.json"
    path.write_text(json.dumps(saved))
    tree = tap_tree(path)
    assert tree.get_value(TAP) is True
    console = ConsoleCommands(tree, tmp_path / "sessions")
    assert console.sessions.defaults[TAP] is False
    console.post("/NewSession", {})
    tree.save_now()
    assert tree.get_value(TAP) is False
    assert tap_tree(path).get_value(TAP) is False
