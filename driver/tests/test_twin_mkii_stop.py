# SPDX-License-Identifier: GPL-2.0-only
"""Prepared transport lifetime and playback release with live capture."""
import csrc
from test_period_timer_lifetime import PREFIX
from test_twin_mkii_dma import AX_FIXTURE, definitions, transport_callbacks
from test_twin_mkii_duplex import PREFIX as types


def program(audio):
    header, fields, body = csrc.source('tests/twin_mkii_stop.c').split('/* split */')
    funcs = ('void ua_dma_ring_sync_frames', 'bool ua_io_layout_same',
             'void ua_io_map_commit', 'void ua_io_map_update_into',
             'void ua_mkii_render', 'bool ua_mkii_play_cancelled',
             'bool ua_mkii_write_span', 'bool ua_mkii_publish',
             'void ua_mkii_play_unlock', 'void ua_mkii_update_playback',
             'void ua_mkii_play_work',
             'void ua_mkii_stop_playback', 'void ua_mkii_reset_playback',
             'int ua_mkii_prepare_playback', 'bool ua_mkii_silence_trylock',
             'int ua_pcm_silence',
             'int ua_pcm_hw_free', 'int ua_pcm_copy_mapped', 'int ua_pcm_copy',
             'int ua_pcm_prepare', 'int ua_pcm_trigger', 'snd_pcm_uframes_t ua_pcm_pointer',
             'void ua_period_check')
    actual = '\n'.join(csrc.extract(audio, 'static ' + f + '(') for f in funcs)
    timer = PREFIX.replace('PCM_FIELDS', fields).replace('int lock;', """
        int lock;
        unsigned int mkii_pcm_open;
        bool mkii_pcm_used, mkii_prepared, aceface_done, aceface_failed, fw_v2;
        u32 irq_mask_hi, irq_mask_lo, fpga_rev;
        u64 mkii_panel_sample_ns;
    """).replace('unsigned period_size;', """
        snd_pcm_uframes_t period_size, hw_ptr_wrap;
        unsigned int rate, min_align, delay;
        struct hw hw;
    """)
    mute = csrc.source('ua_mkii_mute.h')
    lifetime = [csrc.extract(audio, 'static void ua_audio_set_timer('),
                *transport_callbacks(audio),
                csrc.extract(audio, 'static void ua_audio_stop_transport('),
                'static int ' + csrc.extract(audio, 'ua_pcm_prepare_locked(struct ua_device *ua,'),
                csrc.extract(mute, 'static bool ua_mkii_mute_fresh('),
                csrc.extract(mute, 'static bool ua_mkii_duplex_locked(')]
    lifetime += [csrc.extract(audio, 'static int ua_pcm_' + name + '(')
                 for name in ('open', 'hw_params', 'ioctl', 'close')]
    body = body.replace('/* ax */', AX_FIXTURE).replace('/* transport */', '\n'.join(lifetime))
    return types + definitions() + '\n' + header + timer + body.replace('/* callbacks */', actual)


def test_prepared_lifetime():
    csrc.build_and_run(program(csrc.source('ua_audio.c')), threads=True,
                       extra=('-Wno-unused-parameter', '-DPREPARED_LIFETIME'))


def test_playback_stop():
    csrc.build_and_run(program(csrc.source('ua_audio.c')), threads=True,
                       extra=('-Wno-unused-parameter',))


def test_drain_before_ring_free():
    fini = csrc.extract(csrc.source('ua_audio.c'), 'void ua_audio_fini(')
    assert (fini.index('snd_card_free(audio->card)') <
            fini.index('cancel_work_sync(&audio->mkii_play_work)') <
            fini.index('down_write(&audio->dma_sem)') <
            fini.index('vfree(audio->mkii_shadow)') <
            fini.index('ua_audio_free_dma(ua)'))
