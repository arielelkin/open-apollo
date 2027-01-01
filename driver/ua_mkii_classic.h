/* SPDX-License-Identifier: GPL-2.0-only */
/* Included by ua_plugin_instance.c. Developer validation only, native
 * 48 kHz inserts. Virtual class codes are in vst3/classics.json.
 * A family authorization never selects a particular implementation. */
#ifdef UA_BX20_DIAGNOSTIC
#include "ua_mkii_bx20.h"
#else
#define UA_BX20_MATRIX 23u
#endif

#ifdef UA_PRECISION_DIAGNOSTIC
#include "ua_mkii_precision.h"
#endif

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

/* Each pair pins the entire single-title Mic CREATE in REC and MON order.
 * Serial CREATEs must decompose into these exact same singletons. */
static const struct ua_mkii_classic ua_mkii_inputs[] = {
	{ .id = 2054, .input = true, .record = true,
	  .pin = "e2cd0c51ece8644cb1db6c22d8c72cb1d19539bff6ed74cf16fbbae0bdf06b56", .first_sequence = 17 },
	{ .id = 2054, .input = true,
	  .pin = "670c28d0f4525a679a6bf14e51f7d91ed0e41b1c2d7246e41bfccbd3d50bf990", .first_sequence = 17 },
	{ .id = 2080, .first_sequence = 130, .input = true, .record = true,
	  .pin = "15b3f68f04c6b35fc3f412bff0f4ad9724b26d6a710e04369262baf594ddd1bf" },
	{ .id = 2080, .first_sequence = 130, .input = true,
	  .pin = "a7b253c891f01e10a809eebbb0ca68ac11e918d4c14b06b26bde179492c7b986" },
	{ .id = 2190, .first_sequence = 64, .input = true, .record = true,
	  .pin = "7a10adc1206c467094cb592d3c89514ac168a1d18e8c085c27f7706bedd772c5" },
	{ .id = 2190, .first_sequence = 64, .input = true,
	  .pin = "713c84da7eded3156a87b19254189d214df1f72fe38cdcf011e58127b4223eb0" },
	{ .id = 2130, .first_sequence = 1, .input = true, .record = true,
	  .pin = "03f0ffa1f3028c778314a7da5b25131b3afe89d9d0284cccd6a8227a0c986626", .peak_tag = 0x5f3d6db0 },
	{ .id = 2130, .first_sequence = 1, .input = true,
	  .pin = "085386b88cf5a80e1bf5768323051dc855973fb9575a296e7c5b28f59c506e9b", .peak_tag = 0x5f3d6db0 },
	{ .id = 2153, .first_sequence = 1, .input = true, .record = true,
	  .pin = "224209fd15c1993d3252539c00f9aacf2a7ba9909571c731719a523113391a9f" },
	{ .id = 2153, .first_sequence = 1, .input = true,
	  .pin = "5f87f264d844ff092ddc7cd2f02d9a5fabc84b2f6d6188380040f232fc20394e" },
	{ .id = 2067, .first_sequence = 14, .input = true, .record = true,
	  .pin = "960195102f47800c6b6d5425576263279606647946076f83a253c924f78925d3" },
	{ .id = 2067, .first_sequence = 14, .input = true,
	  .pin = "a86e39e8454c48e07c94cf2ee6aea24141a9ba4647eb10308f43ac06dcc7ab10" },
	{ .id = 2130, .first_sequence = 1, .input = true, .record = true,
	  .pin = "ad15623ffe1efaef96892ce3f6360d37020f8fe419537f7c171406d5171363db", .peak_tag = 0x5f935550 },
	{ .id = 2130, .first_sequence = 1, .input = true,
	  .pin = "129829016828bd507956b5d9d45b2d6b4c196b9be31a0032d0ee4d86b19ad307", .peak_tag = 0x5f935550 },
	{ .id = 2130, .first_sequence = 1, .input = true, .record = true,
	  .pin = "86f52cb7f088e5f46bd51c8ede7fedd7ebe4aef538db7a103597f1a00938faf9", .peak_tag = 0x63a46f37, .la2 = true },
	{ .id = 2130, .first_sequence = 1, .input = true,
	  .pin = "09059a380d21f63088c11ce244757f2392c2bcf3ba627d0fbcad1c30f159b97f", .peak_tag = 0x63a46f37, .la2 = true },
	{ .id = 2075, .first_sequence = 8, .input = true, .record = true,
	  .pin = "046fe0fabec90f1a131f469ed60af24f7aa0c52a4aaf9f4fb2133eb3ff443816" },
	{ .id = 2075, .first_sequence = 8, .input = true,
	  .pin = "f7e0dfd9eb8ce5372d4658f588aa20f1e8ad0ea64398d533fa94e06ae68b962c" },
	{ .id = 2070, .first_sequence = 14, .input = true, .record = true,
	  .pin = "baaed40c73494ec8192de7112788d74df5dd789342ead4b5db2823ea123ba8c1" },
	{ .id = 2070, .first_sequence = 14, .input = true,
	  .pin = "a5233dc741ae04e3390fbd23236f5c82d6e59b2357284d4ca6ff40b80002eb96" },
	{ .id = 2120, .first_sequence = 12, .input = true, .record = true,
	  .pin = "8f2320b3a170bb63762f4af77734a0cc98bbb6f76225713f84cdb97cef94687f" },
	{ .id = 2120, .first_sequence = 12, .input = true,
	  .pin = "3fc27feaa5b8fdea6b0350cb7bf84ac1f50ab22723545d83642212965424ccc6" },
	{ .id = 2120, .first_sequence = 12, .input = true, .record = true,
	  .pin = "af09e6398c4d2bda3f684568d17a1881346d85b0e7850bf5f77eff89a9fe5786" },
	{ .id = 2120, .first_sequence = 12, .input = true,
	  .pin = "e2842a0d2717e981e2c9a3a1c1021fb1ddceb7232e36699d54ea308c81d2a652" },
	{ .id = 2077, .first_sequence = 24, .input = true, .record = true,
	  .pin = "8a1ffe1cc77de65d08383663a728f63b6e0b308fa2a1e3c7cc76f3c62aa668f4" },
	{ .id = 2077, .first_sequence = 24, .input = true,
	  .pin = "b9e0313b75acba735c13543fc1f39d47af750c36af49203f794a3f08ab16e64d" },
	{ .id = 2076, .first_sequence = 42, .input = true, .record = true,
	  .pin = "1415c203820c3a5e26b2ff1d6672d4661170b38e33b3f9ec4ad2e29409e0b8a8" },
	{ .id = 2076, .first_sequence = 42, .input = true,
	  .pin = "968192b29171861c821f3b0a65f6cdde5123c34634c369dafa56905caa896965" },
	{ .id = 2122, .first_sequence = 68, .input = true, .record = true,
	  .pin = "fffc75bafaeaa4f77463e0ec549425fc3acd6dcf0bf43df008b014b1466bd0e9" },
	{ .id = 2122, .first_sequence = 68, .input = true,
	  .pin = "f42d197e0d2d7b4faf7bd34d8a9b917dfc225d14bdb9c516b2c79093d1ded24c" },
	{ .id = 2121, .first_sequence = 2, .input = true, .record = true,
	  .pin = "2924cb0392df03686fa07da05d36843d24fb421137569e440bf5d53d8c952075" },
	{ .id = 2121, .first_sequence = 2, .input = true,
	  .pin = "5c9bd5b41615c624f20afd7eb74890002f5c2dc745320983f1cd53f53a5b50cb" },
	{ .id = 2204, .first_sequence = 2, .input = true, .record = true,
	  .pin = "8e482dc812db72ffb0e41c63811acd8696229609390c0737d70cda2cb490bb9c" },
	{ .id = 2204, .first_sequence = 2, .input = true,
	  .pin = "c9379affb72a9fd0e1709e20e9e4562d7064edad2d1741191c79b94c342c1b75" },
	{ .id = 2169, .first_sequence = 6, .input = true, .record = true,
	  .pin = "f075ce72a9f671a2951c798663c115246e05f7ea5998792a05715ffbaf8d9320" },
	{ .id = 2169, .first_sequence = 6, .input = true,
	  .pin = "eeae046f2e5c0e993387503c3711ff3220477ac7ffacf679f50ef0f5f950826f" },
	{ .id = 2226, .first_sequence = 1, .input = true, .record = true,
	  .pin = "cbb662551fbc62e8762e34888f322c0c5b182d6e1a92f154370a13a2f2550722" },
	{ .id = 2226, .first_sequence = 1, .input = true,
	  .pin = "fec4d97cf14937ccbac8a86ad690db64cef9646317b50c3f5dedc8d0273c7a1c" },
	{ .id = 2222, .first_sequence = 1, .input = true, .record = true,
	  .pin = "32cbad7916e8737c09b5bb33a2d9cc6e093f4197c1321cae48bc2736653ccdb8" },
	{ .id = 2222, .first_sequence = 1, .input = true,
	  .pin = "fbe38804daf5eb018774f9ba9401e5ed79b53cc01b52a854fd016a393deeabaa" },
	{ .id = 2091, .first_sequence = 21, .input = true, .record = true,
	  .pin = "b375e2507d25a381fcba616b6a7a5c7090472480125519d3d1023528755b816c", .moog_se = true },
	{ .id = 2091, .first_sequence = 21, .input = true,
	  .pin = "cc748827cea35e6a889a911e03ce1fb16e17fae070534913d2fffcbeca749b06", .moog_se = true },
	{ .id = 2091, .first_sequence = 21, .input = true, .record = true,
	  .pin = "e5d694966f55b869bd36c6149731d3cf8ad289c36009facd2aaaf1c7a8c4df8d" },
	{ .id = 2091, .first_sequence = 21, .input = true,
	  .pin = "c8c306c9d0a602e872174a6f5bc1b8bd40d18ae2214e90316a8aa1a84a4f7196" },
#ifdef UA_PRECISION_DIAGNOSTIC
	{ .id = 2062, .first_sequence = 112, .input = true, .record = true,
	  .pin = "8c97197824eaf1a053a60d99ef45073b4fca98e99c184f7ea91ad1ba9d434273" },
	{ .id = 2062, .first_sequence = 112, .input = true,
	  .pin = "34194766079be854eb6261e3fb320581edc366d3813c7b000cf909c13c16e456" },
	{ .id = 2063, .first_sequence = 32, .input = true, .record = true,
	  .pin = "8ba07eba93a0de065a75ef9ba3bd8cc0d829281cb062e32bb230c44b3cf17477" },
	{ .id = 2063, .first_sequence = 32, .input = true,
	  .pin = "2e68bbe458ce11ec184b724bd9eb960e80f757c8490e628dbeffd7c178acdc6a" },
	{ .id = 2063, .first_sequence = 26, .input = true, .record = true,
	  .pin = "f36faa8cacdc091a73edfb2934a128a154a90faad00ffefe657290d076e55556" },
	{ .id = 2063, .first_sequence = 26, .input = true,
	  .pin = "de630d9d017e9bf8714f4416b3042caaad43b7fe364d7afb39da74b393788350" },
	{ .id = 2061, .first_sequence = 20, .input = true, .record = true,
	  .pin = "9ef3b8978fc88ab5f1b1a1cda2f3e8f2875f46932bbae09c9d2d6648f28cc257" },
	{ .id = 2061, .first_sequence = 20, .input = true,
	  .pin = "2e007cc60d1bcb2c08d31a6815b40cbd1ac88cb8326835dc8072b63a1788155d" },
#endif
};

/* Counts and module identities from the same checked transcripts. A label
 * represents a distinct module hash in first-use order across this table.
 * It selects a position in the deduplicated chain, never a module by itself.
 * The reconstructed recipe pin always checks all 32 bytes of every hash. */
struct ua_mkii_member {
	u16 words, scratch1, scratch2;
	u8 rows, latency, labels[14];
};

