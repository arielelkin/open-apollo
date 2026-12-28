# SPDX-License-Identifier: GPL-2.0-only
"""Cold MkII clock request against simulated DSP rings and firmware lock events."""

import csrc
import khost


def test_idle_clock():
    core, audio, dsp = (csrc.source('ua_' + name + '.c') for name in ('core', 'audio', 'dsp'))
    panel = ('UA_RB_PREAMP_48V', 'UA_RB_MON_VOLUME', 'UA_RB_HP1_VOLUME', 'UA_RB_MON_MUTE',
             'UA_RB_MON_MONO', 'UA_RB_MON_DIM', 'UA_RB_HP_FOCUS_VALID', 'UA_RB_SEL_INPUT')
    macros = '\n'.join(line for line in csrc.source('ua_apollo.h').splitlines()
                       if line.startswith(tuple('#define ' + name + '(' for name in panel)))
    code = [khost.PREFIX, macros, csrc.source('tests/mkii_clock.c').split('/* driver */')[0]]
    for source, signatures in (
        (dsp, ('int ua_dsp_ring_update_pos', 'unsigned int ua_dsp_ring_pending',
               'int ua_dsp_send_rate_ack')),
        (audio, ('static bool ua_io_desc_same', 'static bool ua_io_desc_store',
                 'static bool ua_io_desc_read_locked', 'static void ua_clock_lock_update',
                 'static int ua_audio_clock_change_locked', 'static int ua_audio_rate_ack_send',
                 'bool ua_audio_plugin_rate_ready')),
        (core, ('const char *ua_mkii_link_failure', 'static bool ua_mkii_link_ready',
                'static bool ua_mkii_payload_ready', 'static bool ua_mkii_clock_panel_ready',
                'static bool ua_mkii_clock_drained',
                'bool ua_mkii_clock_idle')),
        (audio, ('static bool ua_mkii_clock_map', 'int ua_audio_mkii_clock_48k')),
        (core, ('static ssize_t mkii_clock_48k_store', 'static ssize_t mkii_strips_start_store')),
    ):
        code.extend(csrc.extract(source, signature + '(') for signature in signatures)
    code.append(csrc.source('tests/mkii_clock.c').split('/* driver */')[1])
    csrc.build_and_run('\n'.join(code), extra=('-Wno-unused-parameter',))


def test_clock_lifetime():
    core = csrc.source('ua_core.c')
    assert 'static DEVICE_ATTR_WO(mkii_clock_48k);' in core
    probe = csrc.extract(core, 'static int ua_probe(')
    assert 'if (ua->mkii_duplex)' in probe.split('device_add_group(')[0]
    group = csrc.between(core, 'static struct attribute *mkii_strips_attrs', 'NULL,')
    assert group.index('dev_attr_mkii_clock_48k') < group.index('dev_attr_mkii_strips_start')
    remove = csrc.extract(core, 'static void ua_remove(')
    assert remove.index('device_remove_group(') < remove.index('ua_pause_set(')
    assert core.count('ua_audio_mkii_clock_48k(') == 1
