/* SPDX-License-Identifier: GPL-2.0-only */
/* Optional, isolated BX 20 diagnostic. The private include contains only
 * ordered SHA-256 digests. Check the entire table before admitting CREATE.
 */
#define UA_BX20_MATRIX 37u
#define UA_BX20_PAGES 1145u
#define UA_BX20_TABLE_SHA256 "3e133d36270fb7bf750a3e91bf1905520a4dd6b68358a19b332eb6306c71ae01"

static const u8 ua_bx20_pins[][32] = {
#include <ua_bx20_pins.inc>
};

/* Exact staged observations, including three single-word tank samples.
 * These reads never extend the running instance's allowlist. */
static const struct {
	u32 row, word, count;
} ua_bx20_reads[] = {
	{0,0,3}, {0,4,2}, {1,1,2}, {1,5,1}, {1,8,1}, {1,16,1},
	{6,87,2}, {33,4,2}, {33,7,1}, {33,9,16}, {33,25,16}, {33,41,5}, {33,633954,1},
	{0,1,2}, {6,1,2}, {6,4,1}, {0,9,1}, {1,4,1},
	{33,94,1}, {33,317026,1}, {33,632929,1}, {0,7,1},
};

static bool ua_bx20_manifest(void)
{
	u8 digest[32];
	char hex[65];

	BUILD_BUG_ON(ARRAY_SIZE(ua_bx20_pins) != UA_BX20_PAGES + ARRAY_SIZE(ua_bx20_reads));
	BUILD_BUG_ON(ARRAY_SIZE(ua_bx20_pins) > 65535);
	sha256((const u8 *)ua_bx20_pins, sizeof(ua_bx20_pins), digest);
	*bin2hex(hex, digest, sizeof(digest)) = 0;
	return !strcmp(hex, UA_BX20_TABLE_SHA256);
}

static bool ua_bx20_stage_read(unsigned int step, u32 row, u32 word, unsigned int nr)
{
	unsigned int i = step - UA_BX20_PAGES;

	return i < ARRAY_SIZE(ua_bx20_reads) && ua_bx20_reads[i].row == row &&
	       ua_bx20_reads[i].word == word && ua_bx20_reads[i].count == nr;
}

/* WRITE pages include every original address, header and mask before
 * relocation. Read replies cover the full expected data at the span above. */
static bool ua_bx20_matches(unsigned int step, const u32 *words, unsigned int count)
{
	u8 digest[32];

	if (step >= ARRAY_SIZE(ua_bx20_pins))
		return false;
	sha256((const u8 *)words, count * sizeof(*words), digest);
	return !memcmp(digest, ua_bx20_pins[step], sizeof(digest));
}

/* ua_inst_check_cmds() has already checked block boundaries and links. */
static bool ua_bx20_initialize(unsigned int step, const u32 *cmd, unsigned int nw)
{
	unsigned int i;

	if (step >= UA_BX20_PAGES)
		return false;
	for (i = 0; i < nw; i += cmd[i] & 0xffff)
		if (cmd[i + 1] < 0x06000005 || cmd[i + 1] >> 24 > 33 || cmd[i + 2])
			return false;
	return ua_bx20_matches(step, cmd, nw);
}
