/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef OA_STEREO_PCM_H
#define OA_STEREO_PCM_H

#include <stdbool.h>

enum { RATE = 48000, RING = 8192, OUTPUTS = 10, INPUTS = 16 };
/* The hardware ring stays fixed. Leave a full graph request in ALSA
 * plus a period for watermark phase and one for the PCM handoff. */
enum {
    DESKTOP_FRAMES = 256,
    DESKTOP_QUANTUM = 1024,
    PLAYBACK_LEAD = DESKTOP_QUANTUM + 2 * DESKTOP_FRAMES,
};

int run_pcm(bool capture);

#endif
