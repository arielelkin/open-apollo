# SPDX-License-Identifier: GPL-2.0-only
"""Run the attended duplex monitor gate against a simulated DSP mailbox."""
import csrc


def test_monitor_sequence():
    core = csrc.source('ua_core.c')
    header = csrc.source('ua_apollo.h')
    body = csrc.source('tests/mkii_monitor.c')
    pieces = [
        csrc.extract(header, 'struct ua_mkii_monitor_state {') + ';',
        csrc.between(header, '#define UA_RB_PREAMP_MICLINE', '#define UA_RB_HP2_VOLUME'),
        csrc.extract(header, 'static inline int ua_preamp_gain_db_from_code('),
    ]
    functions = [
        csrc.extract(csrc.source('ua_audio.c'), 'bool ua_mkii_monitor_ready('),
        csrc.extract(core, 'int ua_mixer_write_setting_locked('),
        csrc.extract(core, 'static bool ua_mkii_monitor_fresh('),
        csrc.extract(core, 'static void ua_mkii_release_running('),
        csrc.extract(core, 'static bool ua_mkii_hold_running('),
        csrc.extract(core, 'static void ua_mixer_flush_before('),
        csrc.extract(core, 'void ua_mixer_flush_settings('),
        csrc.source('ua_mkii_panel.h'),
        csrc.source('ua_mkii_monitor.h'),
    ]
    csrc.build_and_run(body.replace('/* definitions */', '\n'.join(pieces))
                       .replace('/* implementation */', '\n'.join(functions)))


def test_duplex_monitor_gate_lifetime():
    core = csrc.source('ua_core.c')
    assert 'module_param(mkii_monitor_test, bool, 0444)' in core
    assert 'DEVICE_ATTR_ADMIN_RW(mkii_monitor_step)' in core
    probe = csrc.extract(core, 'static int ua_probe(')
    assert 'mkii_monitor_test && (!ua_mkii_duplex || ua_mkii_panel_test' in probe
    assert probe.index('mkii_monitor_test && (!ua_mkii_duplex') < probe.index('ua_identify_only(')
    assert probe.index('dev_attr_mkii_strips_start') < probe.index('dev_attr_mkii_monitor_step')
    remove = csrc.extract(core, 'static void ua_remove(')
    assert remove.index('dev_attr_mkii_monitor_step') < remove.index('dev_attr_mkii_strips_stop')
    store = csrc.extract(core, 'static ssize_t mkii_monitor_step_store(')
    assert store.index('CAP_SYS_ADMIN') < store.index('ua_mkii_monitor_parse') < store.index('ua_mkii_monitor_request')
