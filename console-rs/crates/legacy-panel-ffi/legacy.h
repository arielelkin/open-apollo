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
// The VST3 view requests the installed Legacy panel on attachment. Returns 1 while enabled.
int oa_legacy_artwork(void* panel, int enabled);
// Writes 820 x 280 packed RGBA8. Pass normalized Input, Output, Attack, Release,
// Ratio (4,8,12,20,ALL), normalized needle or NaN, active parameter or -1.
// Returns 1 on success.
int oa_legacy_render(void* panel, uint8_t* rgba, const float* values, float needle, int active);
// Same contract at a requested resolution, with capacity in bytes. Hit coordinates
// stay in the 820 x 280 design space, independent of output resolution.
int oa_legacy_render_sized(void* panel, uint8_t* rgba, size_t capacity, uint32_t width,
                           uint32_t height, const float* values, float needle, int active, int bypassed);
// Returns the parameter index, -1 for no hit or -2 for host bypass.
// Writes -1 for drag or toggle, normalized step for tap. A bypass hit
// with an explicit step means engage (0) or bypass (1).
int oa_legacy_hit(void* panel, int x, int y, float* choice);

// Optional locally installed classic artwork. Null selects the built-in face.
// key is the NUL-terminated catalog key. Width and height are logical points.
void* oa_classic_create(const char* key, uint32_t* width, uint32_t* height);
void oa_classic_destroy(void* panel);
// Render normalized catalog controls at 2x into width * height * 16 packed RGBA8 bytes.
int oa_classic_render_values(void* panel, uint8_t* rgba, size_t capacity,
                             const float* values, size_t count, int active, int bypassed);
// Same buffers. Pass the current title's confirmed meter packet, or zero to clear.
int oa_classic_render_meter(void* panel, uint8_t* rgba, size_t capacity,
                            const float* values, size_t count, int active, int bypassed, uint32_t meter);
// Slider travel in logical points, or zero for an ordinary dial.
float oa_classic_horizontal_span(void* panel, float x, float y);
// Use the same value bank as render_values. Coordinates are logical points.
// Return value and choice follow oa_legacy_hit.
int oa_classic_hit_values(void* panel, float x, float y, const float* values,
                          size_t count, float* choice);

#ifdef __cplusplus
}
#endif
