# SPDX-License-Identifier: GPL-2.0-only
"""Run the DUO request handler, masked encoder and flush against a fake DSP."""
import csrc


def test_panel_requests():
    core = csrc.source('ua_core.c')
    header = csrc.source('ua_apollo.h')
    definitions = [
        csrc.between(header, '#define UA_MON_PARAM_OUT_PAD_A', '#define UA_BUS_ANALOG_IN'),
        csrc.between(header, '#define UA_RB_PREAMP_MICLINE', '#define UA_RB_HP2_VOLUME'),
        csrc.between(header, '#define UA_MKII_CENTER_GAIN', 'struct ua_device {'),
    ]
    functions = [
        csrc.extract(core, 'int ua_mixer_write_setting_locked('),
        csrc.extract(core, 'static void ua_mixer_flush_idle('),
        csrc.extract(core, 'void ua_mixer_flush_settings('),
        csrc.between(core, 'static bool ua_other_param_allowed(', '#define UA_PHANTOM_RESYNC_MS'),
        csrc.source('ua_mkii_controls.h'),
        csrc.extract(csrc.source('ua_audio.c'), 'static void ua_mixer_state_proc_read('),
    ]
    body = csrc.source('tests/twin_mkii_controls.c')
    output = csrc.build_and_run(body.replace('/* definitions */', '\n'.join(definitions))
                                .replace('/* implementation */', '\n'.join(functions)))
    assert 'controls attempted 4 published 4 verified 4 busy 0 invalid 0' in output
    assert 'panel changed generation 21' in output
    assert 'panel sample_ns 1400000000 words 00000000 000290c0 00000000 00000000' in output
    assert [row for row in output.splitlines() if row.startswith('direct monitor')] == [
        'direct monitor ' + state for state in ('off', 'input2', 'on', 'input1', 'off',
                                                'input1', 'input1', 'input1', 'unknown')
    ]
    assert output.count('controls attempted 0 published 0 verified 0 busy 0 invalid 1') == 4


def test_control_lifetime():
    core = csrc.source('ua_core.c')
    put = csrc.extract(core, 'static int ua_mkii_control_put(')
    assert put.index('down_read_trylock') < put.index('ua->removed') < put.index(
        'ua_mkii_control_request') < put.index('up_read')
    init = csrc.extract(core, 'int ua_mkii_controls_init(')
    assert 'SNDRV_CTL_ELEM_ACCESS_WRITE | SNDRV_CTL_ELEM_ACCESS_VOLATILE' in init
    assert 'if (!ua->mkii_duplex || mkii_controls != 3)' in init
    assert 'ua->mkii_duplex ? ua_mkii_controls_init(ua) : ua_mixer_init(ua)' in csrc.source('ua_audio.c')
