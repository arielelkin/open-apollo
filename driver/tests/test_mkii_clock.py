# SPDX-License-Identifier: GPL-2.0-only
"""Cold MkII clock request against simulated DSP rings and firmware lock events."""

import csrc
import khost


def test_idle_clock():
    core, audio, dsp = (csrc.source('ua_' + name + '.c') for name in ('core', 'audio', 'dsp'))
    fixture, main = csrc.source('tests/mkii_clock.c').split('/* driver */')
    code = [khost.PREFIX]
    mute = csrc.source('ua_mkii_mute.h')
    header = csrc.source('ua_apollo.h').replace('\\\n', '')
    for source, names in (
        (header, ('UA_RB_', 'UA_RING_MAX_SIZE', 'UA_CLOCK_TIMEOUT_MS', 'UA_MKII_TRANSITIONS',
                  'UA_MIXER_BATCH_COUNT')),
        (audio, ('UA_RATE_POLL_', 'UA_RATE_ACK_HOLD_MS')),
    ):
        prefixes = tuple('#define ' + name for name in names)
        code.extend(line for line in source.splitlines() if line.startswith(prefixes))
    code.extend((csrc.extract(header, 'enum ua_mkii_clock {') + ';', fixture))
    for source, signatures in (
        (mute, ('static bool ua_mkii_native_clock', 'static bool ua_mkii_masks_clear')),
        (csrc.source('ua_mkii_send.h'), ('static bool ua_mkii_send_clean', 'static bool ua_mkii_send_idle')),
        (dsp, ('int ua_dsp_ring_update_pos', 'unsigned int ua_dsp_ring_pending',
               'int ua_dsp_send_rate_ack')),
        (audio, ('static bool ua_io_desc_same', 'static bool ua_io_desc_store',
                 'static bool ua_io_desc_read_locked', 'bool ua_mkii_clock_sample',
                 'static void ua_clock_lock_update',
                 'static int ua_audio_clock_change_locked', 'static int ua_audio_rate_ack_send',
                 'bool ua_audio_plugin_rate_ready', 'static bool ua_mkii_map_matches',
                 'static bool ua_mkii_cached_layout', 'static bool ua_mkii_inputs_ready',
                 'bool ua_mkii_cached_ready', 'bool ua_mkii_admission_ready')),
        (core, ('const char *ua_mkii_link_failure', 'static bool ua_mkii_link_ready',
                'static bool ua_mkii_payload_ready', 'static bool ua_mkii_clock_drained',
                'bool ua_mkii_clock_idle')),
        (audio, ('static bool ua_mkii_clock_panel', 'static bool ua_mkii_clock_current',
                 'static bool ua_mkii_clock_map',
                 'int ua_audio_mkii_clock_48k')),
        (core, ('static ssize_t mkii_clock_48k_store', 'static ssize_t mkii_strips_start_store')),
    ):
        for signature in signatures:
            assert signature + '(' in source, signature
            code.append(csrc.extract(source, signature + '('))
    proc = csrc.extract(audio, 'static void ua_clock_proc_read(')
    code.extend(('static void report(struct ua_device *ua) { struct ua_audio *audio = &ua->audio;',
                 csrc.extract(proc, 'if (ua->mkii_duplex) {'), '}'))
    # Exercise the pending guard on every service page, before ALSA control updates.
    sync = csrc.extract(audio, 'void ua_mixer_sync_readback(')
    code.extend(('static void service_panel(struct ua_device *ua) {',
                 csrc.extract(sync, 'if (ua->mkii_duplex) {'), '}', main))
    csrc.build_and_run('\n'.join(code), extra=('-Wno-unused-parameter',))


def test_clock_lifetime():
    core = csrc.source('ua_core.c')
    assert 'static DEVICE_ATTR_WO(mkii_clock_48k);' in core
    attrs = csrc.between(core, 'static struct attribute *mkii_strips_attrs[]', '};')
    assert '&dev_attr_mkii_clock_48k.attr' in attrs
    probe = csrc.extract(core, 'static int ua_probe(')
    assert ('if (ua->mkii_duplex) { ret = device_add_group(&pdev->dev, &mkii_strips_group);'
            in ' '.join(probe.split()))
    remove = csrc.extract(core, 'static void ua_remove(')
    assert remove.index('device_remove_group(&pdev->dev, &mkii_strips_group)') < remove.index(
        'ua_unit_unregister(ua)')
    assert core.count('ua_audio_mkii_clock_48k(') == 1
