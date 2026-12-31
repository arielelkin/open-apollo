"""Offline cold-start callback for the pinned 48 kHz BX 20 profile.

The parent installs a callback vtable and sets a first-start byte around
construction of the embedded parameter block. Resume alone omits the tank.
"""
from collections import Counter

DLL = 'd9850c7bec727a1e56d939fdedae6da1029e438772de3b53b93f8f8860303a9b'
SDK = '6ce5e63fc5153f215d4329c6b611ddabe148a28fe8d7989035e06c6c23c15cac'
FIRST, LAST = 0x1b000001, 0x1b09ac62


def applies(dll_sha256, render_id):
    """Treat either identity as BX 20. Require both before mapping."""
    return render_id == 2181 or dll_sha256 == DLL


def configure(profile, render_id):
    stereo = profile.get('stereo_channel_request')
    if render_id != 2181 or profile['dll']['sha256'] != DLL or type(stereo) is not bool:
        raise ValueError('unexpected BX 20 profile')
    profile.update(bx20_startup=True, carrier_channels=2 if stereo else 1)


def prepare(cap):
    """Restore the parent fields omitted by standalone PB construction."""
    p = cap.profile
    d = p['descriptor']
    ctor = p['parameter_block']['constructor']
    handler = cap.parent + 0xf0
    table = 0x1802cf8f8
    if (p['dll']['sha256'] != DLL or cap.sdk_sha256 != SDK
            or ctor.get('kind') != 'standalone_pb_constructor'
            or ctor.get('parent_constructor_va') != '0x1800d6ff0'
            or d.get('status') != 'original_adjustor_discovered'
            or d.get('secondary_vtable') != hex(table)
            or d.get('secondary_object_offset') != 0xf0
            or cap.this + d['receiver_from_parameter_block'] != handler
            or cap.this != cap.parent + 0x380 or cap.rq(handler)
            or cap.rq(table + 0x88) != 0x1800d6f50
            or cap.host_channels != cap.carrier_channels
            or p.get('stereo_channel_request') is not (cap.host_channels == 2)
            or len(cap.maxima) != 17 or p.get('data_files')):
        raise ValueError('unexpected BX 20 callback layout')
    cap.wq(handler, table)
    cap.uc.mem_write(handler + 0xfe0, b'\x01')
    for name, _, stub in cap.imports:
        if name == b'GetTimeZoneInformation':
            cap.handlers[stub] = ('time_zone_absent', cap.time_zone_absent)


def forced_array(ref, count, stride, flags):
    # Same force bit as Softube's SetFloatArray. Keep every word including zero.
    return flags == 1 and count == 512 and stride == 1 and FIRST < ref <= LAST - count


def restart(cap):
    """One new Begin supersedes an unclosed marker during inactive setup.

    The original cold helper completes all 88 blocks, unlocks and returns.
    It has no End call. Its caller then invokes the 528-block helper, which
    opens and closes 25 over the same pair. Record 24 as the single observed
    store in place, without synthesizing a closing store. The second
    Begin and all following groups must still pass the ordinary pairing checks.
    """
    if (cap.atomic != (FIRST, LAST, 24) or cap.arg(1) != FIRST or cap.arg(2) != LAST
            or cap.rd(cap.arg(3)) != 24 or cap.shadow[FIRST] != 24 or cap.shadow[LAST] != 23
            or len(cap.events) != 893 or cap.events[430] != ['begin', FIRST, LAST, 24]):
        raise ValueError('unexpected BX 20 startup marker')
    body = cap.events[431:]
    if (any(e[0] != 'write' or not FIRST < e[1] < e[1] + len(e[2]) <= LAST for e in body)
            or Counter(len(e[2]) for e in body) != {1: 374, 512: 88}):
        raise ValueError('unexpected BX 20 startup writes')
    cap.events[430] = ['write', FIRST, [24]]
    cap.atomic = None


def start(cap):
    handler = cap.parent + 0xf0
    if (cap.rq(handler) != 0x1802cf8f8 or cap.uc.mem_read(handler + 0xfe0, 1) != b'\x01'
            or cap.atomic is not None or len(cap.events) != 168 or len(cap.shadow) != 47
            or cap.shadow.get(FIRST) != 22 or cap.shadow.get(LAST) != 22):
        raise ValueError('unexpected BX 20 pre-start state')
    cap.phase = 'bx20_cold_start'
    cap.call(cap.rq(cap.rq(handler) + 0x88), handler)
    verify(cap.events, cap.shadow)
    if cap.uc.mem_read(handler + 0xfe0, 1) != b'\x00':
        raise ValueError('BX 20 startup flag still set')
    cap.phase = 'original_resume'


def verify(events, shadow):
    tail = events[168:]
    blocks = Counter(e[1] for e in tail if e[0] == 'write' and len(e[2]) == 512)
    markers = [e[3] for e in tail if e[0] == 'begin' and e[1:3] == [FIRST, LAST]]
    if (len(tail) != 6177 or len(shadow) != 318276 or shadow.get(FIRST) != 36
            or shadow.get(LAST) != 36 or markers != [23, *range(25, 37)]
            or Counter(blocks.values()) != {1: 88, 2: 528}
            or [e[1] for e in tail if e[0] == 'timing'] != [0x1000000, 0x4000000]):
        raise ValueError('incomplete BX 20 cold startup')


def check_descriptor(cap, before, after):
    """The inactive image may not overwrite any relocation or exceed a row."""
    rows = before['rows']
    if (before != after or before['render_id'] != 2181 or before['sample_rate'] != 48000
            or before['configured_input_channels'] != cap.carrier_channels
            or len(rows) != 70 or rows[27][1] != (LAST & 0xffffff) + 1
            or cap.defaults != cap.shadow or cap.startup_events != cap.events):
        raise ValueError('BX 20 descriptor or startup state changed')
    if any(link in cap.shadow for _, _, link, _ in rows[1:]):
        raise ValueError('BX 20 startup overlaps a descriptor pointer')
    for ref in cap.shadow:
        row, offset = ref >> 24, ref & 0xffffff
        if not 0 <= row < len(rows) or offset >= rows[row][1] or rows[row][3] & 2:
            raise ValueError('BX 20 startup leaves host-writable memory')
