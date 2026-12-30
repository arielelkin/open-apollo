/* SPDX-License-Identifier: GPL-2.0-only */
/* Included by ua_plugin_instance.c. Developer validation only, native
 * 48 kHz inserts. Virtual class codes are in vst3/classics.json.
 * A family authorization never selects a particular implementation. */
const struct ua_mkii_classic *ua_mkii_classic_lookup(u32 code, u32 id)
{
	static const struct ua_mkii_classic profiles[] = {
		[1] = { 2075, 8, "75db23b5b9e894b6301cfcdd9fc1fe4f47f91ab845d120efd911de8127149d0f" },
		[2] = { 2130, 1, "e2716543703bc25a5d5c25952b6e27b763c20603ac6fa436758da3e706d8b068", 0x5f3d6db0 },
		[3] = { 2130, 1, "3b3f15adc993ad64d3833d8b48412a761b4213a86cd35d903e5ecd900705bb45", 0x5f935550 },
		[4] = { 2130, 1, "2f386f45ef5b4bdc567836f0ea6f638867805e0383a7457a366b2a89599e1241", 0x63a46f37, true },
		[5] = { 2070, 14, "941d539b5efa8c63ec4bd9cf199828e3c5d2ac5fd32208085d770566f49f6650" },
		[6] = { 2120, 12, "1dfd00e8b468e378e434c4582efd8e4a19f1840b88ac1df6d8dc0e2e01a511e5" },
		[7] = { 2120, 12, "eacbeca2086926b6fc4229ea130f686e42f94a5e6e3d88b15e86d25d3e3d4bca" },
		/* No Rev E (8). Its readback has not been qualified. */
		[9] = { 2181, 23, "ccba25c7e94be5d54421099f8e3dddf2309ad6392f2bc62596fbc16a8c49d8c5" },
		[10] = { 2067, 14, "963a31f35cfdbbdc6bf7664be4b934ca8a634493bd3fbd908549286fea6af128" },
	};

	if (!id || code >= ARRAY_SIZE(profiles) || profiles[code].id != id)
		return NULL;
	return &profiles[code];
}

/* 12.0.0.602. SHA-256 of four concatenated SHA-256 digests, in order:
 * six LE32 words below, module hashes, four LE32 words per private row,
 * complete LE32 staged command list. Only hash the checked kernel copies.
 * Any other byte order fails closed. Catalog and board checks still apply. */
static bool ua_classic_recipe(const struct ua_mkii_classic *p,
			      const struct ua_plugin_instance *req, const u8 (*sha)[32],
			      const struct ua_memspec_row *rows, const u32 *cmd)
{
	u32 meta[] = { req->render_id, req->n_resources, req->n_private,
		       req->reserved[1], req->reserved[4], req->reserved[5] };
	u8 parts[4][32], digest[32];
	char hex[65];

	sha256((const u8 *)meta, sizeof(meta), parts[0]);
	sha256((const u8 *)sha, req->n_resources * sizeof(*sha), parts[1]);
	sha256((const u8 *)rows, req->n_private * sizeof(*rows), parts[2]);
	sha256((const u8 *)cmd, req->reserved[1] * sizeof(*cmd), parts[3]);
	sha256((const u8 *)parts, sizeof(parts), digest);
	*bin2hex(hex, digest, sizeof(digest)) = 0;
	return p->id == req->render_id && !strcmp(hex, p->pin);
}

/* A live CREATE carries no class selector. Different products sharing a
 * board ID must still match one complete, pinned implementation. */
