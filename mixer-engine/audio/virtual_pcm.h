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

#ifdef __cplusplus
}
#endif
#endif
