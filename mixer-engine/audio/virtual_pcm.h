/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef OA_VIRTUAL_PCM_H
#define OA_VIRTUAL_PCM_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* hw:<card>,0 only. Each cycle gets 256 frames of S32_LE at 48 kHz,
 * capture[16 * frame + lane] and zeroed mono send[frame] for Virtual 1.
 * Return 0 to submit, 1 to stop without submitting, or a negative error.
 * Run returns 0 on stop, negative on failure. -EUCLEAN takes precedence
 * if either stream failed to drop or close. */
int oa_virtual_run(const char *device, void *ctx,
                   int (*cycle)(void *ctx, const int32_t *capture, int32_t *send));

/* PREPARE alignment stays constant. The queue remaining at a pull depends
 * on when capture actually woke and can be much smaller after a stall. */
struct oa_playback_window {
    unsigned lead;
    unsigned queued;
    uint64_t measured_ns;
};

/* The combined desktop profile uses the supervisor's private ALSA
 * configuration. Verify both raw device identities before PREPARE.
 * The callback fills only MON 0/1 of a 10-channel playback packet and
 * the independent mono Virtual 1 send. Other nonzero lanes are fatal. */
typedef int oa_desktop_cycle(void *ctx, const int32_t *capture, int32_t *send,
                             int32_t *monitor, const struct oa_playback_window *window);
int oa_desktop_virtual_run(int card, void *ctx, oa_desktop_cycle *cycle);

/* The Twin has four Virtual channels between CUE2 and CUE1 in its
 * 48 kHz playback map. All active profiles reserve a contiguous prefix. */
enum { OA_MAX_VIRTUAL_LANES = 4 };

static inline int oa_valid_virtual_lanes(unsigned lanes)
{
    return lanes == 1 || lanes == 2 || lanes == OA_MAX_VIRTUAL_LANES;
}

/* Explicit live profile only. Each planar send contains 256 frames.
 * Keep the original API fixed to Virtual 1 for every legacy caller. */
int oa_desktop_virtual_lanes(int card, void *ctx, oa_desktop_cycle *cycle, unsigned lanes);

#ifdef __cplusplus
}
#endif
#endif
