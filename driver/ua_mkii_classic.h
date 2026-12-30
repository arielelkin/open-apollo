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

/* Each pin covers the complete ordered CREATE, including module order,
 * shared Mic strip, delay, every link and initial tap. Reproduce from
 * checked single-title inputs with desktop_chain.compose and recipe_pin
 * in tests/test_mkii_classic.py. No caller-supplied row offsets. */
struct ua_mkii_chain {
	unsigned int count;
	struct ua_mkii_classic effect[4];
	u32 sequence[4];
};

static bool ua_mkii_input_chain(struct ua_mkii_chain *chain,
				const struct ua_plugin_instance *req, const u8 (*sha)[32],
				const struct ua_memspec_row *rows, const u32 *cmd,
				const u32 *ids, unsigned int count)
{
	static const struct {
		u32 ids[4];
		const char *rec, *mon;
	} pins[] = {
		{ { 2054, 2054 },
		  "759f655c66b73045b3aefac26ecdd8d9a1ae886dda5ee6e0d12b05eb69f50f65",
		  "5444f90b2d7b274f1be52725f9353ccb79443a482eab93697769371744ce428b" },
		{ { 2054, 2080 },
		  "3dcf859c83bd52705415860e91b4a87b097e67a297290def814d3366c61de28d",
		  "7d365a779fb35c68537816585f0769091871b20def665d8d6de5aef7aab5649b" },
		{ { 2054, 2190 },
		  "b440bd8cee7d1f4844520c2a451ac55814df6d53e17d488c2dc42b783aa10284",
		  "8e1ca497cfc4c53335e719d479e5f6cd56a78be8a52ea8dce2e0e8ad22a9eac0" },
		{ { 2080, 2054 },
		  "99a4b1b9e7e329628637fd13e93fde9288f92b1e246652ccfe733112666bd5fc",
		  "d523a8ce3fe8e3e90a7b1b3f738b22f097a415a236a5e7f8d74752e278f0f9f6" },
		{ { 2080, 2080 },
		  "2594d4b344930ac834fea664b1570bcd155d50e27870dc0efb414c1f73ef3013",
		  "2fe87caf1397958dc9d17951d0f26d6bc3450a16e249647079bee4251963672f" },
		{ { 2080, 2190 },
		  "9766d09444efd3c32d02a6cbb5ab6517c3bcdda349b9057d0f3268d776ad4fa8",
		  "0df2c69d765b41b8b06cb79463b05cf459a0d7efb3f82bcb94020d2c1c3708e0" },
		{ { 2190, 2054 },
		  "3a7d97a6c9b7eb42dee0d4e1f0e8c86eac858f995877c82aef8b1e92657868ee",
		  "3a388fc361a3cfb7dd7ab3c1f9d2e96c8ef5f0b32f30c629ce45b99cfce96aaa" },
		{ { 2190, 2080 },
		  "d2ae103410fb8d6c5d51547c041ab687917ee4fbce3ded8cf58e6511f9e3c1ce",
		  "31a552d4b30e4615014df1fc803ad4028b24ecafe8a20560d14286e7d8ee0df4" },
		{ { 2054, 2054, 2054 },
		  "a436923bfce8f9e0a4bbc83f5fe17445c135e36ea032e8cfc5000f41d87f4392",
		  "4ce0abd6428f53daca4df77204ab4c3b9a7f6224eea6a78e2286f368b05e081d" },
		{ { 2054, 2054, 2080 },
		  "3ffb1bcaedd9c106bd3269faec9fb782df54b578d005dbbd4a750d867d68dedd",
		  "6799ff939aa7d804cedc0673a609e1937737eb7bb0ac5eb3011447de25ccf635" },
		{ { 2054, 2080, 2054 },
		  "4de324328d98f164f6f6f77227cadf56f71d0175f64645abe4259b24280a150b",
		  "fb8150bf59f5b7bdbde2bc054197f1c3cd49532c518b27671cc534923e66dae3" },
		{ { 2054, 2080, 2080 },
		  "17ed3ad7381278e050c7770486df6f925e52c66164217e9b985913c4a3630618",
		  "61abae2c7cb66b1d0ddba23a41cc42425bd960b4eb6d145390f6cf09254acc9a" },
		{ { 2080, 2054, 2054 },
		  "c05c2d2f8bb700d895a3d37a3331bd1cb7ffc60ab382782989d26818e6c8033b",
		  "4933ea7f6714133f2d91072ea07e53d4e0ba6875ebfcee4f6b4d3f0cde7165f2" },
		{ { 2080, 2054, 2080 },
		  "78f0a204b72c60a4a41f979d265ea85a55fe448f245a07352ab4cf378654a44c",
		  "aca743bf788fdd51a3b80ffd1d94f8e2c7e1faeca7fb9c17a8fafc76d42ba02d" },
		{ { 2080, 2080, 2054 },
		  "1b8539392aa1777997f3013f15189f0aac6cb5e29fe5b113cf53fda0561ea0f0",
		  "d6c7a605236ad469be6d6aa3e514572f3a1ae0f23d0d669d40f6f4749bb29e95" },
		{ { 2080, 2080, 2080 },
		  "4dd97f983e8ccc64a345b9dbcfb943ae19b151b0d31b7eab346036380988e2e5",
		  "4e49fcd6697be2286ae731811d3f24503a8d27424cafe88a5bdf628c106da098" },
		{ { 2054, 2054, 2054, 2054 },
		  "3cbb59b313681d0ac0dddf38c718f61bbaaf5b7757ad8cf9546af82f226a99e1",
		  "50ab52c89c2582a80557bbf89f937dc0e0f84d67a721bb77cd9f13c80ccbca9a" },
		{ { 2054, 2054, 2054, 2080 },
		  "3ae12066bbed60970fd6007967fa4e8d178ab721f1dbde6d561d5c81aa0795ff",
		  "c2ea2a24e795091f1c3ec26e808bcef4622f3c704fed7db4c2410ac9481418c3" },
		{ { 2054, 2054, 2080, 2054 },
		  "ad61c2576981cfa3554817c3e83a65f8bad265001faead572b0d84b0b25c4efc",
		  "ed3a5cf7476977fd1d164b6ae2a0377a8dcb775f4a8e34f476a05b59c3407b36" },
		{ { 2054, 2080, 2054, 2054 },
		  "71cc114bfcc603b363a742df2d91d68a189d6b28b1576689fdd0650fe2231634",
		  "948d190eb417eb77a6bdc2f4e57b0557384cdb6b332b3804f7cd3270ab7a1c77" },
		{ { 2080, 2054, 2054, 2054 },
		  "6a0ca41fad224c3e6dd214dc1559221f4d99d174736935ecac89681336d28336",
		  "7707bd53f6e004e90000a10e33d93d728f06be9e7e78ef6d4e20e9531b1f6b21" },
	};
	unsigned int i, base = 10;
	struct ua_mkii_classic *p = chain->effect;

	if (count < 2 || count > ARRAY_SIZE(chain->effect))
		return false;
	for (i = 0; i < count; i++) {
		if (base >= req->n_private || rows[base].link != 8 + 2 * i)
			return false;
		p[i].id = ids[i];
		p[i].input = true;
		p[i].base = base;
		switch (ids[i]) {
		case 2054:
			base += 6;
			chain->sequence[i] = 17;
			break;
		case 2080:
			base += 3;
			chain->sequence[i] = 130;
			break;
		case 2190:
			base += 28;
			chain->sequence[i] = 64;
			break;
		default:
			return false;
		}
	}
	if (base != req->n_private || rows[1].link != 6)
		return false;
	chain->count = count;
	for (i = 0; i < ARRAY_SIZE(pins); i++) {
		if ((count < 4 && pins[i].ids[count]) ||
		    memcmp(ids, pins[i].ids, count * sizeof(*ids)))
			continue;
		p->record = true;
		p->pin = pins[i].rec;
		if (ua_classic_recipe(p, req, sha, rows, cmd))
			return true;
		p->record = false;
		p->pin = pins[i].mon;
		return ua_classic_recipe(p, req, sha, rows, cmd);
	}
	return false;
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
		  .pin = "e2cd0c51ece8644cb1db6c22d8c72cb1d19539bff6ed74cf16fbbae0bdf06b56", .first_sequence = 17 },
		{ .id = 2054, .input = true,
		  .pin = "670c28d0f4525a679a6bf14e51f7d91ed0e41b1c2d7246e41bfccbd3d50bf990", .first_sequence = 17 },
	};
	/* Classes 11 and 12 are live only. Both aligned pairs share the
	 * same recipe per effect. Check SYNCH separately. */
	static const struct ua_mkii_classic paired[] = {
		{ .id = 2181, .first_sequence = 23, .stereo = true,
		  .pin = "38bf012ad638dd4eebe9e7926ef607ccbccde08dfb68523d765011a9efea48e6" },
		{ .id = 2067, .first_sequence = 14, .stereo = true,
		  .pin = "c2f73802ab8bdc08aa7eace748122002f6fd344fcb1c600797a7503ccf84c620" },
	};
	/* Live mono 88RS. Pin Virtual and each ordinary Mic-strip tap separately.
	 * On 2190 the offline Power On setter consumes sequence 63. EQ
	 * Enable must republish that same wet mix in ua_neve_preset(). */
	static const struct ua_mkii_classic neve[] = {
		{ .id = 2080, .first_sequence = 130,
		  .pin = "c9f52549c0459221ac04c5b65db8f4053cfab209c83192dbeb9d45ae056ca603" },
		{ .id = 2190, .first_sequence = 64,
		  .pin = "edd147e08a1cf0c44f93ee78fefb0c57ec0fd645b3e11baaabe3fcf39c3fa0f8" },
		{ .id = 2080, .first_sequence = 130, .input = true, .record = true,
		  .pin = "15b3f68f04c6b35fc3f412bff0f4ad9724b26d6a710e04369262baf594ddd1bf" },
		{ .id = 2080, .first_sequence = 130, .input = true,
		  .pin = "a7b253c891f01e10a809eebbb0ca68ac11e918d4c14b06b26bde179492c7b986" },
		{ .id = 2190, .first_sequence = 64, .input = true, .record = true,
		  .pin = "7a10adc1206c467094cb592d3c89514ac168a1d18e8c085c27f7706bedd772c5" },
		{ .id = 2190, .first_sequence = 64, .input = true,
		  .pin = "713c84da7eded3156a87b19254189d214df1f72fe38cdcf011e58127b4223eb0" },
	};
	const struct ua_mkii_classic *p;
	unsigned int i;

	for (i = 0; i < ARRAY_SIZE(neve); i++)
		if (req->render_id == neve[i].id && neve[i].input == ((req->reserved[0] & 0xffff) < 2) &&
		    ua_classic_recipe(&neve[i], req, sha, rows, cmd))
			return &neve[i];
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
	/* Legacy dynamic offsets 5, 79 and 88 are never observations. */
	static const struct ua_classic_span neve_legacy[] = {
		{6,14,16}, {6,30,16}, {6,46,16}, {6,62,14}, {6,80,8}, {6,93,1}, {6,153,1},
	};
	static const struct ua_classic_span neve_init[] = {
		{6,135,1}, {6,171,3}, {6,176,5}, {6,192,12},
		{17,3,1}, {18,3,1}, {19,3,1}, {20,3,1}, {21,3,1}, {21,55,15}, {21,310,15},
		{22,3,3}, {22,7,16}, {22,23,8}, {22,34,2}, {22,39,1}, {22,43,1},
		{22,45,16}, {22,61,15}, {23,3,3}, {23,7,1}, {24,3,3}, {24,7,1},
		{25,3,3}, {25,7,1}, {26,3,3}, {26,7,10}, {29,3,1}, {30,3,3}, {30,7,10}, {33,3,1},
	};
	static const struct ua_classic_span neve[] = {
		{17,7,12}, {19,7,12}, {19,20,9}, {20,7,10}, {21,7,16}, {21,23,16}, {21,39,16}, {22,37,1},
	};
	static const struct ua_classic_span neve_live[] = {
		{21,7,1}, {21,134,4}, {21,138,16}, {21,154,10}, {21,164,16}, {21,180,10},
		{21,302,2}, {21,311,14}, {21,323,2}, {21,324,1},
		{22,0,1}, {22,21,10}, {22,45,6}, {22,53,1},
	};
	unsigned int i;

