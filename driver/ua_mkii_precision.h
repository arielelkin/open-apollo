/* SPDX-License-Identifier: GPL-2.0-only */
/* Optional Precision Mix Rack validation. Verify the complete, immutable
 * private setter digest table at CREATE, after matching the recipe. No
 * table entry selects a title or supplies a board authorization.
 */
#define UA_PRECISION_TABLE_SHA256 "8f51fb0f4382d57f853f0002418c1c7e836956fa690a3ff6cce866709659596c"

static const u8 ua_precision_pins[][32] = {
#include <ua_precision_pins.inc>
};

static bool ua_precision_id(u32 id)
{
	return id == 2061 || id == 2062 || id == 2063;
}

static bool ua_precision_manifest(void)
{
	u8 digest[32];
	char hex[65];

	sha256((const u8 *)ua_precision_pins, sizeof(ua_precision_pins), digest);
	*bin2hex(hex, digest, sizeof(digest)) = 0;
	return !strcmp(hex, UA_PRECISION_TABLE_SHA256);
}

/* Caller has already handled the carrier, routing and Mic translation.
 * These are complete startup, pre-edit and post-edit observation spans.
 */
static bool ua_precision_read(u32 id, u32 row, u32 word, u32 count, bool started)
{
#define SPAN(w, n) (word == (w) && count == (n))
	if (id == 2061 && ((row == 13 && !started) || row == 14 ||
			   row == 15 || row == 18 || row == 21))
		return SPAN(3, 3) || SPAN(7, 16) || SPAN(23, 9);
	if (row != 6 || !ua_precision_id(id))
		return false;
	if (SPAN(5, 4))
		return !started;
	if (SPAN(12, 1))
		return started;
	switch (id) {
	case 2062: /* Channel Strip */
		if (SPAN(12, 12) || SPAN(75, 16) || SPAN(91, 16) ||
		    SPAN(107, 9) || SPAN(341, 1))
			return true;
		if (!started)
			return SPAN(345, 8) || SPAN(355, 1) || SPAN(358, 1) ||
			       SPAN(365, 2) || SPAN(372, 1) || SPAN(379, 2);
		return SPAN(12, 3) || SPAN(15, 2) || SPAN(17, 1) || SPAN(18, 1) ||
		       SPAN(21, 1) || SPAN(75, 8) || SPAN(83, 8) || SPAN(91, 8) ||
		       SPAN(99, 8) || SPAN(115, 1);
	case 2063: /* Delay Mod and Delay Mod L */
		if (SPAN(12, 16) || SPAN(28, 14) || SPAN(44, 6))
			return true;
		if (!started)
			return SPAN(55, 1) || SPAN(58, 2);
		return SPAN(12, 7) || SPAN(27, 6) || SPAN(33, 9) || SPAN(41, 1);
	case 2061: /* Reflection Engine */
		if (SPAN(12, 16) || SPAN(28, 4))
			return true;
		if (!started)
			return SPAN(36, 3) || SPAN(55, 2) || SPAN(62, 2);
		return SPAN(12, 11) || SPAN(23, 4) || SPAN(27, 2) ||
		       SPAN(29, 3) || SPAN(31, 1);
	}
	return false;
#undef SPAN
}

/* The grid has exactly two variable words per setter, its matching
 * sequence numbers. Check both complete marker blocks, then look up
 * SHA-256 of LE32 (descriptor ID, initial sequence, stereo, body...).
 * The body includes all addresses, masks and coefficients in order.
 * ua_mkii_live_write has translated a physical edit to Virtual row 6.
 */
static bool ua_precision_write(const struct ua_mkii_classic *p, const u32 *cmd,
			       unsigned int nw, u32 next)
{
	unsigned int low = 0, high = ARRAY_SIZE(ua_precision_pins);
	u32 payload[3 + 27 - 8], end;
	u8 digest[32];

	if (nw < 12 || nw > 27 || !next || next >= 0x7f800000 - 3 ||
	    next < p->first_sequence || (next - p->first_sequence) % 3)
		return false;
	switch (p->id) {
	case 2062:
		end = 115;
		break;
	case 2063:
		end = 41;
		break;
	case 2061:
		end = 31;
		break;
	default:
		return false;
	}
	if (cmd[0] != 0x140004 || cmd[1] != 0x0600000c || cmd[2] || cmd[3] != next ||
	    cmd[nw - 4] != 0x140004 || cmd[nw - 3] != (0x06000000 | end) ||
	    cmd[nw - 2] || cmd[nw - 1] != next)
		return false;
	payload[0] = p->id;
	payload[1] = p->first_sequence;
	payload[2] = p->stereo;
	memcpy(payload + 3, cmd + 4, (nw - 8) * sizeof(*cmd));
	sha256((const u8 *)payload, (nw - 5) * sizeof(*cmd), digest);
	while (low < high) {
		unsigned int mid = low + (high - low) / 2;
		int cmp = memcmp(digest, ua_precision_pins[mid], sizeof(digest));

		if (!cmp)
			return true;
		if (cmp < 0)
			high = mid;
		else
			low = mid + 1;
	}
	return false;
}
