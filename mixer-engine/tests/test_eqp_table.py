# SPDX-License-Identifier: GPL-2.0-only
"""Synthetic EQP startup, complete joint grid and failed readback tests."""
import hashlib
import struct
from unittest.mock import Mock

import pytest

import eqp_table as table
from tools.compile_eqp import ORDINALS, compile_records, sweep


def fixture():
    cold = 3 * 33 * 33
    startup = [["create", {"render_id": 2067}], ["read", 10, 7, [13, 0, 1, 13]],
               ["read", 13, 7, [12, 0] + [cold] * 14], ["read", 13, 23, [cold, cold]],
               ["read", 13, 32, [12]], ["start"]]
    raw = table._HEADER.pack(table._MAGIC, table._startup_hash(startup))
    raw += b"".join(struct.pack("<I", i) * 16 for i in range(4 * 33 * 33))
    return raw, startup


def load(raw, startup):
    return table.load_table(raw, hashlib.sha256(raw).hexdigest(), key="eqp", startup=startup)


def test_all_eqp_cells_mixed_edits_and_restore():
    raw, startup = fixture()
    t = load(raw, startup)
    records = []
    for ordinal, position in sweep():
        target = list(t.values)
        target[ORDINALS.index(ordinal)] = position
        edit = t.plan(tuple(target))
        if edit is None:
            continue
        seq = 14 + 3 * len(records)
        assert edit.words[3] == edit.words[-1] == seq
        assert edit.before == t.observations
        assert edit.after[0][2][:2] == (seq, 0)
        calls = [["read", *span] for span in edit.before] + [["write", list(edit.words)]]
        calls.extend(["read", *span] for span in edit.after)
        records.append((edit.values, calls))
        t.commit(edit, edit.after)
    assert t.values == (0, 3, 0, 0, 0)
    assert compile_records(startup, records) == raw
    with pytest.raises(ValueError, match="restore"):
        compile_records(startup, records[:-1])
    records[-1][1][4][1][8] += 1
    with pytest.raises(ValueError, match="history-dependent"):
        compile_records(startup, records)
    records[-1][1][4][1][8] -= 1
    records[-1][1][-1][2] += 1
    with pytest.raises(ValueError, match="transaction differs"):
        compile_records(startup, records)


def test_eqp_digest_cold_preset_and_retirement():
    raw, startup = fixture()
    with pytest.raises(ValueError):
        table.load_table(raw, "0"*64, key="eqp", startup=startup)
    with pytest.raises(ValueError):
        load(raw[:-4], startup)
    with pytest.raises(ValueError):
        load(raw[:-4] + struct.pack("<I", 0x7f800000), startup)
    with pytest.raises(ValueError):
        load(raw, startup[:-1])
    t = load(raw, startup)
    assert t.plan((511, 3, 0, 0, 0)) is None
    for target in [(1,), (0, 4, 0, 0, 0), (False, 3, 0, 0, 0), (0, 3, 0, 0, 1),
                   (1024, 2, 0, 0, 0), (0, 3, 32769, 0, 0)]:
        with pytest.raises(ValueError):
            t.plan(target)
    edit = t.plan((512, 3, 0, 0, 0))
    assert edit.values == (1024, 3, 0, 0, 0)
    with pytest.raises(RuntimeError):
        t.plan(edit.values)
    with pytest.raises(ValueError):
        t.commit(edit, edit.after[:-1])
    assert t.values == (0, 3, 0, 0, 0)
    with pytest.raises(RuntimeError):
        t.plan(edit.values)
    startup[2][3][2] += 1
    with pytest.raises(ValueError, match="cold response"):
        load(raw[:8] + table._startup_hash(startup) + raw[40:], startup)


def test_eqp_desktop_rejects_unpinned_data_and_retires_on_bad_readback(monkeypatch):
    import desktop_classics as profiles
    from legacy_1176 import VirtualControls
    from plugin_driver import NativeInstance

    raw, startup = fixture()
    profile = profiles.PROFILES["eqp"]
    assert (profile.code, profile.render_id) == (10, 2067)
    with pytest.raises(ValueError, match="startup digest"):
        profiles.startup("eqp", b"[]")
    with pytest.raises(ValueError, match="unexpected EQP"):
        profiles.load_table("eqp", startup, raw)

    pinned = profile._replace(controls=hashlib.sha256(raw).hexdigest())
    monkeypatch.setitem(profiles.PROFILES, "eqp", pinned)
    bank = profiles.load_table("eqp", startup, raw)
    # Live verification and prior state match. The setter returns stale data.
    cold = [words for _, _, words in bank.observations]
    service = Mock(side_effect=[*cold, *cold, (), *cold[1:]])
    controls = VirtualControls(service, NativeInstance(1, 1, 2), bank)
    controls.verify()
    with pytest.raises(ValueError, match="unconfirmed EQP"):
        controls.service((1024, 1, 2048, 0, 0))
    with pytest.raises(RuntimeError, match="retired"):
        controls.service((1024, 1, 2048, 0, 0))
    assert sum("writes" in c.kwargs for c in service.call_args_list) == 1
    assert controls.values == (0, 3, 0, 0, 0)
