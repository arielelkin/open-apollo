# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the cached capture settings before the first mixer flush."""
import re

import csrc


def test_capture_batch_preserves_preamp_and_monitor():
    audio = csrc.source('ua_audio.c')
    connect = csrc.extract(audio, 'static int ua_audio_connect(')
    guard = 'if (!ua->dsp_inherited) {'
    assert connect.count(guard) == 1
    seed = csrc.extract(connect, guard)
    defs = re.findall(r'^#define UA_(?:DEV_APOLLO_(?:TWIN_MKII|TWIN_X|TWIN_X_GEN2|X4|X8P)|MIXER_BATCH_COUNT)\s+.*$',
                      csrc.source('ua_apollo.h'), re.M)
    prefix = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
typedef uint32_t u32;
typedef uint64_t u64;
#define BIT_ULL(s) (1ULL << (s))
#define GENMASK_ULL(h,l) (BIT_ULL((h) + 1) - BIT_ULL(l))
struct ua_device {
	u32 device_type;
	u32 mixer_val[UA_MIXER_BATCH_COUNT], mixer_mask[UA_MIXER_BATCH_COUNT];
	bool mixer_dirty, dsp_inherited, mkii_duplex;
};
'''
    helper = 'static void seed_capture(struct ua_device *ua) {\n' + seed + '\n}'
    main = r'''
static void check(u32 type, bool inherited, bool duplex)
{
	struct ua_device ua = { .device_type = type, .dsp_inherited = inherited,
			       .mkii_duplex = duplex };

	for (int s = 0; s < UA_MIXER_BATCH_COUNT; s++) {
		ua.mixer_val[s] = 0xab00 + s;
		ua.mixer_mask[s] = 0xcd00 + s;
	}
	seed_capture(&ua);
	assert(ua.mixer_dirty == !inherited);
	for (u32 s = 0; s < UA_MIXER_BATCH_COUNT; s++) {
		bool keep = inherited || s == 0 || s == 2 || s == 3 || s == 13 ||
			s == 16 || s == 17 || s == 23 ||
			(duplex && (s == 1 || (s >= 18 && s <= 22)));

		assert(ua.mixer_val[s] == (keep ? 0xab00 + s : s == 35 ? 5 : 0x20));
		assert(ua.mixer_mask[s] == (keep ? 0xcd00 + s : s == 35 ? 0x1f : 0xff));
	}
}
int main(void)
{
	for (int inherited = 0; inherited < 2; inherited++) {
		check(UA_DEV_APOLLO_X4, inherited, false);
		check(UA_DEV_APOLLO_X8P, inherited, false);
		check(UA_DEV_APOLLO_TWIN_X, inherited, false);
		check(UA_DEV_APOLLO_TWIN_X_GEN2, inherited, false);
		check(UA_DEV_APOLLO_TWIN_MKII, inherited, false);
		check(UA_DEV_APOLLO_TWIN_MKII, inherited, true);
	}
	return 0;
}
'''
    csrc.build_and_run('\n'.join([*defs, prefix, helper, main]))
