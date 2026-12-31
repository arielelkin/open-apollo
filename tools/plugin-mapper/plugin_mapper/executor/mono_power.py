"""Reconcile the 2190 program's displayed Power with its original mix bank."""

DLL = 'bfb4373da20b3cb4aa34338c504088c9728ad3d9fafcf39cdbe0c50db0221db9'
POWER, EQ = 44, 26
MIX = 0x0b000008
BYPASS = (0, 0x3f800000)


def settle(cap, *, stereo=False):
    """Run after Resume, before taking the startup snapshot, including on emulator rebuild."""
    layout = 'stereo' if stereo else 'mono'
    values = cap.read_values()
    if (cap.profile['dll']['sha256'] != DLL or cap.host_channels != (2 if stereo else 1)
            or cap.profile.get('stereo_channel_request') is not stereo
            or len(values) != 45 or cap.maxima[POWER] != 1 or cap.maxima[EQ] != 1
            or cap.captured_properties[POWER]['Name']['value'] != 'Power'
            or cap.captured_properties[EQ]['Name']['value'] != 'EQ Enable'):
        raise ValueError(f'unexpected {layout} Power profile')
    before = dict(cap.shadow)
    if not values[POWER] or (before[MIX], before[MIX+1]) != BYPASS:
        return
    # The getter already says On. Only the original setter can supply the wet gain.
    actual, after = cap.set_control(POWER, values[POWER])
    changed = {ref for ref in before.keys() | after.keys() if before.get(ref) != after.get(ref)}
    if (actual != 1 or cap.read_values() != values or changed != {MIX-1, MIX, MIX+1, MIX+10}
            or after[MIX-1] != after[MIX+10] or after[MIX+1] != 0):
        raise ValueError(f'unexpected {layout} Power initialization')


def verify(execution, sweep, *, stereo=False):
    """Independently match startup and both EQ setters against the Power sweep."""
    layout = 'stereo' if stereo else 'mono'
    if execution['descriptor']['render_id'] != 2190:
        raise ValueError(f'unexpected {layout} Power render ID')
    startup = execution['startup']
    if startup['integer_values'][POWER] != 1:
        return
    bank = [startup['shadow'][hex(MIX+i)] for i in range(10)]
    if type(bank[0]) is not int or not 0 < bank[0] < 0x7f800000 or bank[1] != 0:
        raise ValueError(f'invalid {layout} Power mix')
    if stereo and any(startup['shadow'].get(hex(MIX+i)) != 63 for i in (-1, 10)):
        raise ValueError('unexpected stereo Power startup')
    for ordinal in (POWER, EQ):
        samples = sweep[ordinal]['samples']
        if [(s['integer'], s['readback']) for s in samples] != [(0, 0), (1, 1)]:
            raise ValueError(f'incomplete {layout} Power or EQ sweep')
        for sample in samples:
            blocks = [e[2] for e in sample['events'] if e[0] == 'write' and e[1] == MIX]
            expected = [*BYPASS, *bank[2:]] if ordinal == POWER and not sample['integer'] else bank
            if blocks != [expected]:
                raise ValueError(f'{layout} Power bank differs across startup and EQ sweep')
