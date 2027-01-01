# SPDX-License-Identifier: GPL-2.0-only
"""Cold MkII clock request against simulated DSP rings and firmware lock events."""

import csrc
import khost


def test_idle_clock():
    core, audio, dsp = (csrc.source('ua_' + name + '.c') for name in ('core', 'audio', 'dsp'))
    code = [khost.PREFIX, csrc.mkii_check(), csrc.source('tests/mkii_clock.c').split('/* driver */')[0]]
    for source, signatures in (
        (csrc.source('ua_plugin_host.h'), ('static inline bool ua_mkii_insert_confirmed',)),
        (dsp, ('int ua_dsp_ring_update_pos', 'unsigned int ua_dsp_ring_pending',
               'int ua_dsp_send_rate_ack')),
        (audio, ('static bool ua_io_desc_same', 'static bool ua_io_desc_store',
                 'static bool ua_io_desc_read_locked', 'static void ua_clock_lock_update',
                 'static int ua_audio_clock_change_locked', 'static int ua_audio_rate_ack_send',
                 'bool ua_audio_plugin_rate_check', 'bool ua_audio_plugin_rate_ready')),
        (core, ('const char *ua_mkii_link_failure', 'static bool ua_mkii_link_ready',
                'static bool ua_mkii_payload_ready', 'static bool ua_mkii_clock_drained',
                'bool ua_mkii_relay_profile', 'static bool ua_mkii_clock_profile',
                'bool ua_mkii_inventory', 'bool ua_mkii_inventory_ready',
                'bool ua_mkii_insert_stopped', 'static bool ua_mkii_insert_check',
                'bool ua_mkii_insert_ready', 'bool ua_mkii_clock_idle')),
        (audio, ('static bool ua_mkii_clock_map', 'int ua_audio_mkii_clock_48k')),
        (core, ('static ssize_t mkii_clock_48k_store', 'bool ua_mkii_virtual_panel_ready',
                'static ssize_t mkii_strips_start_store')),
    ):
        code.extend(csrc.extract(source, signature + '(') for signature in signatures)
    code.append(csrc.source('tests/mkii_clock.c').split('/* driver */')[1])
    csrc.build_and_run('\n'.join(code), extra=('-Wno-unused-parameter',))


def test_clock_lifetime():
    core = csrc.source('ua_core.c')
    assert 'static DEVICE_ATTR_WO(mkii_clock_48k);' in core
    probe = csrc.extract(core, 'static int ua_probe(')
    assert 'MODULE_INFO(mkii_relay_profile, "1");' in core
    assert 'MODULE_INFO(mkii_desktop_insert, "2");' in core
    assert 'module_param(mkii_desktop_insert, bool, 0444);' in core
    assert 'ua_mkii_clock_profile()' in probe.split('dev_attr_mkii_clock_48k')[0]
    remove = csrc.extract(core, 'static void ua_remove(')
    assert 'ua_mkii_clock_profile()' in remove.split('dev_attr_mkii_clock_48k')[0]
    assert remove.index('dev_attr_mkii_clock_48k') < remove.index('dev_attr_mkii_strips_start')
    receipt = remove.index('Twin MkII removal complete')
    assert remove.index('ua_dsp_rings_fini(') < receipt < remove.index('put_device(&ua->chardev)')
    assert core.count('ua_audio_mkii_clock_48k(') == 1