static const struct ua_mkii_classic *ua_mkii_live_recipe(
	const struct ua_plugin_instance *req, const u8 (*sha)[32],
	const struct ua_memspec_row *rows, const u32 *cmd)
{
	static const struct ua_mkii_classic ln = {
		.id = 2054, .pin = "1ddd004850257c1eb4cd10f3b6fbebf14071e462a5016dcc4f5cb7f0f97ad7f5"
	};
	/* Same authorized effect, distinct Mic carrier and recording tap.
	 * The immutable recipe binds the choice. Never use a global REC bit. */
	static const struct ua_mkii_classic inputs[] = {
		{ .id = 2054, .input = true, .record = true,
		  .pin = "e2cd0c51ece8644cb1db6c22d8c72cb1d19539bff6ed74cf16fbbae0bdf06b56" },
		{ .id = 2054, .input = true,
		  .pin = "670c28d0f4525a679a6bf14e51f7d91ed0e41b1c2d7246e41bfccbd3d50bf990" },
	};
	/* Classes 11 and 12 are live only. Both aligned pairs share the
	 * same recipe per effect. Check SYNCH separately. */
	static const struct ua_mkii_classic paired[] = {
		{ .id = 2181, .first_sequence = 23, .stereo = true,
		  .pin = "38bf012ad638dd4eebe9e7926ef607ccbccde08dfb68523d765011a9efea48e6" },
		{ .id = 2067, .first_sequence = 14, .stereo = true,
		  .pin = "c2f73802ab8bdc08aa7eace748122002f6fd344fcb1c600797a7503ccf84c620" },
	};
	const struct ua_mkii_classic *p;
	unsigned int i;

	for (i = 0; i < ARRAY_SIZE(paired); i++)
		if (req->render_id == paired[i].id && ua_classic_recipe(&paired[i], req, sha, rows, cmd))
			return &paired[i];
	if (req->render_id == ln.id && (req->reserved[0] & 0xffff) < 2) {
		for (i = 0; i < ARRAY_SIZE(inputs); i++)
			if (ua_classic_recipe(&inputs[i], req, sha, rows, cmd))
				return &inputs[i];
		return NULL;
	}
	if (req->render_id == ln.id)
		return ua_classic_recipe(&ln, req, sha, rows, cmd) ? &ln : NULL;
	for (i = 1; i <= 10; i++) {
		p = ua_mkii_classic_lookup(i, req->render_id);
		if (p && ua_classic_recipe(p, req, sha, rows, cmd))
			return p;
	}
	return NULL;
}

struct ua_classic_span {
	u32 row, word, count; /* word can exceed 16 bits */
};

/* Share the isolated Virtual 1 bench's exact Pultec control banks. */
static bool ua_mkii_pultec_read(unsigned int row, u32 word, unsigned int nr);
static bool ua_mkii_pultec_write(const u32 *cmd, unsigned int nw, u32 next);

static bool ua_mkii_route_read(u32 row, u32 word, u32 count)
{
	static const struct ua_classic_span route[] = {
		{0,0,3}, {0,4,2}, {6,1,2}, {6,4,1}, {0,9,1}, {1,4,1}, {0,7,1},
	};
	unsigned int i;

	for (i = 0; i < ARRAY_SIZE(route); i++)
		if (row == route[i].row && word == route[i].word && count == route[i].count)
			return true;
	return false;
}

