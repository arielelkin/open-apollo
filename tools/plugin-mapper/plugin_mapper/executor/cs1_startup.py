"""Initialize all eight parameter blocks of the mapped CS-1 in the offline host."""

DLL = 'd1321b09228fc8ebcd0b2bf988dadce808ea975be5be0a1e2bd920b0a5c1740c'
SDK = '6ce5e63fc5153f215d4329c6b611ddabe148a28fe8d7989035e06c6c23c15cac'
RENDER_ID = 2064


def use_handler(profile):
    """Direct consumers can reopen old profiles without consulting the mapper cache."""
    enabled = profile.get('cs1_startup') is True
    if enabled != (profile['dll']['sha256'] == DLL):
        raise ValueError('CS-1 startup profile mismatch, regenerate the map')
    return enabled


def prepare(cap):
    """Recreate the secondary receiver omitted by inline PB construction.

    The original handler resumes five EQ blocks, dynamics, delay and reflection.
    Calling the selected delay block separately would advance its sequence twice.
    """
    p = cap.profile
    desc = p['descriptor']
    stereo = p.get('stereo_channel_request')
    handler = cap.parent + 0xf0
    table = 0x1802dae70
    if (p['dll']['sha256'] != DLL or cap.sdk_sha256 != SDK or len(cap.maxima) != 54
            or p['parameter_block']['constructor']['kind'] != 'inline_span'
            or type(stereo) is not bool or cap.host_channels != 1 + stereo
            or cap.carrier_channels != cap.host_channels or cap.parent_bound is not None
            or desc['status'] != 'original_secondary_body_discovered'
            or desc['secondary_vtable'] != hex(table) or desc['secondary_object_offset'] != 0xf0
            or cap.this + desc['receiver_from_parameter_block'] != handler
            or cap.this != handler + 0x4ef48 or cap.rq(handler)
            or cap.rq(table + 0x88) != 0x1800d4170):
        raise ValueError('unexpected CS-1 callback layout')
    cap.wq(handler, table)


def check_blocks(events):
    """Some EQ writes repeat earlier values, so the final shadow alone is insufficient."""
    eq = [e[1] for e in events if e[0] == 'write' and len(e[2]) == 10]
    timing = [(e[1], e[2]) for e in events if e[0] == 'timing']
    if eq != [23, 33, 43, 53, 63] or timing != [(5, 60), (98, 16), (151, 18)]:
        raise ValueError('incomplete CS-1 callback startup')


def check_descriptor(cap, before, after):
    """Reject partial initialization, a second delay Resume or writes into a link."""
    rows = before['rows']
    if (before != after or before['render_id'] != RENDER_ID or before['sample_rate'] != 48000
            or before['configured_input_channels'] != cap.carrier_channels
            or len(rows) != 32 or cap.defaults != cap.shadow or cap.startup_events != cap.events
            or len(cap.shadow) != 306 or cap.shadow.get(105) != 27 or cap.shadow.get(122) != 27):
        raise ValueError('unexpected CS-1 descriptor or startup state')
    if any(link in cap.shadow for _, _, link, _ in rows[1:]):
        raise ValueError('CS-1 startup overlaps a descriptor pointer')
    for ref in cap.shadow:
        row, offset = ref >> 24, ref & 0xffffff
        if not 0 <= row < len(rows) or offset >= rows[row][1] or rows[row][3] & 2:
            raise ValueError('CS-1 startup leaves host-writable memory')
