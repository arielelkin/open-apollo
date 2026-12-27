/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef OA_STEREO_PCM_H
#define OA_STEREO_PCM_H

#include <stdbool.h>

enum { FRAMES = 2048, RATE = 48000, RING = 8192, OUTPUTS = 10, INPUTS = 16 };
/* The hardware ring stays fixed. Desktop PCM handoffs run independently
 * of the negotiated PipeWire graph quantum. */
enum { DESKTOP_FRAMES = 256, PLAYBACK_LEAD = 5 * DESKTOP_FRAMES };
#define TEST_DIVISOR 64 /* Historical test sessions peak at -36.1 dBFS. */

int run_pcm(bool capture, bool unity, bool desktop);

#endif
