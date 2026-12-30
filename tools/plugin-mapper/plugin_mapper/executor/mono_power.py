"""Reconcile the mono 2190 program's displayed Power with its original mix bank."""

DLL = 'bfb4373da20b3cb4aa34338c504088c9728ad3d9fafcf39cdbe0c50db0221db9'
POWER, EQ = 44, 26
MIX = 0x0b000008
BYPASS = (0, 0x3f800000)


def settle(cap):
    """Run after Resume, before taking the startup snapshot, including on emulator rebuild."""
    values = cap.read_values()
    if (cap.profile['dll']['sha256'] != DLL or cap.host_channels != 1
            or cap.profile.get('stereo_channel_request') is not False
            or len(values) != 45 or cap.maxima[POWER] != 1 or cap.maxima[EQ] != 1
            or cap.captured_properties[POWER]['Name']['value'] != 'Power'
            or cap.captured_properties[EQ]['Name']['value'] != 'EQ Enable'):
        raise ValueError('unexpected mono Power profile')
    before = dict(cap.shadow)
    if not values[POWER] or (before[MIX], before[MIX+1]) != BYPASS:
        return
    # The getter already says On. Only the original setter can supply the wet gain.
    actual, after = cap.set_control(POWER, values[POWER])
    changed = {ref for ref in before.keys() | after.keys() if before.get(ref) != after.get(ref)}
    if (actual != 1 or cap.read_values() != values or changed != {MIX-1, MIX, MIX+1, MIX+10}
            or after[MIX-1] != after[MIX+10] or after[MIX+1] != 0):
        raise ValueError('unexpected mono Power initialization')


def verify(execution, sweep):
    """Independently match startup and both EQ setters against the Power sweep."""
    if execution['descriptor']['render_id'] != 2190:
        raise ValueError('unexpected mono Power render ID')
    startup = execution['startup']
    if startup['integer_values'][POWER] != 1:
        return
    bank = [startup['shadow'][hex(MIX+i)] for i in range(10)]
    if type(bank[0]) is not int or not 0 < bank[0] < 0x7f800000 or bank[1] != 0:
        raise ValueError('invalid mono Power mix')
    for ordinal in (POWER, EQ):
        samples = sweep[ordinal]['samples']
        if [(s['integer'], s['readback']) for s in samples] != [(0, 0), (1, 1)]:
            raise ValueError('incomplete mono Power or EQ sweep')
        for sample in samples:
            blocks = [e[2] for e in sample['events'] if e[0] == 'write' and e[1] == MIX]
            expected = [*BYPASS, *bank[2:]] if ordinal == POWER and not sample['integer'] else bank
            if blocks != [expected]:
                raise ValueError('mono Power bank differs across startup and EQ sweep')