static bool ua_classic_read(const struct ua_mkii_classic *p, u32 row, u32 word, u32 count,
			    bool live, bool started)
{
	static const struct ua_classic_span input[] = {
		{1,1,2}, {1,5,1}, {1,8,1}, {1,16,1},
	};
	static const struct ua_classic_span ln_init[] = {
		{6,5,1}, {6,7,4}, {6,14,4}, {6,19,1}, {6,24,1}, {6,29,16}, {6,45,11},
		{6,58,2}, {9,3,2}, {10,3,3}, {10,7,16}, {10,23,7}, {11,3,3}, {11,7,11},
	};
	static const struct ua_classic_span legacy_init[] = {
		{6,5,1}, {6,7,4}, {6,14,6}, {9,3,3}, {9,7,16}, {9,23,16}, {9,39,7}, {9,48,2},
		{10,3,3}, {10,7,16}, {10,23,1}, {10,26,2}, {10,36,6}, {10,43,16}, {10,59,6},
	};
	static const struct ua_classic_span optical_init[] = {
		{6,5,1}, {6,65,1}, {6,70,1}, {6,77,1}, {6,79,3}, {6,94,1}, {7,32,16},
		{7,48,16}, {7,64,16}, {7,80,13}, {7,94,1}, {7,96,1}, {7,98,16}, {7,114,16},
		{7,130,16}, {9,3,1}, {9,7,16}, {9,23,16}, {9,39,2},
	};
	static const struct ua_classic_span optical[] = {
		{6,65,1}, {7,141,1}, {9,7,1}, {9,7,16}, {9,10,16}, {9,26,3},
		{9,31,1}, {9,32,1}, {9,33,8}, {9,40,1},
	};
	static const struct ua_classic_span se[] = {
		{6,12,4}, {6,17,1}, {6,20,16}, {6,36,11}, {6,50,3}, {6,54,2},
	};
	static const struct ua_classic_span fet_init[] = {
		{6,7,16}, {6,23,12}, {6,51,5}, {6,107,15}, {6,122,10}, {6,143,9},
		{6,168,16}, {6,184,3}, {6,200,11},
	};
	static const struct ua_classic_span fet[] = {
		{6,59,16}, {6,75,16}, {6,91,16}, {6,133,1}, {6,138,1},
		{6,153,7}, {6,163,1}, {9,3,2},
	};
	static const struct ua_classic_span spring[] = {
		{6,87,2}, {33,4,2}, {33,7,1}, {33,9,16}, {33,25,16}, {33,41,5}, {33,633954,1},
	};
	static const struct ua_classic_span eqp_init[] = {
		{6,19,4}, {6,24,2}, {10,3,1}, {10,7,4}, {13,3,1}, {13,7,16}, {13,23,8}, {13,32,1},
	};
	unsigned int i;

#define AT(r,w,n) (row == (r) && word == (w) && count == (n))
#define ALLOW(list) do { \
	for (i = 0; i < ARRAY_SIZE(list); i++) \
		if (AT(list[i].row, list[i].word, list[i].count)) \
			return true; \
} while (0)
	if (p->input) {
		/* The 1176 follows ten Mic rows instead of six Input rows.
		 * Only the corresponding staged spans and route checks move. */
		if (live || (row >= 2 && row < 10))
			return false;
		if (row >= 10)
			row -= 4;
		if (ua_mkii_route_read(row, word, count))
			return true;
		if (!started) {
			ALLOW(input);
			ALLOW(ln_init);
		}
		return false;
	}
	if (p->stereo && (AT(0,1,2) || (p->id == 2181 && started && live && AT(33,9,5))))
		return true;
	if (!live && ua_mkii_route_read(row, word, count))
		return true;
	if (!started) {
		ALLOW(input);
		if ((p->id == 2130 || p->id == 2120) && row >= 10 && row <= 13)
			return (word == 3 && count == 3) || (word == 7 && count == 1);
		switch (p->id) {
		case 2054:
			ALLOW(ln_init);
			break;
		case 2075:
			ALLOW(legacy_init);
			break;
		case 2130:
			ALLOW(optical_init);
			break;
		case 2070:
			ALLOW(se);
			return AT(6,5,4) || AT(6,48,1) || AT(6,58,3);
		case 2120:
			ALLOW(fet);
			ALLOW(fet_init);
			break;
		case 2181:
			ALLOW(spring);
			break;
		case 2067:
			ALLOW(eqp_init);
			break;
		}
		return false;
	}
	if (!live && p->id != 2181)
		return false;
	switch (p->id) {
	case 2067:
		return ua_mkii_pultec_read(row, word, count);
	case 2075:
		return AT(6,14,6) || AT(9,45,1);
	case 2130:
		ALLOW(optical);
		return p->la2 ? AT(9,23,6) || AT(9,31,10) :
				AT(9,23,16) || AT(9,29,2) || AT(9,39,2);
	case 2070:
		ALLOW(se);
		return row == 6 && word >= 50 && word <= 52 && count == 1;
	case 2120:
		ALLOW(fet);
		return AT(6,51,1) || AT(6,107,16) || AT(6,123,9) || AT(6,143,6) || AT(6,170,3);
	case 2181:
		ALLOW(spring);
		return AT(33,9,1) || AT(33,18,4) || AT(33,26,1) ||
		       (live && (AT(6,87,1) || AT(6,88,1) || AT(19,2,1) || AT(20,2,1) ||
				 AT(33,6,1) || AT(33,27,16) || AT(33,43,3)));
	}
	return false;
