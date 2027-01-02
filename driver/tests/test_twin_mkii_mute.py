# SPDX-License-Identifier: GPL-2.0-only
"""Run the DUO ALSA put, serviced observations and shared mailbox against fake PCI."""
import csrc


def test_mkii_mute_on():
    header = csrc.source('ua_apollo.h')
    core = csrc.source('ua_core.c')
    audio = csrc.source('ua_audio.c')
    assert 'static bool mkii_outputs;' in core
    assert 'module_param(mkii_outputs, bool, 0444);' in core
    assert 'static bool mkii_mute_on;' in core
    assert 'module_param(mkii_mute_on, bool, 0444);' in core
    assert 'ua->mkii_duplex ? ua_mkii_mute_init(ua) : ua_mixer_init(ua)' in audio
    service = csrc.extract(audio, 'static void ua_dsp_service_handler(')
    assert 'ua_mkii_mute_sequence(ua, seq_wr, seq_rd);' in service
    assert service.index('ua_audio_poll_transport(ua)') < service.index('if (rb_status == 1)')
    sync = csrc.extract(audio, 'void ua_mixer_sync_readback(')
    assert sync.index('ua_mkii_mute_observe(ua)') < sync.index('memcpy(old, rb')
    trigger = csrc.extract(audio, 'static int ua_pcm_trigger(')
    stop = trigger[trigger.index('case SNDRV_PCM_TRIGGER_SUSPEND:'):]
    assert stop.index('spin_lock_irqsave(') < stop.index('audio->mkii_mute_stopped = true;') < stop.index('__clear_bit(')
    # A link-down timer callback must retire edits before XRUN can call STOP.
    timer = csrc.extract(audio, 'static enum hrtimer_restart ua_period_timer_callback(')
    lost = timer[timer.index('if (sp == 0xFFFFFFFF) {'):]
    assert (lost.index('spin_lock_irqsave(&audio->timer_lock') <
            lost.index('audio->mkii_mute_stopped = true;') <
            lost.index('audio->period_timer_running = false;') <
            lost.index('spin_unlock_irqrestore(&audio->timer_lock') <
            lost.index('spin_lock_irqsave(&audio->lock') <
            lost.index('snd_pcm_stop_xrun('))
    defs = ('UA_RB_', 'UA_REG_MIXER_', 'UA_MIXER_RB_WORDS', 'UA_MIXER_BATCH_COUNT',
            'UA_MIXER_SETTING_STRIDE', 'UA_AX_CTRL_START', 'UA_REG_AX_CONTROL', 'UA_REG_AX_STATUS')
    defines = '\n'.join(line for line in header.replace('\\\n', '').splitlines()
                        if line.startswith('#define ') and line.split()[1].startswith(defs))
    actual = '\n'.join(csrc.extract(core, sig) for sig in (
        'int ua_mixer_write_setting_locked(', 'static void ua_mixer_post_settings(',
        'void ua_mixer_flush_settings('))
    definitions = '\n'.join((
        csrc.between(header, '#define UA_MON_PARAM_OUT_PAD_A', '#define UA_BUS_ANALOG_IN'),
        csrc.extract(header, 'enum ua_mkii_offer {') + ';',
        csrc.extract(header, 'struct ua_mkii_output {') + ';',
    ))
    monitor = '\n'.join((
        csrc.between(core, '#define UA_MIXER_KIND_NONE', 'static const s8 ua_kind_arm_ch'),
        csrc.between(core, '#define UA_KIND_SET_2A_2D', '#include "ua_mkii_mute.h"'),
    ))
    csrc.build_and_run(defines + '\n' + csrc.source('tests/twin_mkii_mute.c').replace(
        '/* definitions */', definitions).replace('/* functions */', '\n'.join((
            csrc.extract(header, 'static inline u32 ua_mixer_setting_reg('),
            csrc.extract(audio, 'bool ua_mkii_mute_pcm_ready('),
            csrc.extract(audio, 'static bool ua_mkii_ax_matches('),
            csrc.extract(audio, 'static void ua_audio_check_ax_faults('),
            csrc.extract(audio, 'static void ua_audio_poll_transport('),
            actual, monitor, csrc.source('ua_mkii_mute.h'),
            csrc.extract(header, 'static inline int ua_preamp_gain_db_from_code('),
            csrc.extract(audio, 'static void ua_mixer_state_proc_read('),
        ))), extra=('-Wno-unused-parameter',))
