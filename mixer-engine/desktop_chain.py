# SPDX-License-Identifier: GPL-2.0-only
"""Serial mono Mic inserts from the installed, digest-checked transcripts.

Like native_chain_composer.compose, share the carrier and module references,
rebase each effect's private rows, and tap only the Mic strip or the last
effect. No mapper, plug-in code or extra source data in the service.
"""
from copy import copy

import desktop_classics
from legacy_1176_table import Edit
from native_carrier import MAX_COMMAND_WORDS, MIC_CARRIER, blocks, check, write


def _shift(commands, base, size, *, source=10):
    result = []
    for header, addr, *body in blocks(commands):
        if not source <= addr >> 24 < source + size:
            raise ValueError("control leaves its source effect")
        result.extend((header, addr + ((base - source) << 24), *body))
    return result


class _InputTable:
    """Expose a pinned Virtual bank at Mic row 10, preserving transaction identity."""

    def __init__(self, table, size):
        self._table = table
        self._size = size
        self._pending = self._candidate = None
        self._retired = False

    def _move(self, reads):
        if any(not 6 <= row < 6 + self._size for row, _, _ in reads):
            raise ValueError("observation leaves its source effect")
        return tuple((row + 4, offset, data) for row, offset, data in reads)

    @property
    def values(self):
        return self._table.values

    @property
    def observations(self):
        return self._move(self._table.observations)

    def quantize(self, target):
        return self._table.quantize(target)

    def plan(self, target):
        if self._retired or self._pending is not None:
            raise RuntimeError("retired or unconfirmed physical edit")
        # These tables plan against a copy of the proposed memory and
        # only replace their current state on commit. Keep the original
        # bank (including its sequence) until the driver accepts the edit.
        candidate = copy(self._table)
        plan = candidate.plan(target)
        if plan is None:
            return None
        words = tuple(_shift(plan.words, 10, self._size, source=6))
        self._candidate = candidate, plan
        self._pending = Edit(plan.values, words, self._move(plan.before), self._move(plan.after))
        return self._pending

    def _take(self, edit):
        if self._retired or edit is None or edit is not self._pending:
            self._retired = True
            raise ValueError("unexpected physical edit")
        candidate = self._candidate
        self._candidate = self._pending = None
        return candidate

    def cancel_unpublished(self, edit):
        self._take(edit)

    def commit(self, edit, observed):
        candidate, plan = self._take(edit)
        self._retired = True
        if type(observed) is not tuple or observed != edit.after or any(type(r) is not int for r, _, _ in observed):
            raise ValueError("unconfirmed physical edit")
        candidate.commit(plan, tuple((r - 4, o, data) for r, o, data in observed))
        self._table = candidate
        self._retired = False


def input_table(key, source, physical, bank):
    desktop_classics.check_input(key, source, physical)
    size = len(physical[0][1]["private_rows"]) - 10
    return _InputTable(desktop_classics.load_table(key, source, bank), size)


def service_at(service, base, size):
    """Keep control tables in the coordinates of their original recipe."""
    def effect(instance, *, read=None, writes=None):
        if writes is not None and read is None:
            return service(instance, writes=_shift(writes, base, size))
        if read is None or writes is not None or not 10 <= read[0] < 10 + size:
            raise ValueError("invalid effect observation")
        return service(instance, read=(read[0] + base - 10, *read[1:]))
    return effect


