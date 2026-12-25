/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef OA_STEREO_PCM_H
#define OA_STEREO_PCM_H

#include <stdbool.h>

enum { FRAMES = 2048, RATE = 48000, RING = 8192, OUTPUTS = 10, INPUTS = 16 };
#define CLIP_DIVISOR 64 /* Full scale at the client becomes -36.1 dBFS. */

int run_pcm(bool capture);

#endif