#undef AT
#undef ALLOW
}

/* ua_inst_check_cmds has already rejected out-of-row and linked writes.
 * Compare every unmasked command in order. Bound binary32 magnitudes
 * without floating point, including all elements of multiword blocks.
 * A marker always occupies one word. Its value is an exact sequence
 * number, independent of the magnitude limit for coefficients. */
#define MARK 0u
#define SECOND_MARK U32_MAX
static bool ua_classic_batch(const u32 *cmd, unsigned int nw,
			     const struct ua_classic_span *spans, unsigned int n,
			     u32 limit, u32 next)
{
	unsigned int i, j, pos = 0;

	for (i = 0; i < n; i++) {
		u32 count = spans[i].count;
		bool marker = count == MARK || count == SECOND_MARK;
		u32 len = marker ? 4 : count + 3;

		if (len > nw - pos || cmd[pos] != (0x00140000 | len) ||
		    cmd[pos + 1] != ((spans[i].row << 24) | spans[i].word) || cmd[pos + 2])
			return false;
		if (marker) {
			u32 seq = next + (count == SECOND_MARK);

			if (seq >= 0x7f800000 || cmd[pos + 3] != seq)
				return false;
		} else {
			for (j = 3; j < len; j++)
				if ((cmd[pos + j] & 0x7fffffff) > limit)
					return false;
		}
		pos += len;
	}
	return pos == nw;
}

#define BATCH(list,limit) ua_classic_batch(cmd, nw, list, ARRAY_SIZE(list), limit, next)
#define ONE 0x3f800000u

static bool ua_classic_optical(const struct ua_mkii_classic *p, const u32 *cmd,
			       unsigned int nw, u32 next)
{
	static const struct ua_classic_span legacy[] = {
		{6,14,MARK}, {6,15,1}, {6,16,1}, {6,17,1}, {6,18,1}, {6,19,MARK},
	};
	static const struct ua_classic_span peak[] = {
		{9,7,MARK}, {9,26,1}, {9,27,1}, {9,28,1}, {9,32,1}, {9,10,16}, {9,40,MARK},
	};
	static const struct ua_classic_span gain[] = { {9,7,MARK}, {9,31,1}, {9,40,MARK} };
	static const struct ua_classic_span limit[] = { {9,7,MARK}, {9,29,2}, {9,40,MARK} };
	static const struct ua_classic_span emphasis[] = { {9,7,MARK}, {9,33,7}, {9,40,MARK} };
	unsigned int i;

	if (p->id == 2075)
		return BATCH(legacy, 0x44200000) && cmd[7] <= 0x44200000 &&
		       cmd[11] <= 0x40400000 && cmd[15] <= 0x43200000 && cmd[19] == ONE;
	switch (nw) {
	case 12:
		return BATCH(gain, 0x43200000) && cmd[7] <= 0x43200000;
	case 13:
		return !p->la2 && BATCH(limit, ONE) &&
		       ((cmd[7] == ONE && !cmd[8]) ||
			(cmd[7] == 0x3f7d70a4 && cmd[8] && cmd[8] <= 0x3d800000));
	case 18:
		return BATCH(emphasis, ONE);
	case 43:
		/* Two nonnegative pot sections <= 100 k, fixed variant tag,
		 * gain <= 370, two normalized filter sections. */
		if (!BATCH(peak, p->peak_tag) || cmd[7] > 0x47c35000 || cmd[11] > 0x47c35000 ||
		    cmd[15] != p->peak_tag || cmd[19] > 0x43b90000 || cmd[23] || cmd[31])
			return false;
		for (i = 23; i < 39; i++)
			if ((cmd[i] & 0x7fffffff) > ONE)
				return false;
		return true;
	}
	return false;
}