def compose(calls, *, record):
    """Combine checked single-insert transcripts. Retain all coefficient reads."""
    if not 2 <= len(calls) <= 4 or type(record) is not bool:
        raise ValueError("invalid physical chain")
    recipes = [steps[0][1] for steps in calls]
    ids = [r["render_id"] for r in recipes]
    if any(ident not in desktop_classics.INPUT_LATENCY for ident in ids):
        raise ValueError("unsupported physical title")
    # Preserve the original 88RS chains byte for byte. Otherwise use the
    # first provider's own Mic initializer as native_chain_composer does.
    source = ids.index(2190) if 2190 in ids and set(ids) <= {2054, 2080, 2190} else 0
    carrier = recipes[source]
    delay = 200 - (sum(desktop_classics.INPUT_LATENCY[i] for i in ids) if record else 0)
    if delay < 0:
        raise ValueError("physical chain exceeds record delay")
    length = 1 + len(ids)
    head = {0: 0x40000000, 1: 1, 2: 1, 4: 0x22, 5: length, 7: MIC_CARRIER}
    head.update({9 + 2*i: ident for i, ident in enumerate(ids)})
    commands = write(0, head)
    strip = [block for block in blocks(carrier["commands"]) if 1 <= block[1] >> 24 < 10]
    # Only the last active geometry sets the chain's printed delay.
    # Preserve the source's earlier, title-specific Mic delay override.
    if record:
        if (strip[-2][:3] != (0x140004, 0x01000010, 0)
                or strip[-1] != tuple(write(1, {1: 1, 2: 1, 5: 256, 8: 0, 16: strip[-2][-1]}))):
            raise ValueError("unexpected physical delay blocks")
        strip[-1] = (*strip[-1][:-1], delay)
    for block in strip:
        commands.extend(block)
    rows = [[1, 6 + 2*length, 0xffffffff, 0], *carrier["private_rows"][1:10]]
    resources = []
    before, after = [], []
    for step in calls[source][1:]:
        if step == ["start"]:
            break
        if step[1] < 10 and step[1:3] not in ([0, 7], [0, 9], [1, 4]):
            if step[1:3] == [1, 16]:
                step = ["read", 1, 16, [delay]]
            before.append(["read", 0, 4, [0x22, length]] if step[1:3] == [0, 4] else step)
    after.extend(before[:2])
    route = [(1, 4, 0 if record else 4)]
    placement = []
    for i, (recipe, steps) in enumerate(zip(recipes, calls)):
        private = recipe["private_rows"]
        if private[:10] != carrier["private_rows"][:10] or recipe["resources"][:5] != carrier["resources"][:5]:
            raise ValueError("different physical carriers")
        base, size = len(rows), len(private) - 10
        placement.append((base, size))
        for j, (pool, count, link, flags) in enumerate(private[10:]):
            target = 8 + 2*i if not j else link + ((base - 10) << 24)
            rows.append([pool, count, target, flags])
        for resource in recipe["resources"]:
            if resource not in resources:
                resources.append(resource)
        for block in blocks(recipe["commands"]):
            if block[1] >> 24 >= 10:
                commands.extend(_shift(block, base, size))
        # The last block in each pinned transcript sets width and tap.
        if commands[-6:] != write(base, {1: 1, 2: 1, 4: 4 if record else 0}):
            raise ValueError("unexpected physical route")
        commands[-1] = 4 if record and i == len(ids) - 1 else 0
        route.extend(((base, 4, commands[-1]), (0, 9 + 2*i, ids[i])))
        target = before
        for step in steps[1:]:
            if step == ["start"]:
                target = after
            elif step[1] >= 10 and step[1:3] != [10, 4]:
                target.append(["read", step[1] + base - 10, *step[2:]])
    if len(commands) > MAX_COMMAND_WORDS:
        raise ValueError("physical chain exceeds CREATE")
    check(rows, commands)
    # The final carrier ID completes the interlock only after factory
    # verification. Later edits repeat every ID and tap on this handle.
    route.append((0, 7, MIC_CARRIER))
    verify = [["read", row, word, [value]] for row, word, value in route]
    recipe = dict(carrier, render_id=ids[0], private_rows=rows, commands=commands, resources=resources,
                  scratch=list(map(max, zip(*(r["scratch"] for r in recipes)))))
    return [["create", recipe], *before, *verify, ["start"], *after, *verify], placement, route