static const struct ua_mkii_member ua_mkii_members[] = {
	{ 217, 448, 192, 6, 0, { 1, 2, 3 } }, /* 1176 */
	{ 253, 528, 384, 3, 0, { 4, 5, 6, 7, 2, 8, 9, 10 } }, /* neve88legacy */
	{ 639, 2048, 512, 28, 55, { 11, 6, 12, 13, 14, 2, 15, 5, 16, 7, 8, 17, 18, 19 } }, /* neve88 */
	{ 448, 1130, 192, 8, 56, { 20, 6, 12, 13, 14, 2, 21, 22, 19, 23 } }, /* gray */
	{ 523, 448, 192, 10, 0, { 24 } }, /* maag */
	{ 114, 1096, 192, 9, 31, { 25, 26, 27, 12, 28, 2, 14 } }, /* eqp */
	{ 448, 1130, 192, 8, 56, { 20, 6, 12, 13, 14, 2, 21, 22, 19, 29 } }, /* silver */
	{ 448, 1130, 192, 8, 56, { 20, 6, 12, 13, 14, 2, 21, 22, 19, 30 } }, /* la2 */
	{ 258, 448, 192, 5, 0, { 31, 32, 2 } }, /* la2a */
	{ 114, 448, 192, 4, 0, { 33, 34, 35, 8, 36, 2, 37 } }, /* 1176se */
	{ 448, 960, 192, 8, 55, { 38, 12, 13, 6, 5, 2, 34, 14, 19, 39, 40 } }, /* reva */
	{ 448, 960, 192, 8, 55, { 38, 12, 13, 6, 5, 2, 34, 14, 19, 39, 41 } }, /* ae */
	{ 136, 1096, 192, 9, 31, { 42, 43, 27, 12, 28, 2, 14 } }, /* helios */
	{ 168, 1096, 192, 9, 31, { 44, 45, 27, 12, 28, 2, 14 } }, /* pultecpro */
	{ 546, 448, 320, 16, 55, { 46, 6, 12, 13, 2, 21, 15, 16, 47, 19 } }, /* ua610b */
	{ 104, 448, 192, 4, 0, { 48 } }, /* inflator */
	{ 158, 448, 192, 4, 22, { 49 } }, /* envolution */
	{ 194, 1024, 256, 14, 44, { 50, 51 } }, /* raw */
	{ 887, 1276, 192, 10, 0, { 52 } }, /* subsynth */
	{ 483, 1792, 1024, 10, 55, { 53, 54, 55, 56, 12, 13, 2, 57, 19, 21 } }, /* moogxl */
	{ 164, 640, 336, 7, 0, { 58, 59, 56, 16, 57, 2, 60 } }, /* moogse */
	{ 236, 2176, 336, 11, 55, { 58, 61, 56, 16, 57, 2, 55, 12, 13, 60, 19 } }, /* moog */
#ifdef UA_PRECISION_DIAGNOSTIC
	{ 189, 1608, 448, 1, 0, { 57, 63, 36, 35, 2, 8, 34, 64, 65, 6 } }, /* Channel Strip */
	{ 111, 1736, 576, 3, 0, { 57, 66, 67, 68, 6, 2, 69 } }, /* Delay Mod */
	{ 111, 1736, 576, 3, 0, { 57, 66, 67, 68, 6, 2, 69 } }, /* Delay Mod L */
	{ 422, 448, 320, 24, 0, { 57, 70, 71, 72, 16, 69, 67 } }, /* Reflection Engine */
#endif
};

static const struct ua_mkii_member *ua_mkii_member(u32 id, unsigned int rows)
{
	unsigned int i;

	for (i = 0; i < ARRAY_SIZE(ua_mkii_members); i++)
		if (ua_mkii_inputs[2 * i].id == id && (!rows || ua_mkii_members[i].rows == rows))
			return &ua_mkii_members[i];
	return NULL;
}

struct ua_mkii_chain {
	unsigned int count;
	struct ua_mkii_classic effect[4];
	u32 sequence[4], raw_output[4];
};

/* Disposable, kernel-only workspace. Never modify the submitted recipe. */
#define UA_MIC_MODULES 5
struct ua_mkii_single {
	struct ua_memspec_row rows[38];
	u32 cmd[UA_PLUGIN_CMD_WORDS_MAX];
	/* Module labels span the catalog, independently of the per-CREATE cap. */
	u8 index[256], candidate[256];
	u8 sha[UA_MIC_MODULES + 14][32];
};

static bool ua_mkii_input_chain(struct ua_mkii_chain *chain,
				const struct ua_plugin_instance *req, const u8 (*sha)[32],
				const struct ua_memspec_row *rows, const u32 *cmd,
				const u32 *ids, unsigned int count)
{
	static const u32 masks[] = { 0, 0xa4, 0x2a4, 0xaa4, 0x2aa4 };
	struct ua_mkii_single *one;
	struct ua_plugin_instance single = {};
	unsigned int i, j, k, base = 10, extra = count - 1, modules = UA_MIC_MODULES;
	unsigned int words = req->reserved[1], start, scratch1 = 0, scratch2 = 0;
	int delay = 200;
	u32 initial_delay = 0;
	bool original = true, modern = false;
	bool record, ok = false;

	if (count < 2 || count > ARRAY_SIZE(chain->effect) || req->n_private < base ||
	    req->n_resources < modules || words < 83 + extra ||
	    rows[0].dwords != 10 + 2 * extra || cmd[0] != 0x14000a + extra ||
	    cmd[2] != masks[count] || cmd[7] != count + 1 ||
	    memcmp(cmd + 9, ids, count * sizeof(*ids)))
		return false;
#ifdef UA_PRECISION_DIAGNOSTIC
	/* Collection diagnostics are singletons. Never derive permission
	 * for a multi-title chain from a collection authorization. */
	for (i = 0; i < count; i++)
		if (ua_precision_id(ids[i]))
			return false;
#endif
	record = cmd[words - 1] == 4;
	start = record ? 79 : 83;
	one = kzalloc(sizeof(*one), GFP_KERNEL);
	if (!one)
		return false;
	memcpy(one->sha, sha, modules * sizeof(*sha));
	memcpy(one->rows, rows, base * sizeof(*rows));
	one->rows[0].dwords = 10;
	memcpy(one->cmd, cmd, 9 * sizeof(*cmd));
	one->cmd[0] = 0x14000a;
	one->cmd[2] = masks[1];
	one->cmd[7] = 2;
	memcpy(one->cmd + 10, cmd + 10 + extra, (start - 10) * sizeof(*cmd));
	for (i = 0; i < count; i++) {
		const struct ua_mkii_member *m;
		const struct ua_mkii_classic *p;
		u32 shift = (base - 10) << 24;
		unsigned int n, end = base + 1;

		/* Moog and Moog SE share 2091 but have different row counts,
		 * initializer lengths and delays. The next directory link delimits
		 * this effect. Still require the exact reconstructed recipe below. */
		while (end < req->n_private && rows[end].link != 10 + 2 * i)
			end++;
		m = ua_mkii_member(ids[i], end - base);
		if (!m || 10u + m->rows > ARRAY_SIZE(one->rows) ||
		    83u + m->words > ARRAY_SIZE(one->cmd) ||
		    base + m->rows > req->n_private || rows[base].link != 8 + 2 * i ||
		    start + extra + m->words > words)
			goto out;
		if (!i)
			initial_delay = 200 - m->latency;
		original &= ids[i] == 2054 || ids[i] == 2080 || ids[i] == 2190;
		modern |= ids[i] == 2190;
		delay -= record ? m->latency : 0;
		scratch1 = max(scratch1, (unsigned int)m->scratch1);
		scratch2 = max(scratch2, (unsigned int)m->scratch2);
		memcpy(one->rows + 10, rows + base, m->rows * sizeof(*rows));
		one->rows[10].link = 8;
		for (j = 11; j < 10u + m->rows; j++)
			one->rows[j].link -= shift;
		single.render_id = one->cmd[9] = ids[i];
		single.n_private = 10 + m->rows;
		single.reserved[1] = (record ? 79 : 83) + m->words;
		single.reserved[4] = m->scratch1 | ((u32)m->scratch2 << 16);
		/* The only delay fields changed by serial composition are
		 * the final Mic delay override and final active geometry. */
		one->cmd[70] = 200 - m->latency;
		one->cmd[78] = 200 - (record ? m->latency : 0);
		n = single.reserved[1];
		memcpy(one->cmd + n - m->words, cmd + start + extra, m->words * sizeof(*cmd));
		for (j = n - m->words; j < n; ) {
			unsigned int len = one->cmd[j] & 0xffff;

			if (len < 4 || len > n - j)
				goto out;
			one->cmd[j + 1] -= shift;
			j += len;
		}
		if (one->cmd[n - 1] != (record && i == count - 1 ? 4 : 0))
			goto out;
		one->cmd[n - 1] = record ? 4 : 0;
		/* Only the full digest selects a variant of the same geometry. */
		for (k = 0; k < ARRAY_SIZE(ua_mkii_members); k++) {
			unsigned int used = modules;

			p = &ua_mkii_inputs[2 * k + !record];
			if (p->id != ids[i] || ua_mkii_members[k].rows != m->rows)
				continue;
			memcpy(one->candidate, one->index, sizeof(one->candidate));
			m = &ua_mkii_members[k];
			for (j = 0; j < ARRAY_SIZE(m->labels) && m->labels[j]; j++) {
				u8 *at = &one->candidate[m->labels[j]];

				if (!*at)
					*at = used++;
				if (*at >= req->n_resources)
					break;
				memcpy(one->sha[UA_MIC_MODULES + j], sha[*at], sizeof(*sha));
			}
			single.n_resources = UA_MIC_MODULES + j;
			if (used <= req->n_resources &&
			    ua_classic_recipe(p, &single, one->sha, one->rows, one->cmd)) {
				modules = used;
				memcpy(one->index, one->candidate, sizeof(one->index));
				break;
			}
		}
		if (k == ARRAY_SIZE(ua_mkii_members))
			goto out;
		chain->effect[i] = *p;
		chain->effect[i].base = base;
		chain->sequence[i] = p->first_sequence;
		if (p->id == 2169)
			chain->raw_output[i] = 14;
		base += m->rows;
		start += m->words;
	}
	/* Older 88RS chains always take the 2190 initializer. */
	if (original && modern)
		initial_delay = 145;
	if (base != req->n_private || modules != req->n_resources || start + extra != words ||
	    req->reserved[4] != (scratch1 | (scratch2 << 16)) || req->reserved[5] ||
	    delay < 0 || cmd[70 + extra] != initial_delay || cmd[78 + extra] != (u32)delay)
		goto out;
	chain->count = count;
	ok = true;
out:
	kfree(one);
	return ok;
}
#undef UA_MIC_MODULES

/* A live CREATE carries no class selector. Different products sharing a
 * board ID must still match one complete, pinned implementation. */
#ifdef UA_REVE_DIAGNOSTIC
/* One mono Virtual 1 load. Never available through fixed mkii_classic=8.
 * Board authorization covers all three UA 1176 collection members. */
static const struct ua_mkii_classic ua_reve = {
	.id = 2120, .first_sequence = 12,
	.pin = "aa52c0b5777c7275c22ec068569910443abf00cb4d098aee8cde41684be6edb1",
};
#ifdef UA_REVE_INPUT_DIAGNOSTIC
/* Same eight rows and latency as Rev A, but two more initializer words.
 * These singleton pins deliberately stay outside the chain decoder. */
static const struct ua_mkii_classic ua_reve_rec = {
	.id = 2120, .first_sequence = 12, .input = true, .record = true,
	.pin = "7fd5217c429b57555e481b1d759a63888a7252271a802cddef626d7efa2097e1",
};
static const struct ua_mkii_classic ua_reve_mon = {
	.id = 2120, .first_sequence = 12, .input = true,
	.pin = "0253b18cd7fa4f6aef3e27f6000686d96efc5b0aed75b7e36149c320801ca0d7",
};
#endif

static bool ua_is_reve(const struct ua_mkii_classic *p)
{
#ifdef UA_REVE_INPUT_DIAGNOSTIC
	if (p == &ua_reve_rec || p == &ua_reve_mon)
		return true;
#endif
	return p == &ua_reve;
}
#endif