/* 1176SE. Ratio additionally recalculates both time constants and
 * writes a second sequenced bank. Attack/release alone are scalars. */
static bool ua_classic_se(const u32 *cmd, unsigned int nw, u32 next, u32 *advance)
{
	static const struct ua_classic_span ratio[] = {
		{6,51,1}, {6,50,1},
		{6,54,1}, {6,55,1}, {6,52,1}, {6,12,MARK}, {6,13,1}, {6,14,1}, {6,15,1}, {6,17,MARK},
		{6,20,SECOND_MARK}, {6,21,1}, {6,22,1}, {6,23,1}, {6,24,1}, {6,25,1},
		{6,26,1}, {6,27,1}, {6,28,1}, {6,29,1}, {6,30,16}, {6,46,SECOND_MARK},
	};

	if (nw == 4) {
		*advance = 0;
		return cmd[0] == 0x00140004 && !cmd[2] && cmd[3] && cmd[3] <= ONE &&
		       (cmd[1] == 0x06000032 || cmd[1] == 0x06000033);
	}
	if (nw == 103) {
		if (!BATCH(ratio, 0x42800000) || !cmd[3] || cmd[3] > ONE ||
		    !cmd[7] || cmd[7] > ONE)
			return false;
		*advance = 6;
		cmd += 8;
	} else if (!ua_classic_batch(cmd, nw, ratio + 2, 8, 0x41800000, next)) {
		return false;
	}
	return cmd[3] <= ONE && cmd[7] <= ONE && cmd[11] == 3 &&
	       cmd[19] <= ONE && cmd[23] <= 0x41800000 && !cmd[27];
}

/* Rev A and AE. A time-constant change emits two complete consecutive
 * banks. Only the native fixed reset words may touch the small row 9. */
static bool ua_classic_fet(const u32 *cmd, u32 next)
{
	static const struct ua_classic_span update[] = {
		{6,59,MARK}, {6,138,1}, {6,69,1}, {6,70,1}, {6,73,1}, {6,74,1}, {6,75,1},
		{6,76,1}, {6,77,1}, {6,78,1}, {6,143,1}, {6,144,1}, {6,145,1}, {6,146,1},
		{6,160,1}, {6,161,1}, {6,147,1}, {6,148,1}, {6,153,1}, {6,154,1}, {6,155,1},
		{6,156,1}, {6,157,1}, {6,79,1}, {6,80,1}, {6,81,1}, {6,71,1}, {6,72,1},
		{9,0,5}, {6,82,30}, {6,112,18}, {6,60,1}, {6,130,1}, {6,131,1}, {6,51,1},
		{6,62,1}, {6,63,1}, {6,64,1}, {6,65,1}, {6,66,1}, {6,170,1}, {6,171,1},
		{6,158,1}, {6,159,1}, {6,67,1}, {6,68,1}, {6,163,1}, {6,172,1}, {6,61,1}, {6,133,MARK},
	};

	return ua_classic_batch(cmd, 250, update, ARRAY_SIZE(update), 0x44000000, next) &&
	       cmd[59] == 64 && cmd[63] == 0x3c800000 &&
	       cmd[91] == 3 && !memchr_inv(cmd + 115, 0, 5 * sizeof(*cmd)) &&
	       cmd[189] == 1 && cmd[245] == ONE;
}

