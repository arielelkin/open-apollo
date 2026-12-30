# SPDX-License-Identifier: GPL-2.0-only
"""Serial mono Mic inserts from the installed, digest-checked transcripts.

Like native_chain_composer.compose, share the carrier and module references,
rebase each effect's private rows, and tap only the Mic strip or the last
effect. No mapper, plug-in code or extra source data in the service.
"""
from native_carrier import MAX_COMMAND_WORDS, MIC_CARRIER, blocks, check, write


def _shift(commands, base, size):
    result = []
    for header, addr, *body in blocks(commands):
        if not 10 <= addr >> 24 < 10 + size:
            raise ValueError("control leaves its source effect")
        result.extend((header, addr + ((base - 10) << 24), *body))
    return result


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
    # One newer 88RS contributes 55 samples when printed. Two already
    # exceed CREATE. Take the matching carrier, including its delay writes.
    source = ids.index(2190) if 2190 in ids else 0
    carrier = recipes[source]
    length = 1 + len(ids)
    head = {0: 0x40000000, 1: 1, 2: 1, 4: 0x22, 5: length, 7: MIC_CARRIER}
    head.update({9 + 2*i: ident for i, ident in enumerate(ids)})
    commands = write(0, head)
    for block in blocks(carrier["commands"]):
        if 1 <= block[1] >> 24 < 10:
            commands.extend(block)
    rows = [[1, 6 + 2*length, 0xffffffff, 0], *carrier["private_rows"][1:10]]
    resources = []
    before, after = [], []
    for step in calls[source][1:]:
        if step == ["start"]:
            break
        if step[1] < 10 and step[1:3] not in ([0, 7], [0, 9], [1, 4]):
            before.append(["read", 0, 4, [0x22, length]] if step[1:3] == [0, 4] else step)
    after.extend(before[:2])
    route = [(1, 4, 0 if record else 4)]
    placement = []
    for i, (recipe, steps) in enumerate(zip(recipes, calls)):
        private = recipe["private_rows"]
        if (private[:10] != carrier["private_rows"][:10] or recipe["resources"][:5] != carrier["resources"][:5]
                or recipe["render_id"] not in (2054, 2080, 2190)):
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