static const struct ua_mkii_classic *ua_mkii_live_recipe(
	const struct ua_plugin_instance *req, const u8 (*sha)[32],
	const struct ua_memspec_row *rows, const u32 *cmd, bool four_lane)
{
	static const struct ua_mkii_classic ln = {
		.id = 2054, .pin = "1ddd004850257c1eb4cd10f3b6fbebf14071e462a5016dcc4f5cb7f0f97ad7f5"
	};
	/* Paired titles are live only. Both aligned pairs share the
	 * same recipe per effect. Check SYNCH separately. */
	static const struct ua_mkii_classic paired[] = {
#ifdef UA_PRECISION_DIAGNOSTIC
		{ .id = 2062, .first_sequence = 112, .stereo = true,
		  .pin = "bc21fc980f2988f6d7ab66e29fd6c4a8a540721145c9226ff1e68065c56576c3" },
		{ .id = 2063, .first_sequence = 32, .stereo = true,
		  .pin = "8b018f5d26ab13633f09e6cc69abd02d8734f02042e433da72e8d20e5ab4fa0e" },
		{ .id = 2063, .first_sequence = 26, .stereo = true,
		  .pin = "d91fc09148ff5667891c6c68f7335add3dc1d6424272b777ef0af097f919fc38" },
		{ .id = 2061, .first_sequence = 20, .stereo = true,
		  .pin = "94054d7e5d8289263b730a612469dc81c4c444a793e97865ab2b7b62a7110e38" },
#endif
		{ .id = 2248, .first_sequence = 1, .stereo = true,
		  .pin = "43924f243c609eac3060a3ede2c22ec6ba29c821ef43dc830a127656876a15ee" },
		{ .id = 2181, .first_sequence = UA_BX20_MATRIX, .stereo = true,
		  .pin = "38bf012ad638dd4eebe9e7926ef607ccbccde08dfb68523d765011a9efea48e6" },
		{ .id = 2067, .first_sequence = 14, .stereo = true,
		  .pin = "c2f73802ab8bdc08aa7eace748122002f6fd344fcb1c600797a7503ccf84c620" },
		{ .id = 2130, .first_sequence = 1, .stereo = true,
		  .pin = "600a3f9d64abd5c439edf204b844bf1561a2049265dca8398a8ef72705d04c61",
		  .peak_tag = 0x5f3d6db0 }, /* LA-2A Gray */
		{ .id = 2130, .first_sequence = 1, .stereo = true,
		  .pin = "40c5ab4be7f06f1dc0bffba1ad026cbf417b77a7ab26bdfba169ead46bff2754",
		  .peak_tag = 0x5f935550 }, /* LA-2A Silver */
		{ .id = 2130, .first_sequence = 1, .stereo = true,
		  .pin = "395ad9e24aa811bca34e5d3f8a691cbb9e58bb67e4e6ac1938e429d14558b195",
		  .peak_tag = 0x63a46f37, .la2 = true }, /* LA-2 */
		{ .id = 2075, .first_sequence = 8, .stereo = true,
		  .pin = "af12dd1577e110dd7daa281ffec23db524bcf582fbe5d2d21ca4dce2074a8240" }, /* LA-2A Legacy */
		{ .id = 2054, .first_sequence = 17, .stereo = true,
		  .pin = "e54b169e0315f7fc95b19033aef2d531d61a8d75855b8b479e2e8172d772a4e1" }, /* LN */
		{ .id = 2070, .first_sequence = 14, .stereo = true,
		  .pin = "c2dbe675f4d08ab1ad1208ebaa0ddfd61a6ea79be74d907c5afa75efac1405f9" }, /* SE */
		{ .id = 2120, .first_sequence = 12, .stereo = true,
		  .pin = "85ede225bc1c8601af37ae1f9b0db955e36a76eec35c52df3eaa4b895f6cf67a" }, /* Rev A */
		{ .id = 2120, .first_sequence = 12, .stereo = true,
		  .pin = "a7191d94856558a641b41182d16381e16465c0108595d2109b87af73aa397ac4" }, /* AE */
		{ .id = 2080, .first_sequence = 130, .stereo = true,
		  .pin = "ce0ceee581138cd2783ed1ab6fa82651d88116de42c497e3c13b9fbfdb05f44d" },
		{ .id = 2121, .first_sequence = 2, .stereo = true,
		  .pin = "312c2f34f2604163f8f458fad8d915fb0c866aa40da28c9196925cd6de78601e" }, /* Inflator */
		{ .id = 2204, .first_sequence = 2, .stereo = true,
		  .pin = "6ff0d2d3f93f0ac9bff320c4b78f798ee4983b6b2f5d032f532d8f79db1a02aa" }, /* Envolution */
		{ .id = 2153, .first_sequence = 1, .stereo = true,
		  .pin = "fe29e65e619755fee79ff320458e8149debc3985f7e67ff64a35b63c2f3c440b" }, /* Maag EQ4 */
		{ .id = 2076, .first_sequence = 42, .stereo = true,
		  .pin = "c4bb4e1d19bde883617a7995c3716a20321dd74326b1393973415970984b4c5f" },
		{ .id = 2077, .first_sequence = 24, .stereo = true,
		  .pin = "95a6cd5165d0ef8deea3821ea44ddeca86e790177df6c038d9b5ac1edad152fa" },
		{ .id = 2066, .first_sequence = 397, .stereo = true,
		  .pin = "06da0805789e263a83d3edfa6904627fdb56157e37560d0d29a7840a14c8c07e" },
		{ .id = 2064, .first_sequence = 28, .stereo = true,
		  .pin = "37d9ca62e73dd8b648a969b80d09e2ea0bc313d80c88b69c1086cfdf1776b9f9" },
		{ .id = 2169, .first_sequence = 6, .stereo = true,
		  .pin = "85306b28ee3f8d89eaa81e852bfd247a18de7cf36780d468256c386d520adfa7" },
		{ .id = 2122, .first_sequence = 68, .stereo = true,
		  .pin = "e4567dbb105c4e2e1cb96695eae80eebe626192ac4684baa44f9529476bf1608" },
		{ .id = 2226, .first_sequence = 1, .stereo = true,
		  .pin = "9454b3c688d527940e6d6717fb4e520f968f03575153cb46a7fa3f4b9837ba38" },
		/* Both 2091 variants initialize Stereo in CREATE. The first
		 * editable bank starts at 25. SE has a separate delay. */
		{ .id = 2091, .first_sequence = 25, .stereo = true,
		  .pin = "81c41dd572c0548a36a8a4790f3ca4813d25797f91c514eb2ba81561fd3cefff" },
		{ .id = 2091, .first_sequence = 25, .moog_se = true, .stereo = true,
		  .pin = "701cabac540b2535bed402bb7c8b4c6533e3d91e1ef4be76ed643f58debbf33d" },
		{ .id = 2222, .first_sequence = 1, .stereo = true,
		  .pin = "c6bee5156772826532b9356c26df648c84f13fb3e340c3ac4d9ed4f521ecf62e" },
		{ .id = 2190, .first_sequence = 64, .stereo = true,
		  .pin = "513b6c0f96031f9e83c79eef55ef35e393e51ec491f3a56069ab454640c94550" },
	};
	/* Four-lane mono. Pin Virtual and ordinary Mic-strip taps separately.
	 * On 2190 the offline Power On setter consumes sequence 63. EQ
	 * Enable must republish that same wet mix in ua_neve_preset(). */
	static const struct ua_mkii_classic mono[] = {
#ifdef UA_PRECISION_DIAGNOSTIC
		{ .id = 2062, .first_sequence = 112,
		  .pin = "6579c1cc870a71f787c61c9700e55bc8c153c3d8c2e5fc36f394868bdb21a6f2" },
		{ .id = 2063, .first_sequence = 32,
		  .pin = "aaf3e92e14ff84723782aa08cfe71473d8c764628455492b32c58fe879d37e34" },
		{ .id = 2063, .first_sequence = 26,
		  .pin = "c04792bf3cf1db7419369fa9409b151706f827ffacd827ba63c54263113ec878" },
		{ .id = 2061, .first_sequence = 20,
		  .pin = "aa308450a158740cf1a6b05cf333c595fa430c5147b8dd78ef9dae3410e5e6f9" },
#endif
		{ .id = 2248, .first_sequence = 1,
		  .pin = "4a44e30234648a0151984a2ca98a1ecc0f6c3730769a1ebf6bca6a2edd0f4986" },
		{ .id = 2121, .first_sequence = 2,
		  .pin = "07ff1d19925de7e91b6cc769e35c7219d1450fe96adc5d6caed1acd7203e5621" },
		{ .id = 2204, .first_sequence = 2,
		  .pin = "e21a22a4ddf4aa36b026d001208c5c83d8171b21249950a450db0951d2727111" },
		{ .id = 2169, .first_sequence = 6,
		  .pin = "1c144874b6de3e93a52116c99a417eecdfdb66108f9278d2d15de79d27c33c6a" },
		{ .id = 2226, .first_sequence = 1,
		  .pin = "f3af05c1d07bf16cfcff146b72b9a0461f9db7dd67cfa3f5253cadfa0adc8411" },
		{ .id = 2091, .first_sequence = 21,
		  .pin = "f6e6caec2d7583f3e973eb8486269bfa99adef36a49a586f8356e42c17039dba" },
		{ .id = 2091, .first_sequence = 21, .moog_se = true,
		  .pin = "3c94607bea2e87c8ad5145e88f90651e89fdf95fb2bee3deab31ec87c0ce8e24" },
		{ .id = 2222, .first_sequence = 1,
		  .pin = "deb0182353ca7263bbad985a0c45f8a8f5b0f66b8835fb5791a63ca1d2e8b6c5" },
		{ .id = 2066, .first_sequence = 397,
		  .pin = "63eb2552ae8bdeeec51a186653a721408a64f5a4cf1e0fe016effff630074c73" },
		{ .id = 2064, .first_sequence = 28,
		  .pin = "53d919d0014bb00f7872b1b5811f0fde01790450ac1e1c57235ba27505f83ea4" },
		{ .id = 2153, .first_sequence = 1,
		  .pin = "a67723b90f093c6d7bb793004f45391caf437c7551c0aac74a4cf8e61c0846ab" },
		{ .id = 2077, .first_sequence = 24,
		  .pin = "3cb63db30180cbf12c09911f3333ea070d620ec883bc1d15f16576ef1b184d0c" },
		{ .id = 2076, .first_sequence = 42,
		  .pin = "c4587047e6d2ae5841b604fc399faa5cc38818d226e8f4b62117e1ab9bf5d855" },
		{ .id = 2122, .first_sequence = 68,
		  .pin = "1dcbee940940acc14f9beaaac13bf851c9599fe929e791cba454f1154190ef46" },
		{ .id = 2080, .first_sequence = 130,
		  .pin = "c9f52549c0459221ac04c5b65db8f4053cfab209c83192dbeb9d45ae056ca603" },
		{ .id = 2190, .first_sequence = 64,
		  .pin = "edd147e08a1cf0c44f93ee78fefb0c57ec0fd645b3e11baaabe3fcf39c3fa0f8" },
	};
	const struct ua_mkii_classic *p;
	unsigned int i;

	if (four_lane && (req->reserved[0] & 0xffff) < 2) {
#if defined(UA_REVE_DIAGNOSTIC) && defined(UA_REVE_INPUT_DIAGNOSTIC)
		if (req->render_id == ua_reve.id && (req->reserved[0] & ~1u) == 0x00200000) {
			if (ua_classic_recipe(&ua_reve_rec, req, sha, rows, cmd))
				return &ua_reve_rec;
			if (ua_classic_recipe(&ua_reve_mon, req, sha, rows, cmd))
				return &ua_reve_mon;
		}
#endif
		for (i = 0; i < ARRAY_SIZE(ua_mkii_inputs); i++)
			if (req->render_id == ua_mkii_inputs[i].id &&
			    ua_classic_recipe(&ua_mkii_inputs[i], req, sha, rows, cmd))
				return &ua_mkii_inputs[i];
		return NULL;
	}
#ifdef UA_REVE_DIAGNOSTIC
	if (four_lane && req->render_id == ua_reve.id && req->reserved[0] == 0x00200018 &&
	    ua_classic_recipe(&ua_reve, req, sha, rows, cmd))
		return &ua_reve;
#endif
	for (i = 0; four_lane && i < ARRAY_SIZE(mono); i++)
		if (req->render_id == mono[i].id && ua_classic_recipe(&mono[i], req, sha, rows, cmd))
			return &mono[i];
	for (i = 0; i < ARRAY_SIZE(paired); i++)
		if (req->render_id == paired[i].id && ua_classic_recipe(&paired[i], req, sha, rows, cmd))
			return &paired[i];
	if (req->render_id == ln.id)
		return ua_classic_recipe(&ln, req, sha, rows, cmd) ? &ln : NULL;
	for (i = 1; i <= 10; i++) {
		p = ua_mkii_classic_lookup(i, req->render_id);
		if (p && ua_classic_recipe(p, req, sha, rows, cmd))
			return p;
	}
	return NULL;
}

/* Ampeg SVTVR Classic has two extra pages before route observations.
 * Hash the checked, unrelocated LE32 words, including addresses and masks.
 * Only the stereo tail changes the staged effect widths from 1/1 to 2/2.
 * Both tails retain the wet tap in CREATE. */
#define UA_AMPEG_PAGES 2
static bool ua_ampeg_pinned(const u32 *cmd, unsigned int nw, const char * const *pins,
			     unsigned int count)
{
	u8 digest[32];
	char hex[65];
	unsigned int i;

	sha256((const u8 *)cmd, nw * sizeof(*cmd), digest);
	*bin2hex(hex, digest, sizeof(digest)) = 0;
	for (i = 0; i < count; i++)
		if (!strcmp(hex, pins[i]))
			return true;
	return false;
}

