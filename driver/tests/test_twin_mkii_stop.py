# SPDX-License-Identifier: GPL-2.0-only
"""Playback release while capture keeps fetching both rings."""
import csrc
from test_period_timer_lifetime import PREFIX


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
    return header + PREFIX.replace('PCM_FIELDS', fields) + body.replace('/* callbacks */', actual)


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