static bool ua_classic_spring(const u32 *cmd, unsigned int nw, bool live, u32 next,
			      u32 *advance, bool stereo)
{
	static const struct ua_classic_span matrix[] = {
		{33,1,MARK}, {33,9,MARK}, {33,10,1}, {33,11,1}, {33,12,1}, {33,13,1},
		{33,26,MARK}, {33,633954,MARK},
	};
	static const struct ua_classic_span calibration[] = {
		{33,1,MARK}, {33,9,MARK}, {33,18,1}, {33,20,1}, {33,19,1}, {33,21,1},
		{33,26,MARK}, {33,633954,MARK},
	};
	static const struct ua_classic_span predelay[] = { {19,2,1}, {20,2,1} };
	static const struct ua_classic_span decay[] = { {33,4,1}, {33,5,1} };
	const struct ua_classic_span tone[] = {
		{6,cmd[1] == 0x06000057 ? 87 : 88,1}, {33,1,MARK}, {33,27,MARK},
		{33,28,17}, {33,45,MARK}, {33,633954,MARK},
	};
	unsigned int i;

	/* Stereo starts with a single identity-matrix setter. The same
	 * four dry/wet transitions then run one sequence step later. */
	if (stereo && next == 23)
		return live && BATCH(matrix, ONE) && cmd[11] == ONE && !cmd[15] &&
		       !cmd[19] && cmd[23] == ONE;
	if (next < (stereo ? 38 : 35)) {
		u32 phase = next - (stereo ? 3 : 0);
		u32 dry = phase == 26 ? ONE : phase == 32 ? 0 : 0x3f6c0535;
		u32 wet = phase == 26 ? 0 : phase == 32 ? ONE : 0x3ec64bf8;

		return live == (phase >= 29) && BATCH(calibration, ONE) &&
		       cmd[11] == dry && cmd[15] == dry && cmd[19] == wet && cmd[23] == wet;
	}
	if (!live)
		return false;
	if (nw == 40) {
		if (!BATCH(tone, 0x41200000) || cmd[15])
			return false;
		/* The third coefficient of each of the first four triples can
		 * exceed unity. The full 33 x 33 sweep stays below 1.5. */
		for (i = 16; i < 32; i++) {
			u32 bound = i <= 27 && i % 3 == 0 ? 0x3fc00000 : ONE;

			if ((cmd[i] & 0x7fffffff) > bound)
				return false;
		}
		return true;
	}
	*advance = 0;
	if (nw == 4)
		return cmd[0] == 0x00140004 && cmd[1] == 0x21000006 && !cmd[2] && cmd[3] <= 1;
	return nw == 8 && cmd[3] == cmd[7] &&
	       ((BATCH(predelay, ONE) && cmd[3] <= 12000) || (BATCH(decay, ONE) && cmd[3] <= ONE));
}

/* One native edit. The service validates full pre/post observations.
 * The offline mapper reserves two unused sequences for each bank.
 * Advance only on a successful, epoch-checked publication. */
static bool ua_classic_write(const struct ua_mkii_classic *p, const u32 *cmd,
			     unsigned int nw, bool live, u32 next, u32 *advance)
{
	if (nw < 4 || !next || next >= 0x7f800000 || (!live && p->id != 2181))
		return false;
	*advance = 3;
	switch (p->id) {
	case 2067:
		/* The three DAW controls update EQ only. Power stays on. */
		return nw == 28 && ua_mkii_pultec_write(cmd, nw, next);
	case 2075:
	case 2130:
		return ua_classic_optical(p, cmd, nw, next);
	case 2070:
		return ua_classic_se(cmd, nw, next, advance);
	case 2120:
		if (nw == 500) {
			*advance = 6;
			if (!ua_classic_fet(cmd + 250, next + 1))
				return false;
		} else if (nw != 250) {
			return false;
		}
		return ua_classic_fet(cmd, next);
	case 2181:
		return ua_classic_spring(cmd, nw, live, next, advance, p->stereo);
	}
	return false;
}
#undef SECOND_MARK
#undef MARK
#undef ONE
#undef BATCH