static bool ua_ampeg_initialize(unsigned int page, const u32 *cmd, unsigned int nw, bool stereo)
{
	static const char * const pins[UA_AMPEG_PAGES] = {
		"285f92578d3f561da740305fc9d41869ca4e8543ac15dea43622307c86fd68c9",
		"4dcc3eeb0f4dbd9db0989686202097ef927ffa0fcee952e51cd6acacf0676c9c",
	};
	static const char * const stereo_pin =
		"539a90f9470beff35ccc93813aee7d617f8bffdc193a33fa69a75ee58767bafc";
	static const u32 mono_tail[] = { 0x00140006, 0x06000001, 2, 1, 1, 4 };
	static const u32 stereo_tail[] = {
		0x00140005, 0x06000001, 0, 2, 2,
		0x00140006, 0x06000001, 2, 2, 2, 4,
	};
	const u32 *tail = stereo ? stereo_tail : mono_tail;
	unsigned int count = stereo ? ARRAY_SIZE(stereo_tail) : ARRAY_SIZE(mono_tail);
	unsigned int i, end = page ? 551 : 1008;

	if (page >= ARRAY_SIZE(pins) || nw != end + (page ? count : 0))
		return false;
	if (page && memcmp(cmd + end, tail, count * sizeof(*cmd)))
		return false;
	/* ua_inst_check_cmds already established block boundaries and links.
	 * Apart from the exact route tail, only rows 11 through 15 are touched. */
	for (i = 0; i < end; i += cmd[i] & 0xffff)
		if (cmd[i + 1] >> 24 < 11 || cmd[i + 1] >> 24 > 15 || cmd[i + 2])
			return false;
	return i == end && ua_ampeg_pinned(cmd, nw, stereo && page ? &stereo_pin : pins + page, 1);
}

struct ua_classic_span {
	u32 row, word, count; /* word can exceed 16 bits */
};