#define AT(r,w,n) (row == (r) && word == (w) && count == (n))
#define ALLOW(list) do { \
	for (i = 0; i < ARRAY_SIZE(list); i++) \
		if (AT(list[i].row, list[i].word, list[i].count)) \
			return true; \
} while (0)
	if (p->input) {
		/* The Mic strip occupies four more rows than the Virtual strip.
		 * Never map a Mic row onto an effect or allow live LN edits. */
		if ((row >= 2 && row < 10) || (live && p->id == 2054))
			return false;
		if (row >= 10)
			row -= 4;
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
		case 2080:
			ALLOW(neve_legacy);
			return AT(6,7,4) || AT(6,124,10) || AT(6,150,2) || AT(6,155,1) ||
			       AT(6,159,7) || AT(6,175,8);
		case 2190:
			ALLOW(neve);
			ALLOW(neve_init);
			return row == 21 && count == 16 && word >= 70 && word <= 294 && (word - 70) % 16 == 0;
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
	case 2080:
		ALLOW(neve_legacy);
		return AT(6,163,3) || AT(6,175,4) || AT(6,181,1) || AT(6,163,1) || AT(6,177,1) ||
		       AT(6,14,1) || AT(6,43,16) || AT(6,59,16) || AT(6,75,1);
	case 2190:
		ALLOW(neve);
		ALLOW(neve_live);
		if (row != 21)
			return false;
		if (count == 1)
			return word >= 304 && word <= 322;
		return count == 16 && ((word >= 55 && word <= 295 && (word - 55) % 16 == 0) ||
				       (word >= 22 && word <= 118 && (word - 22) % 16 == 0) ||
				       (word >= 190 && word <= 286 && (word - 190) % 16 == 0));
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
static bool ua_classic_batch_at(const u32 *cmd, unsigned int nw,
			     const struct ua_classic_span *spans, unsigned int n,
			     u32 limit, u32 next, unsigned int shift)
{
	unsigned int i, j, pos = 0;

	for (i = 0; i < n; i++) {
		u32 count = spans[i].count;
		bool marker = count == MARK || count == SECOND_MARK;
		u32 len = marker ? 4 : count + 3;

		if (len > nw - pos || cmd[pos] != (0x00140000 | len) ||
		    cmd[pos + 1] != (((spans[i].row + shift) << 24) | spans[i].word) || cmd[pos + 2])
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

static bool ua_classic_batch(const u32 *cmd, unsigned int nw,
			     const struct ua_classic_span *spans, unsigned int n,
			     u32 limit, u32 next)
{
	return ua_classic_batch_at(cmd, nw, spans, n, limit, next, 0);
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

/* EQ Enable also republishes unrelated strip settings. Hash their ordered
 * LE32 payloads from the verified factory preset, excluding markers, the
 * switch itself and the four variable Legacy EQ bands. Shape checked first. */
static bool ua_neve_preset(const u32 *cmd, unsigned int nw, bool legacy)
{
	const char *pin = legacy ?
		"908950ea15a828fd8e46588878c322970bdbf009714993f15d061606642f1b94" :
		"e6252fe5b9a3048830041a78d933b9538898333f644e0a608688458af89d5b7c";
	u32 fixed[38];
	unsigned int i, n = 0;
	u8 digest[32];
	char hex[65];

	for (i = 0; i < nw; i += cmd[i] & 0xffff) {
		u32 word = cmd[i + 1] & 0xffffff;
		u32 width = (cmd[i] & 0xffff) - 3;

		if (legacy ? (word == 14 || word == 75 || word == 79 || word == 88 ||
			      word == 20 || (word >= 43 && word <= 67)) : word != 8)
			continue;
		if (width > ARRAY_SIZE(fixed) - n)
			return false;
		memcpy(fixed + n, cmd + i + 3, width * sizeof(u32));
		n += width;
	}
	sha256((const u8 *)fixed, n * sizeof(u32), digest);
	*bin2hex(hex, digest, sizeof(digest)) = 0;
	return !strcmp(pin, hex);
}

/* Low/low-mid and high-mid/high are always published in pairs. Each
 * filter starts with a zero word. The owner checks the exact companion
 * bank against the last committed table before the next setter. */
static bool ua_neve_pair(const u32 *cmd, u32 next, bool high, unsigned int shift)
{
	static const struct ua_classic_span low[] = {
		{6,14,MARK}, {6,43,8}, {6,51,8}, {6,75,MARK},
	};
	static const struct ua_classic_span upper[] = {
		{6,14,MARK}, {6,59,8}, {6,67,8}, {6,75,MARK},
	};

	return !cmd[7] && !cmd[18] &&
	       ua_classic_batch_at(cmd, 30, high ? upper : low, ARRAY_SIZE(low),
				high ? 0x40a00000 : 0x40000000, next, shift);
}

static bool ua_neve_legacy_write(const u32 *cmd, unsigned int nw, u32 next, u32 *advance,
			      unsigned int shift)
{
	static const struct ua_classic_span filters[] = {
		{6,14,MARK}, {6,27,8}, {6,35,8}, {6,75,MARK},
	};
	static const struct ua_classic_span route[] = {
		{6,177,1}, {6,14,MARK}, {6,22,1}, {6,75,MARK}, {6,93,1},
		{6,79,SECOND_MARK}, {6,80,1}, {6,84,1}, {6,85,1}, {6,86,1},
		{6,87,1}, {6,81,1}, {6,82,1}, {6,83,1}, {6,88,SECOND_MARK},
	};
	static const struct ua_classic_span output[] = {
		{6,163,1}, {6,14,MARK}, {6,23,1}, {6,24,1}, {6,25,1}, {6,17,1}, {6,18,1},
		{6,21,1}, {6,26,1}, {6,19,1}, {6,16,1}, {6,15,1}, {6,20,1}, {6,75,MARK},
	};

	if (nw == 30)
		return ua_neve_pair(cmd, next, false, shift) || ua_neve_pair(cmd, next, true, shift);
	/* Six consecutive sequence tags, with two more reserved per tag. */
	*advance = 18;
	return nw == 206 && (cmd[201] == 0 || cmd[201] == ONE) &&
	       ua_classic_batch_at(cmd, 30, filters, ARRAY_SIZE(filters), ONE, next, shift) &&
	       ua_neve_pair(cmd + 30, next + 1, false, shift) &&
	       ua_neve_pair(cmd + 60, next + 2, true, shift) &&
	       ua_classic_batch_at(cmd + 90, 60, route, ARRAY_SIZE(route), 0x41000000, next + 3, shift) &&
	       ua_classic_batch_at(cmd + 150, 56, output, ARRAY_SIZE(output), 0x42000000, next + 5, shift) &&
	       ua_neve_preset(cmd, nw, true);
}

/* The two outer bands interleave scalar writes after four coefficient
 * vectors. Bound each section separately. The large HF scalar magnitudes
 * at 313 and 321 must never be accepted in the normalized vectors. */
static bool ua_neve_outer(const u32 *cmd, bool high)
{
	static const u32 bounds[][14] = {
		{0x45000000, 0x49800000, ONE, ONE, 0x45800000, 0x45800000, 0x46200000,
		 0x41200000, 0x49200000, 0x47000000, 0x48000000, 0x49000000, 0x49200000, 0x47000000},
		{0x48000000, 0x49800000, ONE, ONE, 0x45800000, 0x45800000, 0x46200000,
		 0x40a00000, 0x4c800000, 0x47000000, 0, 0x49200000, 0x4c800000, 0x47000000},
	};
	unsigned int i, j, pos = 4;

	/* Called only after ua_classic_batch verifies the entire shape. */
	for (i = 0; i < ARRAY_SIZE(bounds[0]); i++) {
		u32 len = cmd[pos] & 0xffff;

		for (j = 3; j < len; j++)
			if ((cmd[pos + j] & 0x7fffffff) > bounds[high][i])
				return false;
		pos += len;
	}
	return true;
}

#define NEVE_BATCH(list,limit) ua_classic_batch_at(cmd, nw, list, ARRAY_SIZE(list), limit, next, shift)
static bool ua_neve_write(const u32 *cmd, unsigned int nw, u32 next, u32 *advance,
			      unsigned int shift)
{
	static const struct ua_classic_span enable[] = {
		{22,0,1}, {17,7,MARK}, {17,8,10}, {17,18,MARK},
		{20,7,SECOND_MARK}, {20,8,8}, {20,16,SECOND_MARK},
	};
	static const struct ua_classic_span lmf[] = { {21,7,MARK}, {21,138,26}, {21,324,MARK} };
	static const struct ua_classic_span hmf[] = { {21,7,MARK}, {21,164,26}, {21,324,MARK} };
	static const struct ua_classic_span lf[] = {
		{21,7,MARK}, {21,22,33}, {21,55,33}, {21,88,33}, {21,121,17},
		{21,304,1}, {21,306,1}, {21,308,1}, {21,310,1}, {21,312,1},
		{21,314,1}, {21,316,1}, {21,318,1}, {21,320,1}, {21,322,1}, {21,324,MARK},
	};
	static const struct ua_classic_span hf[] = {
		{21,7,MARK}, {21,190,33}, {21,223,33}, {21,256,33}, {21,289,15},
		{21,305,1}, {21,307,1}, {21,309,1}, {21,311,1}, {21,313,1},
		{21,315,1}, {21,317,1}, {21,319,1}, {21,321,1}, {21,323,1}, {21,324,MARK},
	};

	switch (nw) {
	case 44:
		*advance = 6;
		return (cmd[3] == 32 || cmd[3] == 33) && NEVE_BATCH(enable, 0x41800000) &&
		       ua_neve_preset(cmd, nw, false);
	case 37:
		return NEVE_BATCH(lmf, 0x44800000) || NEVE_BATCH(hmf, 0x44800000);
	case 176:
		return NEVE_BATCH(lf, 0x49800000) && ua_neve_outer(cmd, false);
	case 174:
		return NEVE_BATCH(hf, 0x4c800000) && ua_neve_outer(cmd, true);
	}
	return false;
}
#undef NEVE_BATCH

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
	case 2080:
		return ua_neve_legacy_write(cmd, nw, next, advance, p->base ? p->base - 6 : p->input ? 4 : 0);
	case 2190:
		return ua_neve_write(cmd, nw, next, advance, p->base ? p->base - 6 : p->input ? 4 : 0);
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
