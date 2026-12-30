/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef OA_STEREO_PCM_H
#define OA_STEREO_PCM_H

#include <stdbool.h>
#include <stdint.h>
#include <time.h>

static inline uint64_t oa_monotonic_ns(void)
{
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t))
        return 0;
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

enum { FRAMES = 2048, RATE = 48000, RING = 8192, OUTPUTS = 10, INPUTS = 16 };
/* The hardware ring stays fixed. Leave a full graph request in ALSA
 * plus a period for watermark phase and one for the PCM handoff. */
enum {
    DESKTOP_FRAMES = 256,
    DESKTOP_QUANTUM = 1024,
    PLAYBACK_LEAD = DESKTOP_QUANTUM + 2 * DESKTOP_FRAMES,
    INSERT_MIN_LEAD = 8 * DESKTOP_FRAMES,
    INSERT_MAX_LEAD = 14 * DESKTOP_FRAMES,
};

/* The duplex owner extends only its first MON pull with the measured
 * PREPARE alignment. Ordinary pulls are a single completed count. */
struct oa_insert_start {
    uint64_t completed;
    uint64_t lead;
};

/* Capture frame k is paired with playback frame k + lead, but MON
 * for each block is pulled only after a whole capture period arrived.
 * Return the nominal remaining queue at that pull, before phase skew. */
static inline unsigned oa_insert_pull_lead(uint64_t lead)
{
    if (lead < INSERT_MIN_LEAD || lead > INSERT_MAX_LEAD)
        return 0;
    return (unsigned)lead - DESKTOP_FRAMES;
}

#define TEST_DIVISOR 64 /* Historical test sessions peak at -36.1 dBFS. */

typedef struct _snd_pcm snd_pcm_t;
int oa_validate_playback(const int32_t *data, unsigned period, bool unity);
int oa_pcm_configure(snd_pcm_t *pcm, bool capture, unsigned period, unsigned avail);
int oa_pcm_wait(snd_pcm_t *pcm, unsigned watermark);
int oa_pcm_block(snd_pcm_t *pcm, bool capture, int32_t *data, unsigned count,
                 const char **stage);

int run_pcm(bool capture, bool unity, bool desktop);

#endif
