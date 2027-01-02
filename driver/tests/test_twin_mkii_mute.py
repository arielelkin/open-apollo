# SPDX-License-Identifier: GPL-2.0-only
"""Run the DUO ALSA put, serviced observations and shared mailbox against fake PCI."""
import csrc


def test_mkii_mute_on():
    header = csrc.source('ua_apollo.h')
    core = csrc.source('ua_core.c')
    audio = csrc.source('ua_audio.c')
    assert 'static bool mkii_mute_on;' in core
    assert 'module_param(mkii_mute_on, bool, 0444);' in core
    assert 'ua->mkii_duplex ? ua_mkii_mute_init(ua) : ua_mixer_init(ua)' in audio
    service = csrc.extract(audio, 'static void ua_dsp_service_handler(')
    assert 'ua_mkii_mute_sequence(ua, seq_wr, seq_rd);' in service
    sync = csrc.extract(audio, 'void ua_mixer_sync_readback(')
    assert sync.index('ua_mkii_mute_observe(ua)') < sync.index('memcpy(old, rb')
    trigger = csrc.extract(audio, 'static int ua_pcm_trigger(')
    stop = trigger[trigger.index('case SNDRV_PCM_TRIGGER_SUSPEND:'):]
    assert stop.index('spin_lock_irqsave(') < stop.index('audio->mkii_mute_stopped = true;') < stop.index('__clear_bit(')
    defs = ('UA_RB_', 'UA_REG_MIXER_', 'UA_MIXER_BATCH_COUNT', 'UA_MIXER_SETTING_STRIDE')
    defines = '\n'.join(line for line in header.replace('\\\n', '').splitlines()
                        if line.startswith('#define ') and line.split()[1].startswith(defs))
    actual = '\n'.join(csrc.extract(core, sig) for sig in (
        'int ua_mixer_write_setting_locked(', 'static void ua_mixer_post_settings(',
        'void ua_mixer_flush_settings('))
    csrc.build_and_run(defines + '\n' + csrc.source('tests/twin_mkii_mute.c').replace(
        '/* functions */', '\n'.join((
            csrc.extract(header, 'static inline u32 ua_mixer_setting_reg('),
            csrc.extract(audio, 'bool ua_mkii_mute_pcm_ready('),
            actual, csrc.source('ua_mkii_mute.h')))), extra=('-Wno-unused-parameter',))