/* Share the mono benches' exact control destinations. */
static bool ua_mkii_1176_read(unsigned int row, u32 word, unsigned int nr, bool meter);
static bool ua_mkii_1176_write(const u32 *cmd, unsigned int nw, unsigned int base);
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
	static const struct ua_classic_span moog_init[] = {
		{6,11,1}, {6,16,16}, {6,32,16}, {6,48,1}, {6,50,1}, {6,58,1}, {6,61,3},
		{7,3,1}, {7,7,12}, {10,3,1}, {10,7,3}, {10,11,1},
	};
	static const struct ua_classic_span moog_live[] = {
		{6,31,1}, {6,39,1}, {6,39,10}, {6,40,1}, {6,41,1}, {6,42,1}, {6,43,1},
		{6,44,1}, {6,45,2}, {6,47,2}, {7,7,12}, {10,7,3}, {10,11,1},
	};
	static const struct ua_classic_span moogxl_init[] = {
		{6,5,2}, {6,18,1}, {6,33,7}, {6,61,16}, {6,77,8}, {6,157,16}, {6,173,16},
		{6,189,16}, {6,205,16}, {6,221,16}, {6,237,8}, {6,315,1}, {6,320,10}, {6,331,1},
		{6,339,1}, {6,341,4}, {6,346,1}, {6,349,7}, {6,371,4}, {6,529,2}, {6,561,2},
		{6,564,1}, {7,3,1}, {7,7,2}, {7,10,1}, {10,3,3}, {10,7,1}, {11,3,3},
		{11,7,1}, {12,3,3}, {12,7,1}, {13,3,3}, {13,7,1}, {14,9,3}, {15,9,3},
	};
	static const struct ua_classic_span moogxl_live[] = {
		{6,33,1}, {6,36,2}, {6,61,2}, {6,61,16}, {6,63,1}, {6,64,1}, {6,65,1},
		{6,67,2}, {6,69,1}, {6,70,1}, {6,71,1}, {6,72,1}, {6,73,1}, {6,74,1},
		{6,75,1}, {6,76,1}, {6,77,1}, {6,77,8}, {6,78,2}, {6,80,3}, {6,84,1},
		{6,157,6}, {6,179,6}, {6,201,6}, {6,223,6}, {6,331,1}, {6,341,1}, {6,341,4},
		{6,343,2}, {6,346,1}, {6,349,1}, {6,349,7}, {6,350,1}, {6,351,4}, {6,355,1},
		{6,371,4}, {6,529,2}, {7,7,2}, {7,10,1}, {14,10,2}, {15,10,2},
	};
	static const struct ua_classic_span cs1_init[] = {
		{6,12,10}, {6,23,16}, {6,39,16}, {6,55,16}, {6,71,3}, {6,98,4}, {6,105,16},
		{6,121,3}, {6,125,6}, {6,136,1}, {6,139,2}, {6,158,16}, {6,174,4}, {22,3,3},
		{22,7,16}, {22,23,9}, {23,3,3}, {23,7,16}, {23,23,9}, {26,3,3}, {26,7,16},
		{26,23,9}, {29,3,3}, {29,7,16}, {29,23,9},
	};
	static const struct ua_classic_span cs1_live[] = {
		{6,12,10}, {6,23,16}, {6,39,16}, {6,55,16}, {6,71,3}, {6,105,1}, {6,105,16},
		{6,116,7}, {6,121,2}, {6,125,1}, {6,125,6}, {6,127,3}, {6,158,16}, {6,174,4},
		{22,3,3}, {22,7,16}, {22,23,9}, {23,3,3}, {23,7,16}, {23,23,9}, {26,3,3},
		{26,7,16}, {26,23,9}, {29,3,3}, {29,7,16}, {29,23,9},
	};
	static const struct ua_classic_span realverb_init[] = {
		{6,9,4}, {6,16,16}, {6,32,16}, {6,48,16}, {6,64,15}, {6,155,13}, {6,171,2},
		{6,174,3}, {6,193,2}, {6,200,4}, {6,237,4}, {6,244,16}, {6,260,16}, {6,276,16},
		{6,292,15}, {6,307,16}, {6,323,16}, {6,339,16}, {6,355,16}, {6,371,16},
		{6,387,16}, {6,403,11}, {6,415,1}, {6,423,2}, {6,428,1}, {14,3,3}, {14,7,16},
		{14,23,11}, {15,3,3}, {15,7,16}, {15,23,11}, {18,3,3}, {18,7,16}, {18,23,11},
		{21,3,3}, {21,7,16}, {21,23,11}, {31,3,3}, {31,7,9}, {32,3,3}, {32,7,9},
		{34,3,3}, {34,7,9},
	};
	static const struct ua_classic_span realverb_live[] = {
		{6,16,1}, {6,16,16}, {6,32,15}, {6,32,16}, {6,47,16}, {6,48,16}, {6,63,16},
		{6,64,15}, {6,155,13}, {6,167,1}, {6,244,1}, {6,244,16}, {6,260,16},
		{6,276,16}, {6,292,16}, {6,308,16}, {6,324,16}, {6,340,16}, {6,356,16},
		{6,372,16}, {6,388,16}, {6,404,9}, {6,405,8}, {6,415,1}, {18,3,3}, {18,7,16},
		{18,23,11}, {21,3,3}, {21,7,16}, {21,23,11},
	};
	static const struct ua_classic_span maag_init[] = {
		{7,3,3}, {7,7,1}, {8,3,1}, {11,3,3}, {11,7,16}, {11,23,4},
	};
	static const struct ua_classic_span tube_init[] = {
		{6,365,1}, {6,371,16}, {6,387,2}, {6,390,8}, {6,431,1}, {6,790,3},
		{7,3,1}, {7,7,2}, {7,10,16}, {7,26,16}, {7,42,9}, {10,3,1}, {10,7,12}, {10,20,1},
		{13,3,1}, {13,5,1}, {13,7,1}, {13,12,1},
	};
	static const struct ua_classic_span tube_live[] = {
		{6,29,1}, {6,39,4}, {6,44,1}, {6,356,10}, {6,365,1}, {6,371,16}, {6,387,2},
		{7,7,2}, {7,7,1}, {7,10,16}, {7,26,16}, {7,42,2}, {7,50,1},
		{10,7,12}, {10,7,4}, {10,20,1},
	};
	static const struct ua_classic_span raw[] = {
		{7,7,16}, {7,23,16}, {7,39,6}, {14,7,2}, {14,10,1}, {17,7,2}, {17,10,1},
	};
	static const struct ua_classic_span sub_live[] = {
		{13,3,3}, {13,7,16}, {13,23,16}, {13,39,11}, {13,65,15},
		{13,100,5}, {13,110,16}, {13,126,6}, {13,11,4}, {13,15,10}, {13,25,10},
		{13,35,15}, {13,65,5}, {13,70,5}, {13,75,5}, {13,113,5},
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
		{19,7,1}, {19,28,1}, {21,7,15}, {22,45,2}, {22,47,1}, {22,48,2}, {22,50,1},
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
#ifdef UA_REVE_DIAGNOSTIC
	/* Rev A and AE keep their original seven-word read. No short
	 * read can satisfy the Rev E startup or control observation. */
	if (ua_is_reve(p) && row == 6 && word == 153)
		return count == 9 && (!started || live);
#endif
	if (!started) {
		ALLOW(input);
#ifdef UA_PRECISION_DIAGNOSTIC
		if (ua_precision_id(p->id))
			return ua_precision_read(p->id, row, word, count, false);
#endif
		if ((p->id == 2130 || p->id == 2120) && row >= 10 && row <= 13)
			return (word == 3 && count == 3) || (word == 7 && count == 1);
		switch (p->id) {
		case 2248:
			if (row < 9 || row > 15)
				return AT(7,3,3) || AT(7,7,1) || AT(8,3,1);
			if (AT(13,0,3) || (word == 3 && count == 3) ||
			    ((word == 7 || word == 23) && count == 16))
				return true;
			if (row != 10 && row != 11)
				return word == 39 && count == 9;
			if ((word == 55 && count == 9) || (word == 39 && count == 16))
				return true;
			if (row == 11)
				return AT(11,1392,2) ||
				       (word >= 64 && word < 1392 && !(word % 16) && count == 16);
			/* Skip the fixed cabinet sentinel at 213. */
			return AT(10,208,5) || AT(10,214,16) || AT(10,230,16) ||
			       AT(10,246,10) || AT(10,640,8) ||
			       (count == 16 && !(word % 16) &&
				((word >= 64 && word < 208) || (word >= 256 && word < 640)));
		case 2121:
			return AT(6,5,16) || AT(6,21,7) || AT(6,43,1) || AT(7,3,1) || AT(7,7,10);
		case 2204:
			return AT(6,905,16) || AT(7,3,1) || AT(7,7,16) || AT(7,23,16) || AT(7,39,12);
		case 2169:
			ALLOW(raw);
			return AT(6,2529,4) || AT(6,2534,16) || AT(6,2550,1) ||
			       AT(7,3,1) || AT(14,3,1) || AT(17,3,1);
		case 2226:
			if (row < 9 || row > 15)
				return AT(7,3,3) || AT(7,7,1) || AT(8,3,1);
			if ((word == 3 && count == 3) || (word == 7 && count == 16))
				return true;
			if (row == 10)
				return AT(10,23,3);
			if ((count == 16 && (word == 23 || word == 39 || word == 64 || word == 80)) ||
			    (word == 55 && count == 9))
				return true;
			if (row == 11)
				return AT(11,96,2);
			return ((word == 96 || word == 112) && count == 16) || (word == 128 && count == 4);
		case 2091:
			ALLOW(moog_init);
			return !p->moog_se && row >= 13 && row <= 16 &&
			       ((word == 3 && count == 3) || (word == 7 && count == 1));
		case 2222:
			ALLOW(moogxl_init);
			return false;
		case 2064:
			ALLOW(cs1_init);
			return false;
		case 2066:
			ALLOW(realverb_init);
			return false;
		case 2153:
			ALLOW(maag_init);
			return (row == 9 || (row >= 12 && row <= 15)) &&
			       ((word == 3 && count == 3) || (word == 7 && count == 16) ||
				(word == 23 && count == 15));
		case 2076:
		case 2077:
			if (p->id == 2076 && p->stereo)
				return AT(6,17,6) || AT(6,24,2) || AT(10,3,1) || AT(10,7,4) ||
				       AT(13,3,1) || AT(13,7,16) || AT(13,23,5) ||
				       AT(13,31,16) || AT(13,47,8);
			return AT(6,24,2) || AT(10,3,1) || AT(10,7,4) || AT(13,3,1) ||
			       AT(13,7,16) || AT(13,23,16) ||
			       (p->id == 2076 ? AT(6,17,6) || AT(13,39,16) : AT(6,19,4) || AT(13,40,1));
		case 2122:
			ALLOW(tube_init);
			if (row >= 17 && row <= 19)
				return (word == 3 && count == 3) || (word == 7 && count == 1);
			return row == 6 && count == 16 && word >= 29 && word <= 349 && (word - 29) % 16 == 0;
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
	/* One contiguous VendorSpecific meter snapshot on the running
	 * effect's first private row. Mic and chain rows are rebased above.
	 * Never include these in startup or coefficient verification. */
	if ((p->id == 2080 && AT(6,183,2)) || (p->id == 2190 && AT(6,139,6)))
		return true;
#ifdef UA_PRECISION_DIAGNOSTIC
	if (ua_precision_id(p->id))
		return ua_precision_read(p->id, row, word, count, true);
#endif
	switch (p->id) {
	case 2248:
		return (row == 10 && count == 16 && word >= 21 && word <= 197 && (word - 21) % 16 == 0) ||
		       AT(10,216,1) || AT(10,421,5) || AT(10,436,5) || AT(10,471,1) ||
		       AT(10,497,5) || AT(10,512,5) || AT(10,527,5) || AT(10,547,1) ||
		       AT(11,38,2) || (row == 13 && word <= 2 && count == 1) || AT(13,28,5);
	case 2121:
		return AT(7,7,10);
	case 2204:
		return AT(7,7,16) || AT(7,23,16) || AT(7,39,12);
	case 2169:
		ALLOW(raw);
		return AT(6,2531,2) || AT(6,2531,1) ||
		       (row == 6 && count == 1 && word >= 2532 && word <= 2550 && !(word & 1));
	case 2226:
		ALLOW(sub_live);
		return row == 13 && count == 1 &&
		       (word == 4 || word == 5 || (word >= 8 && word <= 10) ||
			(word >= 110 && word <= 112) || (word >= 128 && word <= 131));
	case 2091:
		ALLOW(moog_live);
		return false;
	case 2222:
		ALLOW(moogxl_live);
		return false;
	case 2064:
		ALLOW(cs1_live);
		return false;
	case 2066:
		ALLOW(realverb_live);
		return false;
	case 2153:
		return AT(13,25,13) || AT(13,25,5) ||
		       (row == 13 && word >= 30 && word <= 36 && count == 1);
	case 2076:
		if (p->stereo)
			return AT(10,7,4) || AT(13,7,16) || AT(13,23,5) || AT(13,31,16) ||
			       AT(13,47,1) || AT(13,54,1) || AT(13,7,1);
		return AT(10,7,4) || AT(13,7,16) || AT(13,23,16) || AT(13,39,9) || AT(13,54,1) ||
		       AT(13,7,1) || AT(13,28,16) || AT(13,44,4) || AT(13,23,5);
	case 2077:
		return AT(10,7,4) || AT(13,7,16) || AT(13,23,8) || AT(13,40,1);
	case 2122:
		ALLOW(tube_live);
		return row == 6 && count == 16 && word >= 52 && word <= 340 && (word - 52) % 16 == 0;
	case 2080:
		ALLOW(neve_legacy);
		return AT(6,163,3) || AT(6,175,4) || AT(6,181,1) || AT(6,163,1) || AT(6,177,1) ||
		       AT(6,14,8) || AT(6,14,13) || AT(6,22,1) || AT(6,23,4) || AT(6,27,16) ||
		       AT(6,164,2) || AT(6,175,1) || AT(6,176,2) || AT(6,178,1) ||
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
	case 2054:
		return p->stereo && ua_mkii_1176_read(row, word, count, false);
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
#ifdef UA_BX20_DIAGNOSTIC
		if (p->stereo && started && live && AT(33,22,5))
			return true;
#endif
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
	if (stereo && next == UA_BX20_MATRIX)
		return live && BATCH(matrix, ONE) && cmd[11] == ONE && !cmd[15] &&
		       !cmd[19] && cmd[23] == ONE;
	if (stereo && next < UA_BX20_MATRIX + 3)
		return false;
	if (next < (stereo ? UA_BX20_MATRIX + 15 : 35)) {
		u32 phase = stereo ? next - (UA_BX20_MATRIX + 3) + 23 : next;
		u32 dry = phase == 26 ? ONE : phase == 32 ? 0 : 0x3f6c0535;
		u32 wet = phase == 26 ? 0 : phase == 32 ? ONE : 0x3ec64bf8;

		return live == (phase >= 29) && BATCH(calibration, ONE) &&
		       cmd[11] == dry && cmd[15] == dry && cmd[19] == wet && cmd[23] == wet;
	}
	if (!live)
		return false;
#ifdef UA_BX20_DIAGNOSTIC
	/* The linked setter publishes both pan matrices in a single batch.
	 * Only allow the native Center -> Wide and Wide -> Center transitions. */
	if (stereo && nw == 64) {
		static const struct ua_classic_span pan[] = {
			{33,1,MARK}, {33,9,MARK}, {33,22,1}, {33,23,1}, {33,24,1}, {33,25,1},
			{33,26,MARK}, {33,633954,MARK},
			{33,1,SECOND_MARK}, {33,9,SECOND_MARK}, {33,22,1}, {33,23,1},
			{33,24,1}, {33,25,1}, {33,26,SECOND_MARK}, {33,633954,SECOND_MARK},
		};
		const u32 half = 0x3f000000;
		bool wide = cmd[11] == ONE;
		u32 same = wide ? ONE : half, cross = wide ? 0 : half;

		if (!BATCH(pan, ONE) || cmd[11] != same || cmd[15] != (wide ? half : 0) ||
		    cmd[19] != cross || cmd[23] != (wide ? half : ONE) ||
		    cmd[43] != same || cmd[47] != cross || cmd[51] != cross || cmd[55] != same)
			return false;
		*advance = 6;
		return true;
	}
#endif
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

/* Each native setter has a fixed ordered shape. Pin the non-editable
 * portions of the output banks, including both Power On dry assignments.
 * The service additionally pins the complete multidimensional tables. */
static bool ua_neve_preset(const u32 *cmd, bool legacy)
{
	const char *pin = legacy ?
		"6b6dafd6d9f621f1ed0ddfa97b454795640a418694d92c222b67c791ef2ddf86" :
		"fe014f5db6b25ef2ca98d57dfaf6c4e3c00168ff2966a56c391659a2ed2fb127";
	u32 fixed[7];
	u8 digest[32];
	char hex[65];

	if (legacy) {
		fixed[0] = cmd[3];  /* 163 */
		fixed[1] = cmd[43]; /* dry */
	} else {
		/* First word of the variable 17:8 bank is the wet level. */
		memcpy(fixed, cmd + 1, 3 * sizeof(u32));
		memcpy(fixed + 3, cmd + 6, 4 * sizeof(u32));
	}
	sha256((const u8 *)fixed, (legacy ? 2 : 7) * sizeof(u32), digest);
	*bin2hex(hex, digest, sizeof(digest)) = 0;
	return !strcmp(pin, hex);
}

/* Only the expander latch uses the all-ones value. It is an integer,
 * never an exception to the float bounds on any coefficient. */
static bool ua_neve_latch(const u32 *cmd, u32 row, u32 word, unsigned int shift)
{
	return cmd[0] == 0x00140004 && cmd[1] == (((row + shift) << 24) | word) &&
	       !cmd[2] && (!cmd[3] || cmd[3] == U32_MAX);
}

static bool ua_neve_pair(const u32 *cmd, u32 next, unsigned int band, unsigned int shift)
{
	static const struct ua_classic_span pairs[][4] = {
		{{6,14,MARK}, {6,27,8}, {6,35,8}, {6,75,MARK}},
		{{6,14,MARK}, {6,43,8}, {6,51,8}, {6,75,MARK}},
		{{6,14,MARK}, {6,59,8}, {6,67,8}, {6,75,MARK}},
	};
	static const u32 limits[] = { ONE, 0x40a00000, 0x41100000 };

	return !cmd[7] && !cmd[18] &&
	       ua_classic_batch_at(cmd, 30, pairs[band], 4, limits[band], next, shift);
}

static bool ua_neve_route(const u32 *cmd, u32 next, unsigned int shift)
{
	static const struct ua_classic_span route[] = {
		{6,14,MARK}, {6,22,1}, {6,75,MARK}, {6,93,1},
		{6,79,SECOND_MARK}, {6,80,1}, {6,84,1}, {6,85,1}, {6,86,1},
		{6,87,1}, {6,81,1}, {6,82,1}, {6,83,1}, {6,88,SECOND_MARK},
	};

	return ua_neve_latch(cmd, 6, 177, shift) && (!cmd[11] || cmd[11] == ONE) &&
	       cmd[19] <= 1 && cmd[27] <= 1 &&
	       ua_classic_batch_at(cmd + 4, 56, route, ARRAY_SIZE(route), 0x41a80000, next, shift);
}

static bool ua_neve_output(const u32 *cmd, u32 next, unsigned int shift)
{
	static const struct ua_classic_span output[] = {
		{6,163,1}, {6,14,MARK}, {6,23,1}, {6,24,1}, {6,25,1}, {6,17,1}, {6,18,1},
		{6,21,1}, {6,26,1}, {6,19,1}, {6,16,1}, {6,15,1}, {6,20,1}, {6,75,MARK},
	};
	static const u32 bounds[] = {
		0x30000000, 0x41400000, 0x41200000, ONE, ONE, ONE, 0x40c00000, ONE,
	};
	unsigned int i;

	if (!ua_classic_batch_at(cmd, 56, output, ARRAY_SIZE(output), 0x43a00000, next, shift))
		return false;
	for (i = 0; i < ARRAY_SIZE(bounds); i++)
		if ((cmd[11 + i * 4] & 0x7fffffff) > bounds[i])
			return false;
	return (!cmd[51] || cmd[51] == ONE) && (cmd[47] & 0x7fffffff) >= 0x3dcccccd &&
	       ua_neve_preset(cmd, true);
}

#define NEVE_BATCH(list,limit) ua_classic_batch_at(cmd, nw, list, ARRAY_SIZE(list), limit, next, shift)
static bool ua_neve_legacy_write(const u32 *cmd, unsigned int nw, u32 next, u32 *advance,
				 unsigned int shift)
{
	static const struct ua_classic_span fast[] = { {6,164,1}, {6,165,1} };
	static const struct ua_classic_span gate[] = { {6,178,1} };
	static const struct ua_classic_span release[] = { {6,181,1} };
	static const struct ua_classic_span hysteresis[] = { {6,176,1} };
	static const struct ua_classic_span timing[] = { {6,153,1} };
	static const struct ua_classic_span range[] = { {6,175,1} };

	switch (nw) {
	case 4:
		*advance = 0;
		return NEVE_BATCH(gate, 0x3d000000) || NEVE_BATCH(release, 0x3a000000);
	case 8:
		*advance = 0;
		return NEVE_BATCH(fast, 0x3d800000);
	case 30:
		return ua_neve_pair(cmd, next, 0, shift) || ua_neve_pair(cmd, next, 1, shift) ||
		       ua_neve_pair(cmd, next, 2, shift);
	case 56:
		return ua_neve_output(cmd, next, shift);
	case 64:
		*advance = 6;
		return ua_neve_route(cmd, next, shift) &&
		       (ua_classic_batch_at(cmd + 60, 4, hysteresis, 1, 0x40400000, next, shift) ||
			ua_classic_batch_at(cmd + 60, 4, timing, 1, 0x3a800000, next, shift));
	case 116:
		*advance = 9;
		return ua_neve_route(cmd, next, shift) && ua_neve_output(cmd + 60, next + 2, shift);
	case 120:
		*advance = 9;
		return ua_neve_output(cmd, next, shift) && ua_neve_route(cmd + 56, next + 1, shift) &&
		       ua_classic_batch_at(cmd + 116, 4, range, 1, 0x3a800000, next, shift);
	case 206:
		*advance = 18;
		return ua_neve_pair(cmd, next, 0, shift) &&
		       ua_neve_pair(cmd + 30, next + 1, 1, shift) &&
		       ua_neve_pair(cmd + 60, next + 2, 2, shift) &&
		       ua_neve_route(cmd + 90, next + 3, shift) &&
		       ua_neve_output(cmd + 150, next + 5, shift);
	}
	return false;
}

/* The two outer bands interleave scalar writes after four coefficient
 * vectors. Bound each section separately. The large HF scalar magnitudes
 * at 313 and 321 must never be accepted in the normalized vectors. */
static bool ua_neve_outer(const u32 *cmd, bool high)
{
	static const u32 bounds[][14] = {
		{0x46000000, 0x49800000, ONE, ONE, 0x45800000, 0x45800000, 0x46200000,
		 0x41200000, 0x4a000000, 0x47000000, 0x48000000, 0x49000000, 0x4a000000, 0x47000000},
		{0x49000000, 0x49800000, ONE, ONE, 0x45800000, 0x45800000, 0x46200000,
		 0x40a00000, 0x4e000000, 0x47000000, 0, 0x49200000, 0x4e000000, 0x47000000},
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

static bool ua_neve_main(const u32 *cmd, u32 next, unsigned int shift)
{
	static const struct ua_classic_span main[] = {
		{17,7,MARK}, {17,8,10}, {17,18,MARK},
	};

	return ua_classic_batch_at(cmd, 21, main, ARRAY_SIZE(main), 0x41800000, next, shift) &&
	       cmd[7] >= 0x3c9fe1c5 && cmd[7] <= 0x40000000 && !cmd[8] &&
	       (cmd[11] & 0x7fffffff) == ONE && cmd[12] <= 0x40400000 &&
	       ua_neve_preset(cmd + 7, false);
}

static bool ua_neve_dynamics(const u32 *cmd, u32 next, unsigned int shift)
{
	static const struct ua_classic_span dynamics[] = {
		{20,7,MARK}, {20,8,8}, {20,16,MARK},
	};
	static const u32 bounds[] = {
		ONE, ONE, 0x30000000, 0x41400000, 0x41200000, 0x40c00000, ONE, 0x40000000,
	};
	unsigned int i;

	if (!ua_classic_batch_at(cmd, 19, dynamics, ARRAY_SIZE(dynamics), 0x41400000, next, shift))
		return false;
	for (i = 0; i < ARRAY_SIZE(bounds); i++)
		if ((cmd[i + 7] & 0x7fffffff) > bounds[i])
			return false;
	return true;
}

static bool ua_neve_write(const u32 *cmd, unsigned int nw, u32 next, u32 *advance,
			  unsigned int shift)
{
	static const struct ua_classic_span enable[] = { {22,0,1} };
	static const struct ua_classic_span lp[] = { {19,7,MARK}, {19,8,11}, {19,28,MARK} };
	static const struct ua_classic_span hp[] = { {21,7,MARK}, {21,8,14}, {21,324,MARK} };
	static const struct ua_classic_span gate_pad[] = { {19,7,MARK}, {19,20,8}, {19,28,MARK} };
	static const struct ua_classic_span fast[] = { {22,45,1}, {22,46,1} };
	static const struct ua_classic_span range[] = { {22,47,1} };
	static const struct ua_classic_span hyst[] = { {22,48,1} };
	static const struct ua_classic_span gate[] = { {22,50,1} };
	static const struct ua_classic_span release[] = { {22,53,1} };
	static const struct ua_classic_span timing[] = {
		{22,37,1}, {22,21,10}, {22,37,1}, {22,21,10},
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
	case 4:
		*advance = 0;
		return NEVE_BATCH(gate, 0x3d000000) || NEVE_BATCH(release, 0x3a000000);
	case 8:
		*advance = 0;
		return NEVE_BATCH(fast, 0x3d000000);
	case 16:
		*advance = 0;
		return ua_classic_batch_at(cmd, 4, hyst, 1, 0x40400000, next, shift) &&
		       ua_neve_latch(cmd + 4, 22, 49, shift) &&
		       ua_classic_batch_at(cmd + 8, 4, hyst, 1, 0x40400000, next, shift) &&
		       ua_neve_latch(cmd + 12, 22, 49, shift) && cmd[7] == cmd[15];
	case 19:
		return ua_neve_dynamics(cmd, next, shift) || NEVE_BATCH(gate_pad, ONE);
	case 21:
		return ua_neve_main(cmd, next, shift);
	case 22:
		return NEVE_BATCH(lp, ONE);
	case 23:
		return ua_classic_batch_at(cmd, 4, range, 1, 0x39800000, next, shift) &&
		       ua_neve_dynamics(cmd + 4, next, shift);
	case 25:
		return NEVE_BATCH(hp, ONE);
	case 34:
		*advance = 6;
		return NEVE_BATCH(timing, 0x40c00000) && cmd[3] <= 0x3a800000 && cmd[20] <= 0x3a800000 &&
		       cmd[7] == next && cmd[16] == next && cmd[24] == next + 1 && cmd[33] == next + 1 &&
		       cmd[8] <= 1 && !memcmp(cmd + 8, cmd + 25, 8 * sizeof(u32));
	case 44:
		*advance = 6;
		return cmd[3] >= 32 && cmd[3] <= 63 &&
		       ua_classic_batch_at(cmd, 4, enable, 1, 63, next, shift) &&
		       ua_neve_main(cmd + 4, next, shift) && ua_neve_dynamics(cmd + 25, next + 1, shift);
	case 37:
		return NEVE_BATCH(lmf, 0x44800000) || NEVE_BATCH(hmf, 0x44800000);
	case 176:
		return NEVE_BATCH(lf, 0x4a000000) && ua_neve_outer(cmd, false);
	case 174:
		return NEVE_BATCH(hf, 0x4e000000) && ua_neve_outer(cmd, true);
	}
	return false;
}
#undef NEVE_BATCH

/* Pultec-Pro EQP edits omit the first three words in stereo.
 * MEQ edits retain the same 20 words for both widths.
 * Helios always republishes its phase and level in a second atomic group. */
static bool ua_grid_eq(const struct ua_mkii_classic *p, const u32 *cmd, unsigned int nw,
		       u32 next, u32 *advance)
{
	static const struct ua_classic_span eqp_stereo[] = {
		{13,7,MARK}, {13,31,17}, {13,54,MARK},
	};
	static const struct ua_classic_span eqp[] = {
		{13,7,MARK}, {13,28,20}, {13,54,MARK},
	};
	static const struct ua_classic_span meq[] = {
		{13,7,MARK}, {13,8,20}, {13,54,MARK},
	};
	static const struct ua_classic_span helios[] = {
		{13,7,MARK}, {13,8,23}, {13,40,MARK},
		{10,7,SECOND_MARK}, {10,8,1}, {10,9,1}, {10,10,SECOND_MARK},
	};
	static const struct ua_classic_span air[] = { {13,25,5}, {13,35,1} };
	unsigned int i;

	switch (p->id) {
	case 2153:
		*advance = 0;
		if (nw == 4 && cmd[0] == 0x00140004 && !cmd[2]) {
			if (cmd[1] == 0x0d000024)
				return !cmd[3] || cmd[3] == ONE;
			return cmd[1] >= 0x0d00001e && cmd[1] <= 0x0d000022 &&
			       cmd[3] && cmd[3] <= 0x40000000;
		}
		return BATCH(air, 0x41200000) && !cmd[6] && !cmd[7] && cmd[11] <= ONE;
	case 2076:
		if (p->stereo && nw == 28)
			return !cmd[7] && BATCH(eqp_stereo, 0x40000000);
		return nw == 31 && !cmd[7] &&
		       (BATCH(meq, 0x40000000) ||
			(!p->stereo && BATCH(eqp, 0x40000000) && cmd[8] == ONE && !cmd[9] && !cmd[10]));
	case 2077:
		*advance = 6;
		if (!BATCH(helios, 0x40a00000) || cmd[7] || cmd[41] ||
		    (cmd[45] & 0x7fffffff) > 0x40800000)
			return false;
		/* Only the third coefficient of the first five triples can
		 * exceed unity. The third section reaches 4.34 at high boost. */
		for (i = 1; i < 23; i++)
			if ((i > 15 || i % 3) && (cmd[7 + i] & 0x7fffffff) > ONE)
				return false;
		return true;
	}
	return false;
}

static bool ua_grid_pin(const u32 *cmd, unsigned int n, const char *pin)
{
	u8 digest[32];
	char hex[65];

	sha256((const u8 *)cmd, n * sizeof(*cmd), digest);
	*bin2hex(hex, digest, sizeof(digest)) = 0;
	return !strcmp(pin, hex);
}

/* The five 610-B gain positions have large, highly nonuniform coefficient
 * vectors. Pin every complete LE32 write between markers, including headers.
 * EQ edits also republish one of the same five sequenced tails. */
static bool ua_grid_tube(const u32 *cmd, unsigned int nw, u32 next, u32 *advance, bool stereo)
{
	static const char * const curves[] = {
		"a33deb9360599402500caeab28aab3ca582e3a6e72d9886155cb4e6f56427505",
		"ad8f5a61cae500df45933e2b90db9d074563e1a0f4ab5721a3cf79965fcfadd6",
		"aabb3bc5188f420716cf90b14ae18c6e01a24097ed0fc3f5669c705259746167",
		"3b27d1a855ac61fc643784b9a17a5ab3487828c3c0886b7fd09c28b0ac660c54",
		"f8bad714886e1a8e9e3e609d734b21f311695b723e1fdedabd526b22b04963aa",
	};
	static const char * const tails[] = {
		"1d4599386dd59661ea4eda0ced6bc1c738f73db6bb34a996c04fe54da5d658f2",
		"509c830e2cb43d868c05331b306e3782ac1a12d9e62f9220d6b49be509ca107b",
		"2a085d410eae8832d29bc52e585949d51653207130e86f9637575128adf6ea66",
		"15c03fb2a4cc03323f0b69f5c0f185954ad96dd55f3b4fd2053a595972ee4bea",
		"07e5785929a373354462fe925f3ca1e679603fbfbfce53329991c2f9eef140e9",
	};
	static const struct ua_classic_span gain[] = { {6,29,MARK}, {6,365,MARK} };
	static const struct ua_classic_span bands[] = {
		{7,7,MARK}, {7,10,6}, {7,16,6}, {7,22,6}, {7,28,8}, {7,36,8}, {7,50,MARK},
	};
	static const struct ua_classic_span output[] = {
		{10,7,MARK}, {10,10,1}, {10,8,1}, {10,9,1}, {10,20,MARK},
	};
	unsigned int first = 0, end = ARRAY_SIZE(tails), i;

#define TAGS(c,offset,seq) (ua_classic_batch(c, 4, gain, 1, 0, seq) && \
			    ua_classic_batch(c + offset, 4, gain + 1, 1, 0, seq))
	if (nw == 20)
		return BATCH(output, 0x41000000) && cmd[7] == 0x409665a5 &&
		       (cmd[11] & 0x7fffffff) <= 0x40000000 &&
		       (!cmd[15] || (cmd[15] == ONE && !cmd[11]));
	if (nw == 453) {
		first = cmd[377];
		end = first + 1;
		if (first >= ARRAY_SIZE(curves) || !TAGS(cmd, 24, next) || !TAGS(cmd + 28, 350, next + 1) ||
		    !ua_grid_pin(cmd + 4, 20, "c614a242771a89232f49c516ec117b06283ec278ab53caad85e375e859806e86") ||
		    !ua_grid_pin(cmd + 32, 346, curves[first]))
			return false;
		cmd += 382;
		next += 2;
		*advance = 9;
	} else if (nw == 128) {
		/* Only the first filter gain exceeds two. The last two sections
		 * are invariant at the pinned low/high frequency selections. */
		if (!ua_classic_batch(cmd, 57, bands, ARRAY_SIZE(bands), 0x43000000, next) ||
		    cmd[7] || cmd[16] || cmd[17] != ONE || cmd[25] || cmd[26] != ONE ||
		    !ua_grid_pin(cmd + 31, 22, "e038e8dcc6216e8d013293bf978b7b04e0f3cb14b8a67ac04843a83b6b916178"))
			return false;
		for (i = 9; i < 31; i++)
			if ((cmd[i] & 0x7fffffff) > 0x40000000)
				return false;
		cmd += 57;
		next++;
		*advance = 6;
	} else {
		return false;
	}
	/* Gain and EQ both end with row 6 words 385–388. Stereo repeats
	 * each value for the second channel where mono writes zero. */
	if (!TAGS(cmd, 60, next) ||
	    !ua_grid_pin(cmd + 64, 7, stereo ?
			 "1145264efccd08b849a5a077695af037fff9ec6af093582c94de66714dae3d42" :
			 "6a1ffc61149d340c5dd70e8d6b0de5d2fa01669317d8d48488157a352b080d20"))
		return false;
#undef TAGS
	for (i = first; i < end; i++)
		if (ua_grid_pin(cmd + 4, 56, tails[i]))
			return true;
	return false;
}

static bool ua_grid_switch(u32 value)
{
	return !value || value == ONE;
}

static bool ua_grid_inflator(const u32 *cmd, unsigned int nw, u32 next)
{
	static const struct ua_classic_span bank[] = {
		{7,7,MARK}, {7,9,1}, {7,13,1}, {7,12,1}, {7,10,1},
		{7,11,1}, {7,15,1}, {7,14,1}, {7,8,1}, {7,16,MARK},
	};

	return BATCH(bank, 0x40000000) && !cmd[35] &&
	       ua_grid_switch(cmd[7]) && ua_grid_switch(cmd[11]) && ua_grid_switch(cmd[15]) &&
	       cmd[19] >= 0x3e800000 && cmd[19] <= 0x40000000 &&
	       cmd[23] >= 0x3e800000 && cmd[23] <= ONE && cmd[27] <= ONE && cmd[31] <= 0x3f000000;
}

/* Envolution republishes both tilt filters and both envelopes. Keep the
 * unexposed envelope settings at their pinned factory values. */
static bool ua_grid_envolution(const u32 *cmd, unsigned int nw, u32 next)
{
	static const struct ua_classic_span bank[] = {
		{7,7,MARK}, {7,8,1}, {7,10,1}, {7,9,1}, {7,11,1}, {7,12,1}, {7,13,1}, {7,14,1}, {7,15,1},
		{7,16,7}, {7,23,7}, {7,30,1}, {7,31,1}, {7,32,1}, {7,33,1}, {7,34,1}, {7,35,1},
		{7,42,1}, {7,43,1}, {7,44,1}, {7,45,1}, {7,36,1}, {7,37,1}, {7,38,1}, {7,39,1},
		{7,40,1}, {7,41,1}, {7,46,1}, {7,47,1}, {7,48,1}, {7,49,1}, {7,50,MARK},
	};
	static const u8 offsets[] = {71,87,99,103,107,111,115,119};
	u32 fixed[ARRAY_SIZE(offsets)];
	unsigned int i;

	if (!BATCH(bank, 0x42400000) || cmd[7] != ONE || cmd[15] != ONE ||
	    cmd[11] > 0x40800000 || cmd[19] > ONE || cmd[23] > ONE ||
	    !ua_grid_switch(cmd[27]) || !ua_grid_switch(cmd[31]) || !ua_grid_switch(cmd[35]))
		return false;
	for (i = 39; i <= 45; i++)
		if ((cmd[i] & 0x7fffffff) > ONE || (cmd[i + 10] & 0x7fffffff) > ONE)
			return false;
	for (i = 0; i < ARRAY_SIZE(fixed); i++)
		fixed[i] = cmd[offsets[i]];
	return cmd[59] <= ONE && cmd[63] <= 0x41400000 && cmd[67] <= ONE && cmd[75] <= ONE &&
	       (cmd[79] & 0x7fffffff) <= ONE && (cmd[83] & 0x7fffffff) <= 0x41c00000 &&
	       (cmd[91] & 0x7fffffff) <= ONE && cmd[95] <= ONE && cmd[127] <= ONE &&
	       (cmd[131] & 0x7fffffff) <= ONE && cmd[135] <= ONE &&
	       ua_grid_pin(fixed, ARRAY_SIZE(fixed),
			   "c78d4628e9bc854028dd60de0a59dc119594d029d025bec58883c79aef36e8ce");
}

static bool ua_grid_raw(const u32 *cmd, unsigned int nw, u32 next, u32 *advance)
{
	static const struct ua_classic_span output[] = {
		{14,7,MARK}, {14,8,1}, {14,10,MARK}, {17,7,SECOND_MARK}, {17,8,1}, {17,10,SECOND_MARK},
	};
	static const struct ua_classic_span drive[] = {
		{6,2532,1}, {6,2536,1}, {6,2538,1}, {6,2540,1}, {6,2534,1}, {6,2544,1},
		{6,2546,1}, {6,2548,1}, {6,2542,1}, {7,7,MARK}, {7,8,6}, {7,14,6},
		{7,20,6}, {7,26,9}, {7,35,9}, {7,44,MARK},
	};
	static const u8 offsets[] = {70,71,72,74,75,76,77,78,82,83,84,86,87,88,89,90};
	u32 fixed[ARRAY_SIZE(offsets)];
	unsigned int i;

	if (nw == 4) {
		*advance = 0;
		return cmd[0] == 0x00140004 && !cmd[2] &&
		       ((cmd[1] == 0x060009e3 && ua_grid_switch(cmd[3])) ||
			(cmd[1] == 0x060009f6 && cmd[3] >= 0x44c80000 && cmd[3] <= 0x47c67000));
	}
	if (nw == 24) {
		*advance = 9;
		return BATCH(output, 0x40800000) && cmd[7] == cmd[19] && cmd[7] <= 0x40800000;
	}
	*advance = 6;
	if (!BATCH(drive, 0x474d9fe6) || cmd[3] < 0x409ccccd || cmd[3] > 0x474d9fe6 ||
	    cmd[48] != ONE || cmd[57] != ONE || cmd[66] != ONE ||
	    (cmd[73] & 0x7fffffff) > 0x41e80000 || cmd[85] > 0x41400000)
		return false;
	for (i = 7; i <= 35; i += 4)
		if (cmd[i] > (i == 23 || i == 27 ? 0x3fc00000 : ONE))
			return false;
	for (i = 43; i <= 65; i++)
		if ((cmd[i] & 0x7fffffff) > 0x40000000)
			return false;
	for (i = 0; i < ARRAY_SIZE(fixed); i++)
		fixed[i] = cmd[offsets[i]];
	return ua_grid_pin(fixed, ARRAY_SIZE(fixed),
			   "d61eb61cc007e31d52c7249b0aca139c9c0eb6e6fb32d16858a60523df5140b0");
}

/* bx_subsynth uses unsequenced writes on row 13 only. A trim always
 * carries its matching band's gain. Solo selects exactly one of four paths. */
static bool ua_grid_subsynth(const u32 *cmd, unsigned int nw, u32 next)
{
	static const struct ua_classic_span solo[] = { {13,11,4} };
	static const struct ua_classic_span sub[] = { {13,100,5} };
	static const struct ua_classic_span trim[][2] = {
		{ {13,65,5}, {13,110,1} }, { {13,70,5}, {13,111,1} }, { {13,75,5}, {13,112,1} },
	};
	static const struct ua_classic_span low[] = { {13,15,10} };
	static const struct ua_classic_span high[] = { {13,25,10} };
	static const struct ua_classic_span punch[] = { {13,35,15}, {13,131,1} };
	static const struct ua_classic_span bass[] = { {13,10,1}, {13,113,5} };
	unsigned int i, selected = 0;

	switch (nw) {
	case 4:
		if (cmd[0] != 0x00140004 || cmd[2] || cmd[3] > ONE)
			return false;
		if (cmd[1] == 0x0d000005)
			return ua_grid_switch(cmd[3]);
		return cmd[1] == 0x0d000004 || cmd[1] == 0x0d000008 || cmd[1] == 0x0d000009 ||
		       (cmd[1] >= 0x0d000080 && cmd[1] <= 0x0d000082);
	case 7:
		if (!BATCH(solo, ONE))
			return false;
		for (i = 3; i <= 6; i++) {
			if (!ua_grid_switch(cmd[i]))
				return false;
			selected += cmd[i] == ONE;
		}
		return selected == 1;
	case 8:
		return BATCH(sub, ONE) && cmd[3] <= 0x39800000 && cmd[4] <= 0x38800000 &&
		       (cmd[6] & 0x7fffffff) <= 0x37000000;
	case 12:
		if (BATCH(bass, 0x41a00000))
			return ua_grid_switch(cmd[3]) && cmd[7] <= 0x3c800000 && cmd[8] <= 0x41a00000 &&
			       !cmd[9] && (cmd[10] & 0x7fffffff) <= 0x40800000 && !cmd[11];
		for (i = 0; i < ARRAY_SIZE(trim); i++)
			if (BATCH(trim[i], 0x41200000))
				return (cmd[3] & 0x7fffffff) <= 0x38000000 && cmd[4] <= 0x3d800000 &&
				       (cmd[5] & 0x7fffffff) <= ONE && cmd[6] <= 0x3d000000 &&
				       cmd[7] <= ONE && cmd[11] >= ONE && cmd[11] <= 0x41200000;
		return false;
	case 13:
		if (BATCH(low, ONE))
			return !cmd[4] && !cmd[11] && cmd[3] == cmd[6] && cmd[3] == cmd[7] && cmd[3] == cmd[12] &&
			       cmd[5] == cmd[8] && cmd[5] == cmd[9] && cmd[5] == cmd[10];
		return BATCH(high, ONE) && !cmd[6] && !cmd[9] && cmd[3] == cmd[4] && cmd[3] == cmd[5] &&
		       cmd[3] == cmd[10] && cmd[7] == cmd[8] && cmd[7] == cmd[11] && cmd[7] == cmd[12];
	case 22:
		return BATCH(punch, ONE) && cmd[3] <= 0x3c000000 && !cmd[5] && !cmd[6] && cmd[7] == ONE &&
		       !memcmp(cmd + 3, cmd + 8, 5 * sizeof(*cmd)) &&
		       !memcmp(cmd + 3, cmd + 13, 5 * sizeof(*cmd)) && ua_grid_switch(cmd[21]);
	}
	return false;
}

/* Each Moog scalar is a separate, unmasked row-six command. */
static bool ua_moog_scalar(const u32 *cmd, u32 offset, u32 bound)
{
	return cmd[0] == 0x140004 && cmd[1] == (0x06000000 | offset) &&
	       !cmd[2] && (cmd[3] & 0x7fffffff) <= bound;
}

static bool ua_moog_unit(const u32 *cmd, u32 offset)
{
	return ua_moog_scalar(cmd, offset, ONE) && cmd[3] <= ONE;
}

static bool ua_moogxl_output(const u32 *cmd)
{
	static const struct ua_classic_span output[] = {
		{6,80,1}, {6,81,1}, {6,82,1}, {6,84,1},
	};

	return ua_classic_batch(cmd, 16, output, ARRAY_SIZE(output), ONE, 0) &&
	       cmd[3] <= ONE && cmd[7] <= ONE && cmd[11] == 0x3f000000 && !cmd[15];
}

static bool ua_moogxl_drive(const u32 *cmd)
{
	return ua_moog_unit(cmd, 61) &&
	       ua_moog_scalar(cmd + 4, 62, ONE) && (!cmd[7] || cmd[7] == ONE);
}

static bool ua_moogxl_write(const u32 *cmd, unsigned int nw)
{
	static const u32 thirds[] = { 0, 0x3eaaaaab, 0x3f2aaaab, ONE };
	static const u32 wave[] = { 0, 0x3e2aaaab, 0x3eaaaaab, 0x3f000000, 0x3f2aaaab, 0x3f555555, ONE };
	unsigned int i;
	static const struct ua_classic_span mode[] = {
		{6,343,1}, {6,344,1}, {6,78,1}, {6,79,1}, {6,346,1},
	};
	static const struct ua_classic_span balance[] = {
		{6,351,1}, {6,352,1}, {6,353,1}, {6,354,1}, {6,67,1}, {6,68,1},
	};
	static const struct ua_classic_span dest[] = {
		{6,371,1}, {6,372,1}, {6,373,1}, {6,374,1},
	};
	const u32 next = 0; /* No markers on the XL control grid. */

	switch (nw) {
	case 4:
		if (ua_moog_scalar(cmd, 71, ONE) || ua_moog_scalar(cmd, 72, ONE)) {
			for (i = 0; i < ARRAY_SIZE(wave); i++)
				if (cmd[3] == wave[i])
					return true;
			return false;
		}
		return ua_moog_unit(cmd, 63) || ua_moog_unit(cmd, 64) ||
		       (ua_moog_scalar(cmd, 331, ONE) && (!cmd[3] || cmd[3] == ONE));
	case 8:
		return ua_moogxl_drive(cmd) ||
		       (ua_moog_unit(cmd, 75) && ua_moog_scalar(cmd + 4, 355, 0x41649a78) &&
			cmd[7] >= 0x408a4d3c && cmd[7] <= 0x41649a78) ||
		       (ua_moog_unit(cmd, 76) && ua_moog_scalar(cmd + 4, 341, 0x40a2802b) &&
			cmd[7] >= 0x3e195644 && cmd[7] <= 0x40a2802b) ||
		       (ua_moog_unit(cmd, 77) && ua_moog_scalar(cmd + 4, 349, 0x3fc00000)) ||
		       (ua_moog_scalar(cmd, 350, 0x40a00000) && ua_moog_unit(cmd + 4, 65)) ||
		       (ua_moog_unit(cmd, 529) && ua_moog_unit(cmd + 4, 530) &&
			cmd[3] >= 0x3637f5e0 && cmd[3] <= 0x3cdd82ef &&
			cmd[7] >= 0x3f7ffc9f && cmd[7] <= 0x3f7fffda);
	case 16:
		if (BATCH(dest, ONE))
			return (cmd[3] || cmd[7] || cmd[11] || cmd[15]) &&
			       (!cmd[3] || cmd[3] == ONE) && (!cmd[7] || cmd[7] == ONE) &&
			       (!cmd[11] || cmd[11] == ONE) && (!cmd[15] || cmd[15] == ONE);
		if (ua_moogxl_output(cmd))
			return true;
		/* Only the LFO range switch is exposed. Verify both identical
		 * copies including the mapper's exact rate at each range. */
		return ((!cmd[7] && !cmd[3]) || (cmd[7] == ONE && cmd[3] == 0xb1951b0c)) &&
		       !memcmp(cmd, cmd + 8, 8 * sizeof(*cmd)) &&
		       ((ua_moog_scalar(cmd, 69, ONE) && ua_moog_scalar(cmd + 4, 73, ONE)) ||
			(ua_moog_scalar(cmd, 70, ONE) && ua_moog_scalar(cmd + 4, 74, ONE)));
	case 20:
		return BATCH(mode, ONE) && cmd[3] <= 3 && cmd[7] <= 3 &&
		       cmd[11] == thirds[cmd[3]] && cmd[15] == thirds[cmd[7]] && cmd[19] == ONE;
	case 24:
		return BATCH(balance, ONE) ||
		       (ua_moogxl_drive(cmd) && ua_moogxl_output(cmd + 8));
	}
	return false;
}

static bool ua_moog_write(const struct ua_mkii_classic *p, const u32 *cmd, unsigned int nw,
			  u32 next, u32 *advance)
{
	static const struct ua_classic_span banks[] = {
		{10,7,MARK}, {10,8,1}, {10,9,1}, {10,11,MARK},
		{7,7,SECOND_MARK}, {7,10,1}, {7,8,1}, {7,9,1}, {7,11,1}, {7,12,1}, {7,13,1},
		{7,14,1}, {7,15,1}, {7,16,1}, {7,17,1}, {7,18,SECOND_MARK},
	};
	const bool se = p->moog_se;
	const u32 mono = p->stereo ? 0 : ONE; /* row 7, word 10 */

	*advance = 0;
	if (nw == 4)
		return (ua_moog_scalar(cmd, 31, ONE) &&
			(cmd[3] == (se ? 0x3f7fdde0 : 0x3f7ff778) || cmd[3] == (se ? 0x3f7ff92c : 0x3f7ffe4b))) ||
		       ua_moog_scalar(cmd, 39, 0x3ee730e8) ||
		       ua_moog_scalar(cmd, 40, 0x40d00000) || ua_moog_scalar(cmd, 41, 0x3fc00000) ||
		       ua_moog_scalar(cmd, 42, ONE) || (ua_moog_scalar(cmd, 43, 0x40400000) && cmd[3] <= 0x40400000) ||
		       (!se && ua_moog_scalar(cmd, 44, 0x40f00000) && cmd[3] <= 0x40f00000);
	if (nw == 8)
		return (ua_moog_scalar(cmd, 45, ONE) && (!cmd[3] || cmd[3] == ONE) &&
			ua_moog_scalar(cmd + 4, 46, 5) && cmd[7] <= 5) ||
		       (ua_moog_scalar(cmd, 47, 0x222222) && ua_moog_scalar(cmd + 4, 48, 0x4444444) &&
			cmd[7] >= 0x1179e && cmd[7] <= 0x4444444 && cmd[3] == (cmd[7] + 16) / 32);
	/* SE clamps high resonance and changes word 17 of the second bank. */
	if (nw == 68) {
		if (!se || !ua_moog_scalar(cmd + 64, 44, 0x40866666) ||
		    cmd[67] > 0x40866666 || cmd[59] != (cmd[67] == 0x40866666 ? 0x3a5a399a : 0))
			return false;
	} else if (nw != 64) {
		return false;
	}
	*advance = 6;
	if (!ua_classic_batch(cmd, 64, banks, ARRAY_SIZE(banks), 0x43df5780, next) ||
	    cmd[7] != ONE || cmd[11] < 0x3ee4b3b6 || cmd[11] > (se ? 0x4232ac66 : 0x43df5780) ||
	    cmd[23] != mono || cmd[27] > 0x404a62c2 || cmd[31] > 0x404a62c2 ||
	    (cmd[59] && !(se && cmd[59] == 0x3a5a399a)))
		return false;
	/* Three modes, two slopes. Only one gain and one pole selector
	 * may be nonzero. The high-pass bank has its own selector. */
	if (cmd[35] == ONE && !cmd[39] && !cmd[43])
		return !cmd[47] && ((cmd[51] == ONE && !cmd[55]) || (!cmd[51] && cmd[55] == ONE));
	if (cmd[35] || (cmd[39] && cmd[43]))
		return false;
	if (cmd[39])
		return (cmd[39] == 0x404a62c2 && !cmd[47] && cmd[51] == ONE && !cmd[55]) ||
		       (cmd[39] == 0x40000000 && cmd[47] == ONE && !cmd[51] && !cmd[55]);
	return (cmd[43] == 0x41200000 && !cmd[47] && !cmd[51] && cmd[55] == ONE) ||
	       (cmd[43] == 0x40800000 && cmd[47] == ONE && !cmd[51] && !cmd[55]);
}

/* Only the Delay Mod section of CS-1. Rate/depth updates have no tags.
 * The delay taps carry sample positions, not ordinary gain coefficients. */
static bool ua_grid_cs1(const u32 *cmd, unsigned int nw, u32 next, u32 *advance)
{
	static const struct ua_classic_span mix[] = {
		{6,105,MARK}, {6,116,4}, {6,120,1}, {6,121,1}, {6,122,MARK},
	};
	static const struct ua_classic_span mod[] = {
		{6,128,1}, {6,129,1}, {6,127,1}, {6,125,1},
	};

	if (BATCH(mix, 0x40b3f300))
		return cmd[7] == cmd[8] && !(cmd[9] & 0x7fffffff) && cmd[9] == cmd[10] &&
		       cmd[14] == ONE && cmd[18] <= 0x40b3f300;
	*advance = 0;
	return BATCH(mod, 0x460ed800) && cmd[3] >= 0x4503f000 && cmd[3] < cmd[7] &&
	       cmd[7] <= 0x460ed800 && cmd[11] <= 0x45da5000 && cmd[15] >= 0x6fd9 && cmd[15] <= 0x51eb851;
}

static bool ua_grid_realverb(const u32 *cmd, unsigned int nw, u32 next, u32 *advance,
			     bool stereo)
{
	static const struct ua_classic_span direct[] = { {6,16,MARK}, {6,163,4}, {6,167,MARK} };
	static const struct ua_classic_span early[] = { {6,16,MARK}, {6,155,4}, {6,167,MARK} };
	static const struct ua_classic_span late[] = { {6,16,MARK}, {6,159,4}, {6,167,MARK} };
	static const struct ua_classic_span diffuse[] = {
		{6,244,MARK}, {6,405,8}, {6,415,MARK},
		{6,16,SECOND_MARK}, {6,47,32}, {6,167,SECOND_MARK},
	};
	static const struct ua_classic_span eq[] = { {6,16,MARK}, {6,17,30}, {6,167,MARK} };
	unsigned int i;

	if (nw == 45) {
		/* Direct, early and late levels always move in one transaction. */
		*advance = 9;
		/* Direct is diagonal in both layouts. Stereo also uses diagonal
		 * early and late matrices with higher maximum gains. */
		for (i = 7; i < (stereo ? nw : 15); i += 15)
			if (cmd[i + 1] || cmd[i + 2] || cmd[i] != cmd[i + 3] ||
			    (stereo && cmd[i] > ONE))
				return false;
		return ua_classic_batch(cmd, 15, direct, ARRAY_SIZE(direct), ONE, next) &&
		       ua_classic_batch(cmd + 15, 15, early, ARRAY_SIZE(early),
					stereo ? 0x3eb3c46c : 0x3e800000, next + 1) &&
		       ua_classic_batch(cmd + 30, 15, late, ARRAY_SIZE(late),
					stereo ? ONE : 0x3f3504f3, next + 2);
	}
	if (BATCH(diffuse, ONE)) {
		*advance = 6;
		return true;
	}
	if (!BATCH(eq, 0x4185a996))
		return false;
	for (i = 0; i < 30; i++)
		if (i != 14 && i != 15 && i != 18 && i != 19 &&
		    (cmd[7 + i] & 0x7fffffff) > 0x40000000)
			return false;
	return true;
}

/* Unsequenced native setters. Pin the complete three recording chains
 * including their all-ones sentinel, and both input type batches. */
static bool ua_ampeg_write(const u32 *cmd, unsigned int nw, u32 next)
{
	static const char * const cab[] = {
		"636b043963fda4282372540d41b54a1e1009a3f6b537be5d31bed39c5f04d54a",
		"47ceb304df2396a7688fe7dc2e21ae4616afff0ae0aad1474a365b8c333e7aec",
		"b24d0b05f420700878517dad48f0bcf1264e5db3b4107f01f7f987844297ca8f",
	};
	static const char * const type[] = {
		"940fbd3444dfa723b51cc19640ae08f1212a575e4f19423e6205fc4ea424c641",
		"334f6d0c1acb19962ccd80709f4d2ba2235dbef57029823bd1e90bfd0eb44c73",
	};
	static const struct ua_classic_span volume[] = { {10,421,5}, {10,436,5}, {10,471,1} };
	static const struct ua_classic_span tone[] = { {10,497,5}, {10,512,5}, {10,527,5}, {10,547,1} };

	switch (nw) {
	case 4:
		if (cmd[0] != 0x00140004 || cmd[2])
			return false;
		switch (cmd[1]) {
		case 0x0d000000:
			return !cmd[3] || cmd[3] == ONE;
		case 0x0d000001:
			return cmd[3] >= 0x3dcccccd && cmd[3] <= 0x41200000;
		case 0x0d000002:
			return cmd[3] >= 0x3c23d70a && cmd[3] <= ONE;
		}
		return false;
	case 8:
		return ua_ampeg_pinned(cmd, nw, type, ARRAY_SIZE(type));
	case 20:
		return BATCH(volume, ONE) && !cmd[14] && !cmd[15] && cmd[19] == ONE;
	case 28:
		/* Only two terms in the first tone block may exceed unity. */
		return ua_classic_batch(cmd, 8, tone, 1, 0x43800000, next) &&
		       (cmd[3] & 0x7fffffff) <= ONE && (cmd[4] & 0x7fffffff) <= 0x42900000 &&
		       (cmd[5] & 0x7fffffff) <= ONE && (cmd[7] & 0x7fffffff) <= ONE &&
		       ua_classic_batch(cmd + 8, 20, tone + 1, 3, ONE, next) &&
		       cmd[19] == ONE && !memchr_inv(cmd + 20, 0, 4 * sizeof(*cmd)) && cmd[27] == ONE;
	case 220:
		return ua_ampeg_pinned(cmd, nw, cab, ARRAY_SIZE(cab));
	}
	return false;
}

/* One native edit. The service validates full pre/post observations.
 * Most banks reserve two additional sequence numbers. Raw uses its
 * own counters, six per distortion edit and nine per gain edit.
 * Advance only on a successful, epoch-checked publication. */
static bool ua_classic_write(const struct ua_mkii_classic *p, const u32 *cmd,
			     unsigned int nw, bool live, u32 next, u32 *advance)
{
	if (nw < 4 || !next || next >= 0x7f800000 || (!live && p->id != 2181))
		return false;
	*advance = 3;
#ifdef UA_PRECISION_DIAGNOSTIC
	if (ua_precision_id(p->id))
		return ua_precision_write(p, cmd, nw, next);
#endif
	switch (p->id) {
	case 2248:
		*advance = 0;
		return ua_ampeg_write(cmd, nw, next);
	case 2121:
		return ua_grid_inflator(cmd, nw, next);
	case 2204:
		return ua_grid_envolution(cmd, nw, next);
	case 2169:
		return ua_grid_raw(cmd, nw, next, advance);
	case 2226:
		*advance = 0;
		return ua_grid_subsynth(cmd, nw, next);
	case 2091:
		return ua_moog_write(p, cmd, nw, next, advance);
	case 2222:
		*advance = 0;
		return ua_moogxl_write(cmd, nw);
	case 2064:
		return ua_grid_cs1(cmd, nw, next, advance);
	case 2066:
		return ua_grid_realverb(cmd, nw, next, advance, p->stereo);
	case 2153:
	case 2076:
	case 2077:
		return ua_grid_eq(p, cmd, nw, next, advance);
	case 2122:
		return ua_grid_tube(cmd, nw, next, advance, p->stereo);
	case 2080:
		return ua_neve_legacy_write(cmd, nw, next, advance, p->base ? p->base - 6 : p->input ? 4 : 0);
	case 2190:
		return ua_neve_write(cmd, nw, next, advance, p->base ? p->base - 6 : p->input ? 4 : 0);
	case 2054:
		/* Factory markers are 16. The first paired edit is 17, then steps of three. */
		return p->stereo && ua_mkii_1176_write(cmd, nw, 6) &&
		       cmd[161] == next && cmd[177] == next;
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
