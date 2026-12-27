/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef OA_STEREO_PCM_H
#define OA_STEREO_PCM_H

#include <stdbool.h>

enum { FRAMES = 2048, RATE = 48000, RING = 8192, OUTPUTS = 10, INPUTS = 16 };
#define TEST_DIVISOR 64 /* Historical test sessions peak at -36.1 dBFS. */

int run_pcm(bool capture, bool unity);

#endif
