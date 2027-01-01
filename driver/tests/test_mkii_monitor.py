# SPDX-License-Identifier: GPL-2.0-only
"""Run the attended duplex monitor gate against a simulated DSP mailbox."""
import csrc


def test_monitor_sequence():
    core = csrc.source('ua_core.c')
    audio = csrc.source('ua_audio.c')
    strips = csrc.source('ua_strips.c')
    header = csrc.source('ua_apollo.h')
    body = csrc.source('tests/mkii_monitor.c')
    pieces = [
        csrc.mkii_check(),
        csrc.between(header, '#define UA_MON_PARAM_OUT_PAD_A', '#define UA_BUS_ANALOG_IN'),
        csrc.extract(header, 'struct ua_mkii_monitor_state {') + ';',
        csrc.between(header, '#define UA_PREAMP_PARAM_MIC_LINE', '/* Legacy aliases'),
        csrc.between(header, '#define UA_RB_PREAMP_MICLINE', '#define UA_RB_HP2_VOLUME'),
        csrc.between(header, 'static inline u32 ua_preamp_gain_ab(', '/* Monitor section state cache'),
    ]
    functions = [
        csrc.extract(core, 'bool ua_mkii_desktop('),
        csrc.extract(core, 'bool ua_mkii_relay_profile('),
        csrc.extract(core, 'bool ua_mkii_phantom_profile('),
        csrc.extract(strips, 'static bool ua_mkii_strip_count('),
        csrc.extract(strips, 'int ua_strips_mkii_monitor(').replace(
            'ua_strips_mkii_monitor(', 'insert_monitor('),
        csrc.extract(audio, 'static bool ua_mkii_virtual_map('),
        csrc.extract(audio, 'bool ua_mkii_layout_ready(').replace(
            'ua_mkii_layout_ready(', 'insert_layout('),
        csrc.extract(audio, 'bool ua_audio_plugin_rate_check('),
        csrc.extract(audio, 'bool ua_audio_plugin_rate_ready('),
        csrc.extract(core, 'static const char *ua_mkii_dsp_failure('),
        csrc.extract(core, 'const char *ua_mkii_link_failure('),
        csrc.extract(core, 'static bool ua_mkii_link_ready('),
        csrc.extract(audio, 'static const char *ua_mkii_io_failure('),
        csrc.extract(audio, 'const char *ua_mkii_monitor_failure('),
        csrc.extract(core, 'int ua_mixer_write_setting_locked('),
        csrc.extract(core, 'static bool ua_mkii_monitor_fresh('),
        csrc.extract(core, 'void ua_mkii_release_running('),
        csrc.extract(core, 'static const char *ua_mkii_running_failure('),
        csrc.extract(core, 'static bool ua_mkii_running_locked('),
        csrc.extract(core, 'static bool ua_mkii_hold_running('),
        csrc.extract(core, 'static void ua_mixer_flush_before('),
        csrc.extract(core, 'void ua_mixer_flush_settings('),
        csrc.between(core, 'static bool ua_other_param_allowed(', '#define UA_PHANTOM_RESYNC_MS'),
        csrc.extract(core, 'static bool ua_preamp_phase_inverted('),
        csrc.extract(core, 'static int ua_preamp_setting('),
        csrc.source('ua_mkii_panel.h'),
        csrc.extract(core, 'bool ua_mkii_virtual_panel_ready('),
        csrc.source('ua_mkii_monitor.h'),
        csrc.source('ua_mkii_controls.h'),
        csrc.extract(audio, 'static void ua_mixer_state_proc_read('),
    ]
    output = csrc.build_and_run(body.replace('/* definitions */', '\n'.join(pieces))
                                .replace('/* implementation */', '\n'.join(functions)))
    assert [s for s in output.splitlines() if s.startswith('relay_')] == [
        'relay_mode parked_pair', 'relay_mode parked_pair', 'relay_mode parked_pair']
    assert [s for s in output.splitlines() if s.startswith('phantom_mode')] == [
        'phantom_mode manual', 'phantom_mode manual']
    failed, = [line for line in output.splitlines() if line.startswith('phantom failure')]
    assert failed.startswith('phantom failure waiter generation ')
    assert 'seq_wr 12 input 2 enabled 0 moved 0 error ' in failed
    row = ('source failure fields generation 8 seq_wr 12 input 2 line 1 moved 1 error 0 '
           'xor0 00100040 xor2 00200000 xor3 00400000 xor6 00800000')
    assert [line for line in output.splitlines() if line.startswith('source failure')] == [row, row]
    assert row + '\ninvalid mixer readback\n' in output
    pad, = [line for line in output.splitlines() if line.startswith('pad failure')]
    assert pad.startswith('pad failure transition generation ')
    assert pad.endswith('seq_wr 12 input 2 enabled 0 moved 1 error 0 '
                        'xor0 00000080 xor2 00000000 xor3 00002000 xor6 00000000')


def test_duplex_monitor_gate_lifetime():
    core = csrc.source('ua_core.c')
    assert 'module_param(mkii_monitor_test, bool, 0444)' in core
    assert 'module_param(mkii_controls, uint, 0444)' in core
    assert 'static bool mkii_source_switch;' in core
    assert 'module_param(mkii_source_switch, bool, 0444)' in core
    assert 'static bool mkii_manual_phantom;' in core
    assert 'module_param(mkii_manual_phantom, bool, 0444)' in core
    assert 'static bool mkii_mic_controls;' in core
    assert 'module_param(mkii_mic_controls, bool, 0444)' in core
    assert 'static bool mkii_mic_gain;' in core
    assert 'module_param(mkii_mic_gain, bool, 0444)' in core
    assert 'module_param(mkii_preamp_edits, bool, 0444)' in core
    put = csrc.extract(core, 'static int ua_mkii_control_put(')
    assert put.index('down_read_trylock') < put.index('ua->removed') < put.index(
        'ua_mkii_control_request') < put.index('up_read')
    init = csrc.extract(core, 'int ua_mkii_controls_init(')
    assert 'SNDRV_CTL_ELEM_ACCESS_WRITE | SNDRV_CTL_ELEM_ACCESS_VOLATILE' in init
    assert 'if (!mkii_controls)' in init
    assert 'ua->mkii_test ? ua_mkii_controls_init(ua) : ua_mixer_init(ua)' in csrc.source('ua_audio.c')
    assert 'DEVICE_ATTR_ADMIN_RW(mkii_monitor_step)' in core
    probe = csrc.extract(core, 'static int ua_probe(')
    assert probe.index('dev_attr_mkii_strips_start') < probe.index('dev_attr_mkii_monitor_step')
    remove = csrc.extract(core, 'static void ua_remove(')
    assert remove.index('dev_attr_mkii_monitor_step') < remove.index('dev_attr_mkii_strips_stop')
    store = csrc.extract(core, 'static ssize_t mkii_monitor_step_store(')
    assert store.index('CAP_SYS_ADMIN') < store.index('ua_mkii_monitor_parse') < store.index('ua_mkii_monitor_request')
