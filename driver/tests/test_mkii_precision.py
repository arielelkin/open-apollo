# SPDX-License-Identifier: GPL-2.0-only
"""Standalone Precision command gate with synthetic bodies and digest rows."""
from hashlib import sha256
import re
import runpy

import csrc
from test_plugin_catalog import SHA


def source(rows):
    tool = runpy.run_path(str(csrc.DRIVER / 'precision_pins.py'))
    gate = csrc.source('ua_mkii_precision.h')
    gate = gate.replace('#include <ua_precision_pins.inc>', tool['render'](rows))
    return r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef uint8_t u8;
typedef uint32_t u32;
typedef uint64_t u64;
#define ARRAY_SIZE(x) (sizeof(x)/sizeof((x)[0]))
''' + SHA + csrc.extract(csrc.source('ua_plugin_host.h'), 'struct ua_mkii_classic {') + ';\n' + gate


def test_precision_exact_setter_and_manifest():
    tool = runpy.run_path(str(csrc.DRIVER / 'precision_pins.py'))
    rows = sorted(tool['digest'](2063, 32, False, (0x140004, 0x0600001b, 0, w)) for w in range(7))
    code = source(rows)
    csrc.build_and_run(code + 'int main(void) { assert(!ua_precision_manifest()); }')
    code = re.sub(r'(#define UA_PRECISION_TABLE_SHA256 ")[a-f0-9]{64}',
                  r'\g<1>' + sha256(b''.join(rows)).hexdigest(), code)
    csrc.build_and_run(code + r'''
int main(void)
{
    struct ua_mkii_classic p = {.id=2063, .first_sequence=32};
    u32 cmd[] = {0x140004, 0x0600000c, 0, 32,
                 0x140004, 0x0600001b, 0, 0,
                 0x140004, 0x06000029, 0, 32};
    assert(ua_precision_manifest());
    for (unsigned int i=0; i<7; i++) {
        cmd[7] = i;
        assert(ua_precision_write(&p, cmd, ARRAY_SIZE(cmd), 32));
    }
    for (unsigned int i=0; i<ARRAY_SIZE(cmd); i++) {
        cmd[i] ^= 0x80000000;
        assert(!ua_precision_write(&p, cmd, ARRAY_SIZE(cmd), 32));
        cmd[i] ^= 0x80000000;
    }
    assert(!ua_precision_write(&p, cmd, 11, 32));
    assert(!ua_precision_write(&p, cmd, 28, 32));
    assert(!ua_precision_write(&p, cmd, 12, 35));
    cmd[3]=cmd[11]=33;
    assert(!ua_precision_write(&p, cmd, 12, 33));
    cmd[3]=cmd[11]=35;
    assert(ua_precision_write(&p, cmd, 12, 35));
    p.first_sequence=26;
    assert(!ua_precision_write(&p, cmd, 12, 35));
    p.first_sequence=32;
    p.stereo=true;
    assert(!ua_precision_write(&p, cmd, 12, 35));
    p.stereo=false;
    p.id=2064;
    assert(!ua_precision_write(&p, cmd, 12, 35));
    return 0;
}
''')


def test_precision_observation_scope():
    csrc.build_and_run(source([bytes(32)]) + r'''
int main(void)
{
    assert(ua_precision_read(2061,13,3,3,false));
    assert(!ua_precision_read(2061,13,3,3,true));
    assert(ua_precision_read(2061,21,23,9,true));
    assert(!ua_precision_read(2061,21,23,10,true));
    assert(!ua_precision_read(2061,19,23,9,true));
    assert(ua_precision_read(2062,6,345,8,false));
    assert(!ua_precision_read(2062,6,345,8,true));
    assert(ua_precision_read(2062,6,107,9,true));
    assert(!ua_precision_read(2062,6,107,10,true));
    assert(ua_precision_read(2063,6,27,6,true));
    assert(!ua_precision_read(2063,6,27,6,false));
    assert(!ua_precision_read(2063,6,27,7,true));
    assert(!ua_precision_read(2064,6,12,1,true));
    assert(!ua_precision_read(2063,6,4,1,true));
    return 0;
}
''')
