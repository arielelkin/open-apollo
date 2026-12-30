// SPDX-License-Identifier: GPL-2.0-only
#pragma once
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

// UI thread only. Each view owns one panel. No windowing, DSP or audio callbacks.
void* oa_legacy_create(void);
void oa_legacy_destroy(void* panel);
// Off initially. Returns 1 if enabled with the installed Legacy spec and artwork, otherwise 0.
int oa_legacy_artwork(void* panel, int enabled);
// Writes 820 x 280 packed RGBA8. Pass normalized Input, Output, Attack, Release,
// Ratio (4,8,12,20,ALL), normalized needle or NaN, active parameter or -1.
// Returns 1 on success.
int oa_legacy_render(void* panel, uint8_t* rgba, const float* values, float needle, int active);
// Same contract at a requested resolution, with capacity in bytes. Hit coordinates
// stay in the 820 x 280 design space, independent of output resolution.
int oa_legacy_render_sized(void* panel, uint8_t* rgba, size_t capacity, uint32_t width,
                           uint32_t height, const float* values, float needle, int active);
// Returns the parameter index or -1. Writes -1 for drag, normalized step for tap.
int oa_legacy_hit(void* panel, int x, int y, float* choice);

#ifdef __cplusplus
}
#endif
