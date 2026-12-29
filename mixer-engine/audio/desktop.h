/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef OA_DESKTOP_H
#define OA_DESKTOP_H

#include "pcm.h"
#include <pipewire/loop.h>

struct desktop;
struct desktop *desktop_open(struct pw_loop *loop, int owner, struct spa_source *data_ready);
bool desktop_insert_lead(struct desktop *d, uint64_t lead);
const char *desktop_check(struct desktop *d, bool *ready);
const char *desktop_capture(struct desktop *d, const int32_t *capture, uint64_t boot_ns);
int desktop_playback(struct desktop *d, int32_t playback[][OUTPUTS]);

#endif
