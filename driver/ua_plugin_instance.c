// SPDX-License-Identifier: GPL-2.0-only
/*
 * Universal Audio Apollo — plug-in host: plug-in instances
 *
 * Copyright (c) 2026 apollo-linux contributors
 *
 * UA_IOCTL_PLUGIN_INSTANCE (ua_ioctl.h).  An instance belongs to the open
 * file that created it: closing the file takes it down, and so does the
 * device going away (review finding 2: the withdrawn overlay only revoked
 * logically, nothing was reclaimed).  There is no separate PREPARE session
 * (finding 12): CREATE is one operation under host->mutex, in this order:
 *   1. the device's authorization answer, fresh (ua_plugin_admit());
 *      nothing below happens unless it admits the plug-in;
 *   2. the modules, read from the store by hash and checked (catalog);
 *   3. the last teardown on the DSPs proven (fences);
 *   4. one placement on an owned, unquarantined DSP, in the same epoch as
 *      the answer (else -ESTALE);
 *   5. each module not resident there uploaded and acknowledged;
 *   6. the private rows zero-filled and linked (memspec), taken by the DSP.
 * F_START then writes parameters and starts the chain; SERVICE updates
 * parameters and reads back private rows on that instance. Any failure after
 * placement takes down what was placed; an outcome that cannot be proven
 * quarantines the DSP.
 */

#include <linux/delay.h>
#include <linux/errno.h>
#include <linux/mm.h>
#include <linux/slab.h>
#include <linux/uaccess.h>

#include "ua_apollo.h"
#include "ua_compat.h"
#include "ua_plugin_host.h"
#include "ua_mkii_classic.h"

/* UA_INSTANCE_BEGIN: the host tests build everything up to the end mark */

/* Ring words for UA_PLUGIN_CREATE_F_START (same as the input strips') */
#define UA_INST_CMD_SYNCH	0x001F0004	/* {.., in2 << 16 | in1, head, 0} */
#define UA_INST_CMD_INPUT	0x001E0004	/* {.., input, param, value} */
#define UA_INST_INPUT_ROUTE	7
#define UA_INST_INPUT_SPAN	8
#define UA_INST_SPAN_NONE	0x20
#define UA_INST_ROUTE_NONE	0x1ffff

struct ua_plugin_inst {
	struct list_head node;		/* host->instances (ua->lock) */
	struct ua_file *owner;
	u32 handle;
	u32 render_id;
	u64 epoch;
	unsigned int dsp;
	bool placed;			/* leases taken */
	bool loaded;			/* everything taken by the DSP */
	bool lost;			/* taken down by the host, or the DSP gone */
	bool started;			/* SYNCH'd on a DSP input (F_START) */
	bool route_pending;		/* START reserves its inputs before publication */
	u32 synch;			/* in1 | in2 << 16 */
	bool unison, analog_owned, unison_begun;
	struct ua_unison_image analog_base, analog_current, analog_rollback;
	bool strip_override;		/* reserves the retained plain strip */
	u32 strip_generation;
	const struct ua_mkii_classic *mkii_profile; /* exact pinned CREATE, immutable */
	u32 mkii_sequence; /* advances on confirmed writes only */
	struct ua_mkii_chain mkii_chain;
	u16 mkii_taps; /* per-handle taps, directory IDs and paired channel counts */
	u16 mkii_post_taps; /* physical route rechecked after START, before Direct */
	u32 mkii_raw_output; /* Raw advances its two gain banks separately from Distortion */
	u8 mkii_source; /* 1 MIC, 2 LINE, otherwise a non-input instance */
	u8 mkii_widths; /* post-START directory and effect widths */
	u8 mkii_ampeg_pages; /* acknowledged pre-START SERVICE pages on this handle */
#ifdef UA_BX20_DIAGNOSTIC
	u16 mkii_bx_step; /* completed staged writes and verified reads, owned by this handle */
	bool mkii_bx_wide; /* cold state is Center */
	bool mkii_bx_pan_pending; /* both markers and the final linked matrix are required */
#endif
	u8 mkii_bx_ack; /* BX 20 matrix and per-mix confirmations */
	u32 mkii_tap_words[2]; /* immutable full words from the staged command list */
	u32 scratch_base[UA_POOLS];	/* baseline shared by this DSP's claims */
	u32 scratch_need[UA_POOLS];	/* this chain's minimum scratch */
	bool scratch_claim;
	unsigned int n_res, n_priv;
	struct ua_cat_entry **res;	/* catalog references */
	struct ua_pool_lease *lease;	/* n_res modules, then n_priv rows */
	u8 *ident;			/* n_priv: one identity per private row */
	struct ua_memspec_row *rows;	/* immutable bounds and link ownership */
};

/* Remaining record delay in a paired Virtual recipe. Recognition permits
 * SYNCH validation, never CREATE without the exact stereo recipe pin.
 */
static int ua_mkii_stereo_delay(u32 id)
{
	switch (id) {
	case 2181: /* BX 20 */
		return 26;
	case 2067: /* EQP-1A Legacy */
	case 2076: /* Pultec-Pro Legacy */
	case 2077: /* Helios Type 69 Legacy */
		return 169;
	case 2130: /* LA-2A Collection */
		return 144;
	case 2091: /* Moog and SE share a title. SE overrides the delay below. */
	case 2120: /* 1176 Collection */
	case 2122: /* UA 610-B */
	case 2190: /* 88RS */
	case 2222: /* Moog XL */
		return 145;
	case 2169: /* Raw */
		return 156;
	case 2204: /* Envolution */
		return 178;
	case 2054: /* 1176LN Legacy */
#ifdef UA_PRECISION_DIAGNOSTIC
	case 2061: /* Precision Reflection Engine */
	case 2062: /* Precision Channel Strip */
	case 2063: /* Precision Delay Mod and Delay Mod L */
#endif
	case 2064: /* CS-1 */
	case 2066: /* RealVerb-Pro */
	case 2070: /* 1176SE Legacy */
	case 2075: /* LA-2A Legacy */
	case 2080: /* 88RS Legacy */
	case 2121: /* Inflator */
	case 2153: /* Maag EQ4 */
	case 2226: /* bx_subsynth */
	case 2248: /* Ampeg SVTVR Classic */
		return 200;
	default:
		return -1;
	}
}

static bool ua_mkii_stereo_synch(const struct ua_plugin_host *h, u32 synch)
{
	return h->mkii_live_insert && h->mkii_virtual == 4 &&
	       (synch == 0x00190018 || synch == 0x001b001a);
}

static unsigned int ua_mkii_units(const struct ua_plugin_inst *in)
{
	if (in->mkii_chain.count)
		return in->mkii_chain.count;
	return in->mkii_profile && in->mkii_profile->stereo ? 2 : 1;
}

static unsigned int ua_mkii_route_mask(const struct ua_plugin_inst *in)
{
	if (in->mkii_chain.count)
		return BIT(2 + 2 * in->mkii_chain.count) - 1;
	return in->mkii_profile && in->mkii_profile->stereo ? 127 : 15;
}

static bool ua_mkii_route_confirmed(const struct ua_plugin_inst *in)
{
#ifdef UA_BX20_DIAGNOSTIC
	if (in->render_id == 2181 && in->mkii_profile && in->mkii_profile->stereo &&
	    in->mkii_bx_step != ARRAY_SIZE(ua_bx20_pins))
		return false;
#endif
	return in->mkii_taps == ua_mkii_route_mask(in) &&
	       (in->render_id != 2248 || in->mkii_ampeg_pages == UA_AMPEG_PAGES);
}

/* One authoritative owner per physical strip, under ua->lock. */
static struct ua_plugin_inst *ua_mkii_input_owner(const struct ua_plugin_host *h,
						  unsigned int ch)
{
	struct ua_plugin_inst *in;

	if (!h || !h->mkii_live_inputs)
		return NULL;
	list_for_each_entry(in, &h->instances, node)
		if (in->mkii_source && (in->synch & 0xffff) == ch)
			return in;
	return NULL;
}

/* A confirmed route is attached to the physical strip, not to the
 * preamp's MIC/LINE relay. Keep its admitted source separate from
 * the current panel bits. A manual relay change is not a new grant. */
int ua_mkii_input_binding(const struct ua_plugin_host *h, unsigned int ch)
{
	const struct ua_plugin_inst *in = ua_mkii_input_owner(h, ch);

	if (h->mkii_failed || h->dsp[1].quarantined || h->xact_leaked)
		return -EIO;
	if (!in)
		return 0;
	if (in->lost || !in->owner || in->epoch != h->epoch)
		return -EIO;
	if (!in->placed || !in->loaded || !in->started || !ua_mkii_route_confirmed(in) ||
	    in->mkii_post_taps != ua_mkii_route_mask(in))
		return -EAGAIN;
	return in->mkii_source;
}

const char *ua_mkii_input_mode(const struct ua_plugin_host *h, unsigned int ch)
{
	const struct ua_plugin_inst *in;
	int binding = ua_mkii_input_binding(h, ch);

	if (binding <= 0)
		return binding == 0 ? "none" : binding == -EAGAIN ? "pending" : "unknown";
	in = ua_mkii_input_owner(h, ch);
	return in->mkii_profile->record ? "rec" : "mon";
}

/* Called only after the mailbox transaction verified both preamps twice.
 * source_busy excludes physical CREATE, START, SET and retirement through
 * the wait. Recheck health in case the client or hardware was lost. */
int ua_mkii_rebind_input(struct ua_plugin_host *h, unsigned int ch, int before, int after)
{
	lockdep_assert_held(&h->ua->lock);
	if (!h->ua->mkii_monitor.source_busy || before < 1 || before > 2 ||
	    after != 3 - before || ua_mkii_input_binding(h, ch) != before)
		return -EIO;
	ua_mkii_input_owner(h, ch)->mkii_source = after;
	return 0;
}

bool ua_mkii_input_busy(const struct ua_plugin_host *h, unsigned int ch, bool direct)
{
	const struct ua_plugin_inst *in = ua_mkii_input_owner(h, ch);

	/* A physical source change never blocks Direct-off or removal. */
	return in && (!direct || !in->started || in->mkii_post_taps != ua_mkii_route_mask(in) ||
		      ua_mkii_input_source(h->ua, ch, false) != in->mkii_source);
}

/* Only one staged instance may exist, even with multiple lanes free.
 * Derive capacity and START from the live handles under ua->lock. Never
 * let the survivor's readbacks confirm a replacement. */
u64 ua_mkii_multi_ops(const struct ua_plugin_host *h)
{
	const struct ua_plugin_inst *in;
	u64 ops = h->n_instances ? UA_PLUGIN_OP_SERVICE | UA_PLUGIN_OP_DESTROY : 0;
	unsigned int occupied = 0;
	bool staged = false;

	if ((h->mkii_virtual != 2 && h->mkii_virtual != 4) ||
	    !h->mkii_live_insert || h->n_instances > h->mkii_virtual)
		return 0;
	list_for_each_entry(in, &h->instances, node) {
		if (!in->placed || !in->loaded || !in->owner || in->lost ||
		    in->epoch != h->epoch || (in->started && !ua_mkii_route_confirmed(in)))
			return 0;
		occupied += ua_mkii_units(in);
		if (in->started)
			continue;
		if (staged)
			return 0;
		staged = true;
		if (ua_mkii_route_confirmed(in))
			ops |= UA_PLUGIN_OP_START;
	}
	if (occupied > h->mkii_virtual)
		return 0;
	if (!staged && occupied < h->mkii_virtual)
		ops |= UA_PLUGIN_OP_BOARD_QUERY | UA_PLUGIN_OP_CREATE;
	return ops;
}

/* Both operations need a free channel. CREATE also checks the requested inputs. */
bool ua_mkii_insert_available(const struct ua_plugin_host *h)
{
	return h->mkii_virtual > 1 ? !!(ua_mkii_multi_ops(h) & UA_PLUGIN_OP_CREATE) :
				    !h->n_instances;
}

static bool ua_mkii_virtual_synch(const struct ua_plugin_host *h, u32 synch)
{
	/* Only separately pinned stereo profiles may override the mono sentinel. */
	return (h->mkii_virtual == 1 || h->mkii_virtual == 2 || h->mkii_virtual == 4) &&
	       synch >= 0x00200018 && synch < 0x00200018U + h->mkii_virtual;
}

static bool ua_mkii_input_synch(const struct ua_plugin_host *h, u32 synch)
{
	return h->mkii_live_inputs && h->mkii_live_direct && h->mkii_live_insert &&
	       h->mkii_virtual == 4 && (synch == 0x00200000 || synch == 0x00200001);
}

static bool ua_mkii_instance_synch(const struct ua_plugin_host *h,
				    const struct ua_plugin_inst *in)
{
	if (in->mkii_profile && in->mkii_profile->input)
		return in->mkii_source && ua_mkii_input_synch(h, in->synch);
	return in->mkii_profile && in->mkii_profile->stereo ?
		ua_mkii_stereo_synch(h, in->synch) : ua_mkii_virtual_synch(h, in->synch);
}

static bool ua_mkii_instance_confirmed(const struct ua_plugin_host *h,
				       const struct ua_plugin_inst *in)
{
	return h->mkii_virtual > 1 ? ua_mkii_route_confirmed(in) : ua_mkii_insert_confirmed(h);
}

/* ua->lock held; generic ALSA/ioctl/raw writes cannot cross an owned lane. */
bool ua_instances_analog_conflict(struct ua_device *ua, unsigned int index, u32 mask)
{
	struct ua_plugin_host *h = ua->host;
	struct ua_plugin_inst *in;
	if (!h || h->analog_write || index >= UA_UNISON_SETTINGS)
		return false;
	if (h->analog_block[index] & mask)
		return true;
	list_for_each_entry (in, &h->instances, node)
		if (in->analog_owned && (in->analog_base.mask[index] & mask))
			return true;
	return false;
}

static void ua_inst_analog_failed(struct ua_device *ua, struct ua_plugin_inst *in, int ret)
{
	unsigned int i;
	for (i = 0; i < UA_UNISON_SETTINGS; i++)
		ua->host->analog_block[i] |= in->analog_base.mask[i];
	in->analog_owned = false;
	ua_plugin_quarantine(ua, in->dsp, "Unison analog completion unproven", ret);
}

/* Original pre-insert PGA0 and 80ms. CUSTOM remains an explicit later journal
 * after userspace has resumed the original worker and activated the graph. */
static int ua_inst_analog_bootstrap(struct ua_device *ua, struct ua_plugin_inst *in, u32 *seq)
{
	u32 words[6], input[2] = {in->synch & 0xffff, in->synch >> 16};
	unsigned int k, nw = 0;
	int ret;
	for (k = 0; k < 2; k++) {
		if (input[k] == UA_INST_SPAN_NONE)
			continue;
		words[nw++] = input[k];
		words[nw++] = 6u; /* GainC */
		words[nw++] = 0u;
	}
	mutex_lock(&ua->lock);
	ret = (in->lost || !in->analog_owned || ua->host->epoch != in->epoch ||
	       !ua_plugin_dsp_admitted(ua, in->dsp))
		  ? -ESTALE
		  : 0;
	if (!ret)
		ret = ua_unison_patch_locked(ua, &in->analog_current, words, nw);
	mutex_unlock(&ua->lock);
	if (!ret)
		ret = ua_unison_drain(ua, in->epoch, seq);
	if (!ret)
		msleep(80);
	mutex_lock(&ua->lock);
	if (!ret &&
	    (in->lost || ua->host->epoch != in->epoch || !ua_plugin_dsp_admitted(ua, in->dsp)))
		ret = -ESTALE;
	if (ret)
		ua_inst_analog_failed(ua, in, ret);
	mutex_unlock(&ua->lock);
	return ret;
}

/* Route retirement must be acknowledged before ordinary analog restoration. */
static int ua_inst_analog_restore(struct ua_device *ua, struct ua_plugin_inst *in, int ret)
{
	bool owns;
	mutex_lock(&ua->lock);
	owns = in->analog_owned;
	if (owns && !ret && in->lost)
		ret = -ESTALE;
	mutex_unlock(&ua->lock);
	if (owns && !ret)
		ret = ua_unison_restore(ua, in->epoch, &in->analog_base);
	mutex_lock(&ua->lock);
	if (owns && ret)
		ua_inst_analog_failed(ua, in, ret);
	else if (owns) {
		ua_unison_set_owned_locked(ua, in->synch, false);
		in->analog_owned = false;
	}
	mutex_unlock(&ua->lock);
	return ret;
}

static void ua_inst_free(struct ua_device *ua, struct ua_plugin_inst *in)
{
	unsigned int i;

	for (i = 0; in->res && i < in->n_res; i++)
		if (in->res[i])
			ua_catalog_put(ua, in->res[i]);
	kfree(in->res);
	kfree(in->lease);
	kfree(in->ident);
	kfree(in->rows);
	kfree(in);
}

/*
 * Scratch is shared by sequential chains on a DSP. Every claimant retains
 * the same pre-chain baseline; releasing any claimant recomputes the maximum
 * over the survivors. A previous-value stack is unsafe for out-of-order close.
 * ua->lock held, and host->mutex serializes placement and retirement.
 */
static void ua_inst_scratch_restore(struct ua_plugin_host *h,
                                    struct ua_plugin_inst *in)
{
	struct ua_pool_owner *o = h->dsp[in->dsp].pools;
	struct ua_plugin_inst *other;
	u32 need[UA_POOLS];
	unsigned int p;

	if (!in->scratch_claim)
		return;
	in->scratch_claim = false;
	if (!o)
		return;
	memcpy(need, in->scratch_base, sizeof(need));
	list_for_each_entry(other, &h->instances, node)
		if (other->dsp == in->dsp && other->scratch_claim)
			for (p = 1; p < UA_POOLS; p++)
				need[p] = max_t(u32, need[p], other->scratch_need[p]);
	/* These are only reductions from already-reserved scratch. */
	for (p = 1; p < UA_POOLS; p++)
		ua_pool_set_scratch(o, p, need[p]);
}

/* Claim the maximum scratch before placing any rows; nothing is sent to DSP. */
static int ua_inst_scratch_raise(struct ua_plugin_host *h,
                                 struct ua_plugin_inst *in,
                                 const u32 need[UA_POOLS])
{
	struct ua_pool_owner *o = h->dsp[in->dsp].pools;
	struct ua_plugin_inst *other;
	struct ua_pool_usage u[UA_POOLS];
	unsigned int p;
	int ret;

	if (!o)
		return -ENODEV;
	ret = ua_pool_read_usage(o, u);
	if (ret)
		return ret;
	for (p = 1; p < UA_POOLS; p++)
		in->scratch_base[p] = u[p].scratch_words;
	list_for_each_entry(other, &h->instances, node)
		if (other->dsp == in->dsp && other->scratch_claim) {
			memcpy(in->scratch_base, other->scratch_base,
			       sizeof(in->scratch_base));
			break;
		}
	memcpy(in->scratch_need, need, sizeof(in->scratch_need));
	in->scratch_claim = true;
	for (p = 1; p < UA_POOLS; p++) {
		if (need[p] <= u[p].scratch_words)
			continue;
		ret = ua_pool_set_scratch(o, p, need[p]);
		if (ret) {
			ua_inst_scratch_restore(h, in);
			return ret;
		}
	}
	return 0;
}

/*
 * Take @in off its DSP (ua->lock held): the modules whose last hold it
 * had are released on the DSP, everything goes back to the ledger.  With
 * @send the release words are published as the DSP's fence (no wait);
 * without, or when the DSP is not the host's any more, nothing is sent.
 * Returns 1 for a published fence, 0 for no work, or a retirement error.
 */
static int ua_inst_unplace(struct ua_device *ua,
			   struct ua_plugin_inst *in, bool send, bool restore)
{
	struct ua_plugin_host *h = ua->host;
	struct ua_host_dsp *d = &h->dsp[in->dsp];
	struct ua_xact *x = NULL;
	unsigned int i, rels = 0;
	bool stops;
	int ret = 0;

	if (h->mkii_insert_id && h->mkii_virtual <= 1) {
		h->mkii_started = false;
		h->mkii_taps = 0;
		h->mkii_service_gen = 0;
	}
	if (!in->placed)
		return 0;
	in->placed = false;
	if (!d->pools)
		return 0;		/* the ledger went with the DSP */
	if (send && ua_plugin_dsp_admitted(ua, in->dsp)) {
		x = ua_xact_alloc(in->dsp, 0);
		if (!x)
			ret = -ENOMEM;
	} else if (restore && in->started && !in->lost) {
		ret = -ESTALE;
	}
	if (x)
		x->epoch = in->epoch;
	/* a started instance stops before anything of it is released */
	if (x && in->started && !in->lost)
		ua_xact_inline(x, UA_INST_CMD_SYNCH, in->synch, 0, 0);
	stops = x && in->started && !in->lost;
	if (stops && restore && in->strip_override)
		ret = ua_strips_restore(ua, x, in->synch, in->strip_generation);
	in->started = false;
	for (i = 0; i < in->n_res; i++) {
		struct ua_cat_entry *e = in->res[i];
		bool last = false;

		if (!in->lease[i].cookie)
			continue;
		ua_pool_release_last(d->pools, &in->lease[i], &last);
		memset(&in->lease[i], 0, sizeof(in->lease[i]));
		if (!last || e->res[in->dsp].state == UA_RES_NONE)
			continue;
		if (x && e->res[in->dsp].state == UA_RES_RESIDENT &&
		    e->res[in->dsp].epoch == h->epoch) {
			ua_release_build(x, &e->info);
			rels++;
		}
		e->res[in->dsp].state = UA_RES_NONE;
	}
	ua_plugin_unplace(ua, in->dsp, in->lease + in->n_res, in->n_priv);
	memset(in->lease + in->n_res, 0, in->n_priv * sizeof(*in->lease));
	ua_inst_scratch_restore(h, in);
	if (ret) {
		if (x)
			ua_xact_discard(ua, x);
		ua_plugin_quarantine(ua, in->dsp, "plug-in retirement unproven", ret);
		return ret;
	}
	if (!x)
		return 0;
	if (!rels && !stops) {
		ua_xact_discard(ua, x);
		return 0;
	}
	ret = ua_plugin_publish_now(ua, x);
	if (ret) {
		ua_plugin_quarantine(ua, in->dsp,
				     "a plug-in teardown could not be sent", ret);
		return ret;
	}
	d->releases += rels;
	ua_plugin_fence_set(ua, in->dsp, x);
	return 1;	/* A stop-only transaction still needs its fence proved. */
}

/**
 * ua_instances_teardown - take every instance down (reconnect, rate change)
 * @ua: device (ua->lock held)
 * @why: for the log
 *
 * Their handles stay until DESTROY or close, and answer -ESTALE.
 */
void ua_instances_teardown(struct ua_device *ua, const char *why)
{
	struct ua_plugin_host *h = ua->host;
	struct ua_plugin_inst *in;
	unsigned int n = 0;

	lockdep_assert_held(&ua->lock);
	list_for_each_entry(in, &h->instances, node) {
		if (in->lost)
			continue;
		/* Device teardown cannot change a live route on behalf of its
		 * owner. Loss invalidates the ledger without a new doorbell. */
		if (h->mkii_live_insert) {
			h->mkii_failed = true;
			ua_plugin_quarantine(ua, in->dsp, "live lease invalidated", -ESTALE);
		}
		ua_inst_unplace(ua, in, !h->mkii_live_insert, false);
		if (in->analog_owned)
			ua_inst_analog_failed(ua, in, -ESTALE);
		in->lost = true;
		in->loaded = false;
		n++;
	}
	if (n)
		dev_info(&ua->pdev->dev,
			 "plug-in host: %u instance(s) taken down (%s)\n", n, why);
}

/* Rebuild must not free the plain strip a pending/running insert will restore. */
bool ua_instances_strips_busy(struct ua_device *ua)
{
	struct ua_plugin_inst *in;

	lockdep_assert_held(&ua->lock);
	list_for_each_entry(in, &ua->host->instances, node)
		if (in->placed && in->strip_override && !in->lost)
			return true;
	return false;
}

/* DSP @dsp is no longer the host's (ua->lock): its instances are gone */
void ua_instances_dsp_gone(struct ua_device *ua, unsigned int dsp)
{
	struct ua_plugin_host *h = ua->host;
	struct ua_plugin_inst *in;

	list_for_each_entry(in, &h->instances, node) {
		if (in->dsp != dsp || !in->placed)
			continue;
		if (h->mkii_insert_id) {
			h->mkii_started = false;
			h->mkii_taps = 0;
			h->mkii_service_gen = 0;
			h->mkii_failed = true;
		}
		if (in->analog_owned)
			ua_inst_analog_failed(ua, in, -ESTALE);
		/* the ledger is about to go: forget the leases, send nothing */
		memset(in->lease, 0, (in->n_res + in->n_priv) * sizeof(*in->lease));
		in->placed = false;
		in->scratch_claim = false;
		in->loaded = false;
		in->lost = true;
	}
}

static struct ua_plugin_inst *ua_inst_find(struct ua_plugin_host *h,
					   struct ua_file *uf, u32 handle)
{
	struct ua_plugin_inst *in;

	list_for_each_entry(in, &h->instances, node)
		if (in->owner == uf && in->handle == handle)
			return in;
	return NULL;
}

/*
 * Are the private rows one valid descriptor (pools, sizes, flags, links
 * inside their targets)?  Checked with placeholder addresses: the real
 * ones come from the ledger.
 */
static int ua_inst_check_rows(const struct ua_memspec_row *rows,
			      unsigned int n)
{
	static const unsigned int desc[1] = { 0 };
	u32 *addr, *words;
	unsigned int i;
	int ret = -EINVAL;

	for (i = 0; i < n; i++)
		if (rows[i].dwords > 0x1000000)
			return -EINVAL;
	if (n == 1)
		return rows[0].link == 0xffffffff && rows[0].pool >= 1 &&
		       rows[0].pool <= 3 && rows[0].dwords &&
		       (rows[0].flags == 0 || rows[0].flags == 2) ? 0 : -EINVAL;
	addr = kcalloc(n, sizeof(*addr), GFP_KERNEL);
	words = kcalloc(2 * n, sizeof(*words), GFP_KERNEL);
	if (addr && words)
		ret = ua_memspec_compile(rows, n, desc, 1, addr, words) < 0 ?
		      -EINVAL : 0;
	else
		ret = -ENOMEM;
	kfree(addr);
	kfree(words);
	return ret;
}

/* Does a row link into word @w of row @r (a pointer the memspec owns)? */
static bool ua_inst_link_word(const struct ua_memspec_row *rows,
			      unsigned int n, unsigned int r, u32 w)
{
	unsigned int j;

	for (j = 1; j < n; j++)
		if (rows[j].link != 0xffffffff && rows[j].link >> 24 == r &&
		    (rows[j].link & 0xffffff) == w)
			return true;
	return false;
}

/*
 * Are the F_START parameter commands UA's WRITEs, each inside its row and
 * clear of every linked word (see ua_ioctl.h)?  Returns the number of
 * commands, or -EINVAL.
 */
static int ua_inst_check_cmds(const struct ua_memspec_row *rows,
			      unsigned int n_rows, const u32 *c,
			      unsigned int nw)
{
	unsigned int i = 0, k, cmds = 0;

	while (i < nw) {
		u32 len = c[i] & 0xffff, row, word, mask, pos;

		if (c[i] >> 16 != UA_PLUGIN_CMD_WRITE || len < 4 ||
		    len > nw - i)
			return -EINVAL;
		row = c[i + 1] >> 24;
		word = c[i + 1] & 0xffffff;
		mask = c[i + 2];
		if (row >= n_rows || word >= rows[row].dwords ||
		    len - 3 + hweight32(mask) > rows[row].dwords - word)
			return -EINVAL;
		for (k = 0, pos = word; k < len - 3; k++, pos++) {
			while (pos > word && pos - word - 1 < 32 &&
			       (mask >> (pos - word - 1)) & 1)
				pos++;
			if (ua_inst_link_word(rows, n_rows, row, pos))
				return -EINVAL;
		}
		i += len;
		cmds++;
	}
	return cmds;
}

/* Recover the original head directory from checked initialization WRITEs.
 * No caller-provided license list can omit a directory member. Head word 5
 * is the sub count; each pointer/ID pair begins at word 6. The first sub is
 * the built-in Mic strip (an analog input) or Input Strip (a Virtual input),
 * followed by at most four licensed effects, or (UNISON) a licensed
 * integrated header followed by zero to four effects.  @carrier: the strip
 * the instance replaces must run (0x846 Mic, also for UNISON and a plain
 * START; 0x83E Input), checked against the inputs at CREATE.
 */
static int ua_inst_chain_ids(const struct ua_memspec_row *rows, unsigned int nr,
			     const u32 *cmd, unsigned int nw, bool chain, bool unison,
			     u32 primary, u32 ids[5], unsigned int *nids, u32 *carrier)
{
	u32 head[16] = {0};
	u8 seen[16] = {0};
	unsigned int i, k, pos, len, n, j, links, first = unison ? 0 : 1;

	*nids = 0;
	*carrier = 0x846;
	for (i = 0; i < nw; i += len) {
		len = cmd[i] & 0xffff;
		if (cmd[i + 1] >> 24)
			continue;
		pos = cmd[i + 1] & 0xffffff;
		for (k = 0; k < len - 3; k++, pos++) {
			while (pos > (cmd[i + 1] & 0xffffff) &&
			       pos - (cmd[i + 1] & 0xffffff) - 1 < 32 &&
			       (cmd[i + 2] >> (pos - (cmd[i + 1] & 0xffffff) - 1)) & 1)
				pos++;
			if (pos < ARRAY_SIZE(head)) {
				if (seen[pos] && (pos == 0 || pos == 5 ||
						 (pos >= 7 && (pos & 1))))
					return -EINVAL;
				seen[pos] = 1;
				head[pos] = cmd[i + 3 + k];
			}
		}
	}
	if (!chain)
		return seen[5] && head[5] > 2 ? -EOPNOTSUPP : 0;
	n = head[5];
	if (!seen[0] || head[0] != 0x40000000 || !seen[5] ||
	    n < (unison ? 1 : 2) || n > 5 ||
	    rows[0].pool != 1 || rows[0].dwords != 6 + 2 * n ||
	    !seen[7] || (!unison && head[7] != 0x846 && head[7] != 0x83e))
		return -EINVAL;
	if (!unison)
		*carrier = head[7];
	for (i = 0; i < n; i++) {
		if (!seen[7 + 2 * i])
			return -EINVAL;
		links = 0;
		for (j = 1; j < nr; j++)
			if (rows[j].link == 6 + 2 * i)
				links++;
		if (links != 1)
			return -EINVAL;
		if (i >= first) {
			if (head[7 + 2 * i] < UA_BOARD_QUERY_BASE ||
			    head[7 + 2 * i] >= UA_BOARD_QUERY_BASE + UA_BOARD_QUERY_WORDS)
				return -EACCES;
			ids[i - first] = head[7 + 2 * i];
		}
	}
	if (ids[0] != primary)
		return -EINVAL;
	*nids = n - first;
	return 0;
}

/* native_chain_composer replaces the Mic rows with an Input Strip and
 * four retained delay buffers. The plain strip's 256-word buffers are
 * independent. No extra pointers into either carrier or effect header. */
static bool ua_mkii_virtual_rows(const struct ua_memspec_row *rows, unsigned int nr)
{
	static const struct ua_memspec_row carrier[] = {
		{ 1, 10, 0xffffffff, 0 },
		{ 1, 30, 6, 0 },
		{ 3, 2048, 0x0100000e, 2 },
		{ 3, 2048, 0x0100000f, 2 },
		{ 3, 2048, 0x01000006, 2 },
		{ 3, 2048, 0x01000007, 2 },
	};
	unsigned int i;

	if (nr <= ARRAY_SIZE(carrier) || memcmp(rows, carrier, sizeof(carrier)) ||
	    rows[6].link != 8 || rows[6].dwords < 5)
		return false;
	for (i = 7; i < nr; i++)
		if (rows[i].link < 0x06000005)
			return false;
	return true;
}

/* Pultec EQP-1A Legacy shares the control banks at rows 10 and 13.
 * Only the final state row grows for stereo. Never expose it to SERVICE. */
static bool ua_mkii_pultec_rows(const struct ua_memspec_row *rows, unsigned int nr, bool stereo)
{
	const struct ua_memspec_row state = { 1, stereo ? 130 : 66, 0x06000010, 2 };
	static const struct ua_memspec_row effect[] = {
		{ 1, 26, 8, 0 }, { 1, 14, 0x06000009, 2 },
		{ 1, 2, 0x0600000a, 2 }, { 2, 2, 0x0600000b, 2 },
		{ 1, 11, 0x0600000c, 0 }, { 1, 24, 0x0600000d, 2 },
		{ 2, 24, 0x0600000e, 2 }, { 1, 33, 0x0600000f, 0 },
	};

	return nr == 6 + ARRAY_SIZE(effect) + 1 && !memcmp(rows + 6, effect, sizeof(effect)) &&
	       !memcmp(rows + nr - 1, &state, sizeof(state));
}

static bool ua_mkii_pultec_read(unsigned int row, u32 word, unsigned int nr)
{
	return (row == 10 && word == 7 && nr == 4) ||
	       (row == 13 && ((word == 7 && nr == 16) || (word == 23 && nr == 2) ||
			      (word == 32 && nr == 1)));
}

/* After ua_inst_check_cmds(), require the native unmasked batch in order.
 * Equal sequence words surround a single update. Power is a dry/wet pair,
 * EQ is a reserved zero and sixteen finite coefficients of magnitude <= 1. */
static bool ua_mkii_pultec_write(const u32 *cmd, unsigned int nw, u32 next)
{
	unsigned int i;

	if ((nw != 16 && nw != 28) || next >= 0x7f800000 ||
	    cmd[3] != next || cmd[nw - 1] != next)
		return false;
	if (nw == 16) {
		for (i = 0; i < 4; i++)
			if (cmd[4 * i] != 0x00140004 || cmd[4 * i + 1] != 0x0a000007 + i ||
			    cmd[4 * i + 2])
				return false;
		return (!cmd[7] && cmd[11] == 0x3f800000) ||
		       (cmd[7] == 0x3f800000 && !cmd[11]);
	}
	if (cmd[0] != 0x00140004 || cmd[1] != 0x0d000007 || cmd[2] ||
	    cmd[4] != 0x00140014 || cmd[5] != 0x0d000008 || cmd[6] || cmd[7] ||
	    cmd[24] != 0x00140004 || cmd[25] != 0x0d000020 || cmd[26])
		return false;
	for (i = 8; i < 24; i++)
		if ((cmd[i] & 0x7fffffff) > 0x3f800000)
			return false;
	return true;
}

static unsigned int ua_mkii_effect_row(const struct ua_plugin_host *h)
{
	return h->mkii_virtual ? 6 : 10;
}

/* The bench accepts a complete staged recipe. ua_inst_check_cmds()
 * already checked bounds and links. Apply the masked writes in order just
 * to channel counts, record taps and the Pultec control banks.
 * The private rows start zero-filled.
 * The effect follows the Mic (row 10) or Input (row 6) strip. */
static bool ua_mkii_insert_recipe(const struct ua_memspec_row *rows, unsigned int nr,
				const u32 *cmd, unsigned int nw,
				const struct ua_plugin_host *h,
				const struct ua_mkii_classic *profile, u32 taps[2])
{
	u32 fields[3][20] = {};
	u32 id = profile ? profile->id : h->mkii_insert_id;
	bool pultec = h->mkii_virtual && id == 2067 && !(profile && profile->input);
	u32 width = profile && profile->stereo ? 2 : 1;
	u32 power[4] = {}, eq[26] = {};
	bool input = profile && profile->input;
	const struct ua_mkii_member *member = input && nr > 10 ? ua_mkii_member(id, nr - 10) : NULL;
	bool record = input ? profile->record : h->mkii_record;
	unsigned int effect = input ? 10 : ua_mkii_effect_row(h);
	unsigned int i, len;

	if (nr <= effect || rows[1].link != 6 || rows[effect].link != 8 ||
	    (input && (!h->mkii_live_inputs || width != 1 ||
		       !member || nr != 10u + member->rows)) ||
	    (!input && h->mkii_virtual && !ua_mkii_virtual_rows(rows, nr)) ||
	    (pultec && !ua_mkii_pultec_rows(rows, nr, width == 2)))
		return false;
	for (i = 0; i < nw; i += len) {
		u32 row = cmd[i + 1] >> 24, pos = cmd[i + 1] & 0xffffff;
		u32 k, mask = cmd[i + 2];

		len = cmd[i] & 0xffff;
		if (row != 0 && row != 1 && row != effect &&
		    !(pultec && (row == 10 || row == 13)))
			continue;
		for (k = 3; k < len; k++) {
			if (pultec && (row == 10 || row == 13)) {
				if (row == 10 && pos >= 7 && pos <= 10)
					power[pos - 7] = cmd[i + k];
				if (row == 13 && pos >= 7 && pos <= 32)
					eq[pos - 7] = cmd[i + k];
			} else if (pos < ARRAY_SIZE(fields[0])) {
				fields[row == effect ? 2 : row][pos] = cmd[i + k];
			} else {
				break;
			}
			pos++;
			while (mask & 1) {
				pos++;
				mask >>= 1;
			}
			mask >>= 1;
		}
	}
	if (pultec) {
		/* Factory Power is on. Validate the update fields (Power 7–10,
		 * EQ 7–24 and 32) against the later SERVICE bounds. */
		if (power[0] != 13 || power[1] || power[2] != 0x3f800000 ||
		    power[3] != 13 || eq[0] != 12 || eq[1] || eq[25] != 12)
			return false;
		for (i = 2; i < 18; i++)
			if ((eq[i] & 0x7fffffff) > 0x3f800000)
				return false;
	}
	for (i = 0; i < 3; i++) {
		/* The last pinned Ampeg page sets the effect width. The
		 * carrier rows already have their final widths at CREATE. */
		u32 initial = id == 2248 && i == 2 ? 1 : width;

		if (fields[i][1] != initial || fields[i][2] != initial)
			return false;
	}
	if (width == 2) {
		int delay = ua_mkii_stereo_delay(id);

		/* Only the exact SE recipe has no filter latency. */
		if (id == 2091 && profile && profile->moog_se)
			delay = 200;
		if (delay < 0 || fields[1][16] != (u32)delay || fields[2][4] != 4 ||
		    (id == 2067 && (!pultec || fields[2][19] != 128)))
			return false;
	}
	if (h->mkii_virtual &&
	    (fields[0][4] != 0x22 || fields[1][0] != 0x40000000 ||
	     fields[1][5] != (profile && id == 2181 ? 2048 : 256) ||
	     fields[1][8] || fields[1][16] > 200))
		return false;
	taps[0] = fields[1][4];
	taps[1] = fields[2][4];
	/* Only the printed path consumes the recording delay budget. */
	if (input && (fields[1][16] != 200u - (record ? member->latency : 0) ||
		      taps[1] != (record ? 4 : 0)))
		return false;
	return taps[0] == (record ? 0 : 4) && taps[1] != 0xffcccccc &&
	       !!(taps[1] & 4) == record;
}

/* Once staged, only effect parameters may change. The effect header,
 * carrier, record tap and complete routing directory stay immutable. */
static bool ua_mkii_effect_write(const u32 *cmd, unsigned int nw, unsigned int effect)
{
	unsigned int i;

	for (i = 0; i < nw; i += cmd[i] & 0xffff)
		if (cmd[i + 1] < ((effect << 24) | 5))
			return false;
	return true;
}

/* Both pinned 1176LN Legacy widths use the same private layout.
 * The physical carrier has four more rows than a Virtual strip.
 * The two four-word buffers are state, never control destinations. */
static bool ua_mkii_1176_live(const struct ua_plugin_host *h, const struct ua_plugin_inst *in)
{
	static const struct ua_memspec_row effect[] = {
		{ 1, 66, 8, 0 },
		{ 2, 4, 0x06000014, 2 }, { 1, 4, 0x06000015, 2 },
		{ 1, 5, 0x0600003c, 0 }, { 1, 30, 0x06000040, 0 },
		{ 1, 18, 0x06000041, 0 },
	};

	unsigned int i, base = in->mkii_source ? 10 : 6;

	if (in->render_id != 2054 || in->dsp != 1 || !in->strip_override ||
	    !in->started || !ua_mkii_instance_synch(h, in) ||
	    in->n_priv != base + ARRAY_SIZE(effect))
		return false;
	for (i = 0; i < ARRAY_SIZE(effect); i++) {
		struct ua_memspec_row expected = effect[i];

		if (i)
			expected.link += (base - 6) << 24;
		if (memcmp(in->rows + base + i, &expected, sizeof(expected)))
			return false;
	}
	return true;
}

struct ua_1176_span {
	u8 row, word, count;
};

/* The meter is row 6 word 45. The remaining reads are the native
 * coefficient checks before and after each update. */
static bool ua_mkii_1176_read(unsigned int row, u32 word, unsigned int nr, bool meter)
{
	static const struct ua_1176_span reads[] = {
		{ 6, 14, 4 }, { 6, 19, 1 }, { 6, 24, 1 }, { 6, 29, 13 },
		{ 6, 46, 5 }, { 6, 53, 3 }, { 6, 58, 2 }, { 9, 3, 2 },
		{ 10, 3, 3 }, { 10, 7, 16 }, { 10, 23, 7 },
		{ 11, 3, 3 }, { 11, 7, 11 },
	};
	unsigned int i;

	if (meter && row == 6 && word == 45 && nr == 1)
		return true;
	for (i = 0; i < ARRAY_SIZE(reads); i++)
		if (row == reads[i].row && word == reads[i].word && nr == reads[i].count)
			return true;
	return false;
}

/* After ua_inst_check_cmds() has checked all bounds and links, accept only
 * the complete native coefficient update, in order, without skips. No
 * header, pointer, tap, meter, carrier or signal buffer is writable. */
static bool ua_mkii_1176_write(const u32 *cmd, unsigned int nw, unsigned int base)
{
	static const struct ua_1176_span update[] = {
		{ 6, 24, 1 }, { 6, 29, 1 }, { 6, 30, 1 }, { 6, 31, 1 },
		{ 6, 32, 1 }, { 6, 33, 1 }, { 6, 34, 1 }, { 6, 35, 1 },
		{ 6, 36, 1 }, { 6, 37, 1 }, { 6, 38, 1 }, { 6, 39, 1 },
		{ 6, 40, 1 }, { 6, 41, 1 }, { 6, 46, 1 }, { 6, 47, 1 },
		{ 6, 48, 1 }, { 6, 49, 1 }, { 6, 50, 1 }, { 6, 53, 1 },
		{ 6, 54, 1 }, { 6, 55, 1 }, { 6, 58, 1 }, { 6, 59, 1 },
		{ 9, 0, 5 }, { 10, 0, 30 }, { 11, 0, 18 },
		{ 6, 14, 1 }, { 6, 15, 1 }, { 6, 16, 1 }, { 6, 17, 1 }, { 6, 19, 1 },
	};
	unsigned int i, k, pos = 0;

	for (i = 0; i < ARRAY_SIZE(update); i++) {
		unsigned int len = update[i].count + 3;

		if (len > nw - pos || (cmd[pos] & 0xffff) != len || cmd[pos + 2] ||
		    cmd[pos + 1] != (((update[i].row + base - 6) << 24) | update[i].word))
			return false;
		for (k = 3; k < len; k++)
			if ((cmd[pos + k] & 0x7f800000) == 0x7f800000)
				return false;
		pos += len;
	}
	return pos == nw;
}

/* Topology changes require a freshly admitted allocation, never SERVICE. */
static bool ua_inst_writes_directory(const u32 *cmd, unsigned int nw)
{
	unsigned int i, k, pos, word, len;

	for (i = 0; i < nw; i += len) {
		len = cmd[i] & 0xffff;
		if (cmd[i + 1] >> 24)
			continue;
		word = cmd[i + 1] & 0xffffff;
		for (k = 0, pos = word; k < len - 3; k++, pos++) {
			while (pos > word && pos - word - 1 < 32 &&
			       (cmd[i + 2] >> (pos - word - 1)) & 1)
				pos++;
			if (pos == 0 || pos == 5 || (pos >= 7 && (pos & 1)))
				return true;
		}
	}
	return false;
}

/*
 * A module with the same id and architecture but other bytes than one the
 * host already uses (the strips' or another instance's): the DSP knows a
 * resource by its id, so the two cannot both be there.  (ua->lock)
 */
static bool ua_inst_conflicts(struct ua_plugin_host *h,
			      const struct ua_cat_entry *e)
{
	const struct ua_cat_entry *o;

	list_for_each_entry(o, &h->catalog, node)
		if (o != e && o->users && o->info.id == e->info.id &&
		    o->info.arch == e->info.arch)
			return true;
	return false;
}

/* Is the instance's set uploadable (kinds, architectures, duplicates)? */
static int ua_inst_check_set(struct ua_plugin_inst *in)
{
	unsigned int i, j;

	for (i = 0; i < in->n_res; i++) {
		const struct ua_bill_info *b = &in->res[i]->info;

		/* SDK LoadPlugin maps kinds 0..3 directly to their pools;
		 * kind 4 maps to pool 1. Nonzero pools use the DATA path.
		 * Kind 3 is qualified for ordinary, non-overwritable records.
		 */
		if (b->kind > 4 || (b->kind == 3 && b->flags))
			return -EOPNOTSUPP;
		/* the Apollo's DSPs take architecture 0 and 2 records */
		if (b->arch == 1)
			return -EINVAL;
		for (j = 0; j < i; j++) {
			const struct ua_bill_info *c = &in->res[j]->info;

			if (in->res[j] == in->res[i])
				return -EINVAL;
			if (c->id == b->id && c->arch == b->arch)
				return -EEXIST;
		}
	}
	return 0;
}

/*
 * The private rows' transaction: zero-fills, then the memspec (one
 * descriptor; a single row has no link to store).
 */
static int ua_inst_privates(struct ua_device *ua, struct ua_plugin_inst *in,
			    const struct ua_memspec_row *rows)
{
	struct ua_plugin_host *h = ua->host;
	static const unsigned int desc[1] = { 0 };
	struct ua_xact *x;
	u32 *addr, *words;
	unsigned int i;
	__le32 *w;
	int ret, n;

	addr = kcalloc(in->n_priv, sizeof(*addr), GFP_KERNEL);
	words = kcalloc(2 * in->n_priv, sizeof(*words), GFP_KERNEL);
	x = ua_xact_alloc(in->dsp, 4 * UA_XACT_PIECE);
	ret = -ENOMEM;
	if (!addr || !words || !x)
		goto out;
	x->epoch = in->epoch;
	ua_mkii_bind_live(h, x);
	for (i = 0; i < in->n_priv; i++) {
		addr[i] = in->lease[in->n_res + i].base;
		ua_xact_inline(x, UA_CMD_ZERO, addr[i], 0,
			       rows[i].dwords + (rows[i].dwords & 1));
	}
	if (in->n_priv > 1) {
		n = ua_memspec_compile(rows, in->n_priv, desc, 1, addr, words);
		if (n < 0) {
			ret = n;
			goto out;
		}
		w = ua_xact_cmd(x, (unsigned int)n);
		if (w)
			for (i = 0; i < (unsigned int)n; i++)
				w[i] = cpu_to_le32(words[i]);
	}
	ret = ua_xact_run(ua, x, UA_XACT_WAIT_MS);
	mutex_lock(&ua->lock);
	if (x->state >= UA_XACT_PUBLISHED) {
		h->dsp[in->dsp].zero_fills += in->n_priv;
		h->dsp[in->dsp].memspecs += in->n_priv > 1;
	}
	ua_xact_done(ua, x);
	mutex_unlock(&ua->lock);
	x = NULL;
out:
	ua_xact_discard(ua, x);
	kfree(addr);
	kfree(words);
	return ret;
}

/*
 * Copy checked F_START commands (ua_inst_check_cmds()) to @d with word 1
 * relocated from row << 24 | word to the row's DSP address, as UAD2System's
 * _fixParameterAddresses does.  Returns the number of commands.
 */
static unsigned int ua_inst_cmd_copy(__le32 *d, const u32 *cmd,
				     unsigned int nw,
				     const struct ua_pool_lease *rows)
{
	unsigned int i, j, len, n = 0;

	for (i = 0; i < nw; i += len, n++) {
		len = cmd[i] & 0xffff;
		for (j = 0; j < len; j++)
			d[i + j] = cpu_to_le32(cmd[i + j]);
		d[i + 1] = cpu_to_le32(rows[cmd[i + 1] >> 24].base +
				       (cmd[i + 1] & 0xffffff));
	}
	return n;
}

/* Only failed, published Twin STARTs and pure SERVICE reads. The live
 * gate clears its samples before each check, including at completion.
 * A timeout therefore has only the sample taken before publication.
 */
static void ua_mkii_report_activation(struct ua_device *ua, const struct ua_plugin_inst *in,
				      const struct ua_xact *x, int ret, bool running,
				      unsigned int row, u32 word, unsigned int nr)
{
	if (x->state < UA_XACT_PUBLISHED)
		return;
	if (x->mkii_service_read)
		dev_warn(&ua->pdev->dev,
			 "plug-in host: DSP %u instance %u render=%u SERVICE read %s row=%u word=%u count=%u cmd_elapsed_ms=%d err=%d\n",
			 in->dsp, in->handle, in->render_id, running ? "running" : "staged",
			 row, word, nr, x->cmd_elapsed_ms, ret);
	else
		dev_warn(&ua->pdev->dev,
			 "plug-in host: DSP %u instance %u render=%u START synch=0x%08x cmd_elapsed_ms=%d err=%d\n",
			 in->dsp, in->handle, in->render_id, in->synch, x->cmd_elapsed_ms, ret);
	if (x->check.dsp1_sampled)
		dev_warn(&ua->pdev->dev, "plug-in host: DSP 1 status %s=0x%08x\n",
			 x->state == UA_XACT_RETIRED ? "completion" : "before_publish",
			 x->check.dsp1_status);
}

/*
 * UA_PLUGIN_CREATE_F_START: stop what runs on the input, send the
 * parameter WRITEs (UA's blocks, checked by ua_inst_check_cmds(), word 1
 * relocated to the row's address; one DMA page), start the instance on the
 * input and send its span and route words, as the kext does after a chain
 * is placed (EnableSynchProcessing, MoveInputToDSP).  Marked started
 * before the run, so a failure still stops it at the takedown. A live
 * Virtual handoff leaves the staged owner untouched until publication.
 */
static int ua_inst_start(struct ua_device *ua, struct ua_plugin_inst *in, const u32 *cmd,
			 unsigned int nw, u32 synch, bool start)
{
	struct ua_plugin_host *h = ua->host;
	u32 input[2] = {synch & 0xffff, synch >> 16};
	unsigned int k;
	unsigned int n = 0;
	struct ua_xact *x;
	__le32 *d;
	int ret;

	if (start && in->unison && (!in->analog_owned || !in->unison_begun))
		return -EPERM;
	x = ua_xact_alloc(in->dsp, UA_XACT_PIECE);
	if (!x)
		return -ENOMEM;
	x->epoch = in->epoch;
	ua_mkii_bind_live(h, x);
	if (start && in->mkii_source) {
		x->mkii_source = in->mkii_source;
		x->mkii_input = input[0];
	}
	for (k = 0; start && k < 2; k++)
		if (input[k] != UA_INST_SPAN_NONE)
			ua_xact_inline(x, UA_INST_CMD_SYNCH, UA_INST_SPAN_NONE << 16 | input[k], 0,
				       0);
	if (nw) {
		d = ua_xact_cmd(x, nw);
		if (d)
			n = ua_inst_cmd_copy(d, cmd, nw, in->lease + in->n_res);
	}
	if (start)
		ua_xact_inline(x, UA_INST_CMD_SYNCH, synch, in->lease[in->n_res].base, 0);
	for (k = 0; start && k < 2; k++) {
		if (input[k] == UA_INST_SPAN_NONE)
			continue;
		ua_xact_inline(x, UA_INST_CMD_INPUT, input[k], UA_INST_INPUT_SPAN,
			       UA_INST_SPAN_NONE);
		ua_xact_inline(x, UA_INST_CMD_INPUT, input[k], UA_INST_INPUT_SPAN,
			       UA_INST_SPAN_NONE);
		ua_xact_inline(x, UA_INST_CMD_INPUT, input[k], UA_INST_INPUT_ROUTE,
			       UA_INST_ROUTE_NONE);
	}
	mutex_lock(&ua->lock);
	if (!h->mkii_live_insert)
		in->started = start;
	in->route_pending = false;
	in->synch = synch;
	mutex_unlock(&ua->lock);
	ret = ua_xact_run(ua, x, UA_XACT_WAIT_MS);
	mutex_lock(&ua->lock);
	if (x->state >= UA_XACT_PUBLISHED) {
		h->dsp[in->dsp].writes += n;
		if (h->mkii_live_insert && start)
			in->started = true;
	}
	if (ret && h->mkii_live_insert && start)
		ua_mkii_report_activation(ua, in, x, ret, false, 0, 0, 0);
	ua_xact_done(ua, x);
	mutex_unlock(&ua->lock);
	return ret;
}

/* Both actual SYNCH inputs are owned; 0x20 is the mono sentinel. */
static bool ua_inst_inputs_overlap(u32 a, u32 b)
{
	u32 a1 = a & 0xffff, a2 = a >> 16;
	u32 b1 = b & 0xffff, b2 = b >> 16;

	return a1 == b1 || a1 == b2 || a2 == b1 ||
	       (a2 != UA_INST_SPAN_NONE && a2 == b2);
}

/* The pinned recipes exceed even a completely unfragmented DSP 1
 * in these combinations. Two BX 20s need 8200 pool-2 words including
 * scratch. BX 20 + LA-2 collection + 1176 collection need 16392 code
 * words. The normal ledger still checks all actual placements. */
static bool ua_mkii_mix_fits(const struct ua_plugin_host *h, const u32 *ids, unsigned int nids)
{
	const struct ua_plugin_inst *in;
	unsigned int i, springs = 0;
	bool optical = false, fet = false;

	for (i = 0; i < nids; i++) {
		springs += ids[i] == 2181;
		optical |= ids[i] == 2130;
		fet |= ids[i] == 2120;
	}
	list_for_each_entry(in, &h->instances, node) {
		const struct ua_mkii_chain *chain = &in->mkii_chain;

		/* Count a stereo pair once and every serial effect once. */
		for (i = 0; i < (chain->count ? chain->count : 1); i++) {
			u32 id = chain->count ? chain->effect[i].id : in->render_id;

			springs += id == 2181;
			optical |= id == 2130;
			fet |= id == 2120;
		}
	}
	return springs < 2 && !(springs && optical && fet);
}

/**
 * ua_plugin_create - UA_PLUGIN_INST_CREATE
 * @ua: device (no lock held)
 * @uf: the open file that will own it
 * @req: the request (out fields filled; see ua_ioctl.h)
 * @sha: n_resources module hashes
 * @rows: n_private rows (memspec rows: pool, dwords, link, flags)
 *
 * Check admission and occupancy before querying the board. No modules or
 * placements are touched until the device authorizes this request.
 */
static int ua_plugin_create(struct ua_device *ua, struct ua_file *uf,
			    struct ua_plugin_instance *req, const u8 (*sha)[32],
			    const struct ua_memspec_row *rows, const u32 *cmd, const u32 *ids,
			    unsigned int nids, u32 carrier, const u32 taps[2],
			    const struct ua_mkii_classic *profile, const struct ua_mkii_chain *chain)
{
	struct ua_plugin_host *h = ua->host;
	struct ua_pool_request *rq = NULL;
	struct ua_plugin_inst *in = NULL;
	unsigned int i, n, dsp = 0;
	u32 initial_tx = 0;
	bool four = h->mkii_live_insert && h->mkii_virtual == 4;
	const u32 *board_ids = ids;
#ifdef UA_PRECISION_DIAGNOSTIC
	static const u32 mix_rack = 2064;
#endif
	bool quota = false;
	u64 epoch;
	int ret, retired;

	if (mutex_lock_killable(&h->mutex))
		return -EINTR;

#ifdef UA_PRECISION_DIAGNOSTIC
	/* UA registers the four Precision Mix Rack effects under one board
	 * title (2064). Only the exact pinned singleton may query it. Keep
	 * the DSP directory, loaded instance and placement IDs unchanged. */
	if (profile && ua_precision_id(profile->id)) {
		if (!four || nids != 1 || ids[0] != profile->id || !ua_precision_manifest() ||
		    (!profile->input && req->reserved[0] != (profile->stereo ? 0x00190018 : 0x00200018))) {
			mutex_unlock(&h->mutex);
			return -EPERM;
		}
		board_ids = &mix_rack;
	}
#endif
	/* All lanes belong to the same file. Refuse an occupied
	 * input or a second pending stage before issuing a board query.
	 * host->mutex serializes this reservation through placement. */
	if (h->mkii_virtual > 1) {
		struct ua_plugin_inst *other;
		unsigned int units = profile && profile->stereo ? 2 : nids;

		mutex_lock(&ua->lock);
		ret = ua_mkii_insert_available(h) ? 0 : -EBUSY;
#ifdef UA_REVE_DIAGNOSTIC
		if (ua_is_reve(profile) && h->n_instances)
			ret = -EBUSY;
#endif
#ifdef UA_PRECISION_DIAGNOSTIC
		if (profile && ua_precision_id(profile->id) && h->n_instances)
			ret = -EBUSY;
#endif
#ifdef UA_BX20_DIAGNOSTIC
		/* Keep the diagnostic on an isolated Virtual 1/2 pair. */
		if (profile && profile->id == 2181 &&
		    (h->n_instances || req->reserved[0] != 0x00190018))
			ret = -EBUSY;
#endif
		/* EADDRINUSE is the explicit pre-query input conflict receipt.
		 * No board command, upload, or route change took place. */
		if (!ret && profile && profile->input &&
		    !ua_mkii_input_source(ua, req->reserved[0] & 0xffff, false))
			ret = -EADDRINUSE;
		list_for_each_entry(other, &h->instances, node) {
			if (other->owner != uf || ua_inst_inputs_overlap(other->synch, req->reserved[0]))
				ret = -EBUSY;
#ifdef UA_REVE_DIAGNOSTIC
			if (ua_is_reve(other->mkii_profile))
				ret = -EBUSY;
#endif
#ifdef UA_PRECISION_DIAGNOSTIC
			if (ua_precision_id(other->render_id))
				ret = -EBUSY;
#endif
#ifdef UA_BX20_DIAGNOSTIC
			if (other->render_id == 2181)
				ret = -EBUSY;
#endif
			units += ua_mkii_units(other);
		}
		if (!ret && units > h->mkii_virtual)
			ret = -EBUSY;
		if (!ret && h->mkii_virtual == 4 && !ua_mkii_mix_fits(h, ids, nids))
			ret = -ENOSPC;
		mutex_unlock(&ua->lock);
		if (ret) {
			mutex_unlock(&h->mutex);
			return ret;
		}
	}

	/* 1. The device's answer, fresh: nothing else unless it admits */
	if (nids)
		ret = ua_plugin_admit_chain(ua, board_ids, nids, &req->license_state,
					    &req->license_word, &epoch);
	else
		ret = ua_plugin_admit(ua, req->render_id, &req->license_state, &req->license_word,
				      &epoch);
	req->epoch = epoch;
	if (ret || (req->flags & UA_PLUGIN_CREATE_F_CHECK))
		goto unlock;

	/* 2. The modules, from the store by hash */
	ret = -ENOMEM;
	in = kzalloc(sizeof(*in), GFP_KERNEL);
	if (!in)
		goto unlock;
	INIT_LIST_HEAD(&in->node);
	in->owner = uf;
	in->unison = !!(req->flags & UA_PLUGIN_CREATE_F_UNISON);
	in->render_id = req->render_id;
	in->epoch = epoch;
	in->n_res = req->n_resources;
	in->n_priv = req->n_private;
	in->res = kcalloc(in->n_res, sizeof(*in->res), GFP_KERNEL);
	in->lease = kcalloc(in->n_res + in->n_priv, sizeof(*in->lease), GFP_KERNEL);
	in->ident = kzalloc(in->n_priv, GFP_KERNEL);
	in->rows = kcalloc(in->n_priv, sizeof(*in->rows), GFP_KERNEL);
	n = in->n_res + in->n_priv;
	rq = kcalloc(n, sizeof(*rq), GFP_KERNEL);
	if (!in->res || !in->lease || !in->ident || !in->rows || !rq)
		goto fail;
	memcpy(in->rows, rows, in->n_priv * sizeof(*rows));
	for (i = 0; i < in->n_res; i++) {
		ret = ua_catalog_get(ua, sha[i], &in->res[i]);
		if (ret)
			goto fail;
	}
	ret = ua_inst_check_set(in);
	if (ret)
		goto fail;

	/* 3. Every DSP's last teardown proven before anything new goes out */
	for (i = 0; i < ua->num_dsps && i < UA_HOST_DSPS; i++)
		ua_plugin_fence_wait(ua, i);

	/* 4. One placement, in the answer's epoch */
	for (i = 0; i < in->n_res; i++)
		rq[i] = (struct ua_pool_request){in->res[i]->info.pool, in->res[i]->info.words,
						 in->res[i], true};
	for (i = 0; i < in->n_priv; i++)
		rq[in->n_res + i] =
		    (struct ua_pool_request){rows[i].pool, rows[i].dwords, &in->ident[i], false};
	mutex_lock(&ua->lock);
	for (i = 0; i < in->n_res; i++)
		if (ua_inst_conflicts(h, in->res[i]))
			ret = -EEXIST;
	if (ret == -EEXIST) {
		/* refused: another version of a module the host already uses */
	} else if (h->epoch != epoch) {
		ret = -ESTALE;
	} else {
		u32 need[UA_POOLS] = {0, req->reserved[4] & 0xffff, req->reserved[4] >> 16,
				      req->reserved[5]};

		ret = 0;
		if (h->mkii_insert_id) {
			if (!ua_mkii_insert_available(h) ||
			    !ua_mkii_insert_ready(ua, h->mkii_live_insert, true)) {
				mutex_unlock(&ua->lock);
				ret = -EBUSY;
				goto fail;
			}
			initial_tx = h->dsp[1].tx_xacts;
			if (chain->count) {
				in->mkii_chain = *chain;
				profile = in->mkii_chain.effect;
			}
			in->mkii_profile = profile;
			if (profile && profile->input) {
				in->mkii_source = ua_mkii_input_source(ua, req->reserved[0] & 0xffff, false);
				if (!in->mkii_source) {
					/* The board grant counted. No placement or upload. */
					quota = true;
					mutex_unlock(&ua->lock);
					ret = -EBUSY;
					goto fail;
				}
			}
			if (profile) {
				in->mkii_sequence = profile->first_sequence;
				if (profile->id == 2169)
					in->mkii_raw_output = 14;
			} else if (h->mkii_virtual && h->mkii_insert_id == 2067)
				in->mkii_sequence = 14;
			memcpy(in->mkii_tap_words, taps, sizeof(in->mkii_tap_words));
			if (h->mkii_virtual <= 1)
				h->mkii_taps = 0;
			if (!four)
				h->payload_until = jiffies + msecs_to_jiffies(2000);
		}
		if (req->flags & (UA_PLUGIN_CREATE_F_START | UA_PLUGIN_CREATE_F_STAGE)) {
			struct ua_plugin_inst *other;

			ret = ua_strips_override_target(ua, req->dsp, req->reserved[0], epoch,
							&in->strip_generation, carrier);
			/* Each input has exactly one routed owner, regardless of file. */
			list_for_each_entry (other, &h->instances, node)
				if ((h->mkii_virtual > 1 || (req->flags & UA_PLUGIN_CREATE_F_START)) &&
				    other->dsp == req->dsp && other->placed && !other->lost &&
				    (h->mkii_virtual > 1 || other->started || other->route_pending) &&
				    ua_inst_inputs_overlap(other->synch, req->reserved[0]))
					ret = -EBUSY;
			if (!ret) {
				in->strip_override = true;
				in->route_pending = !!(req->flags & UA_PLUGIN_CREATE_F_START);
				in->synch = req->reserved[0];
			}
		}
		in->dsp = req->dsp;
		if (!ret) {
			struct ua_pool_usage before[UA_POOLS], after[UA_POOLS];

			/* Fragmentation can defeat even a mix that fits in total.
			 * Report a clean capacity refusal only before upload, after
			 * the atomic batch and scratch have both rolled back. */
			if (four)
				ret = ua_pool_read_usage(h->dsp[1].pools, before);
			if (!ret && (need[1] || need[2] || need[3]))
				ret = ua_inst_scratch_raise(h, in, need);
			if (!ret)
				ret = ua_plugin_place(ua, req->dsp, rq, n, &dsp, in->lease);
			if (ret && in->scratch_claim)
				ua_inst_scratch_restore(h, in);
			if (four && ret == -ENOSPC &&
			    !ua_pool_read_usage(h->dsp[1].pools, after) &&
			    !memcmp(before, after, sizeof(before)) &&
			    h->dsp[1].tx_xacts == initial_tx && ua_mkii_insert_ready(ua, true, true))
				quota = true;
		}
		if (!ret) {
			if (four)
				h->payload_until = jiffies + msecs_to_jiffies(2000);
			in->dsp = dsp;
			in->placed = true;
			in->handle = h->next_handle++;
			if (!h->next_handle)
				h->next_handle = 1;
			list_add_tail(&in->node, &h->instances);
			h->n_instances++;
			/* Invalidate offers for the previous chain even when
			 * both its source and recording tap were identical. */
			if (in->mkii_source)
				ua->mkii_monitor.changed = ua->mixer_rb_generation + 1;
		}
	}
	mutex_unlock(&ua->lock);
	if (ret)
		goto fail;

	/* 5. Modules not resident there, each acknowledged */
	for (i = 0; i < in->n_res; i++) {
		struct ua_cat_entry *e = in->res[i];
		bool resident;

		mutex_lock(&ua->lock);
		resident =
		    ua_catalog_resident(e, dsp, epoch) && e->res[dsp].base == in->lease[i].base;
		mutex_unlock(&ua->lock);
		if (resident)
			continue;
		ret = ua_plugin_upload(ua, dsp, e, in->lease[i].base, UA_BILL_SDK, epoch);
		if (ret)
			goto takedown;
	}

	/* 6. Private rows zero-filled and linked */
	ret = ua_inst_privates(ua, in, rows);
	if (ret)
		goto takedown;

	/* 7. Bring-up only: parameters, then started on the DSP input */
	if (req->flags & (UA_PLUGIN_CREATE_F_START | UA_PLUGIN_CREATE_F_STAGE)) {
		ret = ua_inst_start(ua, in, cmd, req->reserved[1], req->reserved[0],
				    !!(req->flags & UA_PLUGIN_CREATE_F_START));
		if (ret)
			goto takedown;
	}

	mutex_lock(&ua->lock);
	if (in->lost) {
		ret = -ESTALE;
	} else {
		in->loaded = true;
		req->handle = in->handle;
		req->dsp = dsp;
	}
	mutex_unlock(&ua->lock);
	if (ret)
		goto takedown;
	dev_info(&ua->pdev->dev, "plug-in host: plug-in 0x%03x instance %u placed on DSP %u (%s)\n",
		 in->render_id, in->handle, dsp,
		 in->started ? "started on its DSP input" : "not routed");
	kfree(rq);
	mutex_unlock(&h->mutex);
	return 0;

takedown:
	mutex_lock(&ua->lock);
	if (h->mkii_insert_id && h->dsp[1].tx_xacts != initial_tx) {
		h->mkii_failed = true;
		/* A partly published live CREATE has no user-visible handle.
		 * Keep every hold until stopped orphan cleanup. Do not send a
		 * release on a changed transport or retry an uncertain upload. */
		if (h->mkii_live_insert && in->placed && !in->lost) {
			in->owner = NULL;
			mutex_unlock(&ua->lock);
			goto unlock;
		}
	}
	retired = ua_inst_unplace(ua, in, !h->mkii_live_insert &&
				  !h->dsp[in->dsp].quarantined, true);
	mutex_unlock(&ua->lock);
	if (retired > 0) {
		int fenced = ua_plugin_fence_wait(ua, dsp);

		if (fenced) {
			ret = fenced;
			retired = fenced;
		}
	} else if (retired < 0) {
		ret = retired;
	}
	retired = ua_inst_analog_restore(ua, in, retired < 0 ? retired : 0);
	if (retired)
		ret = retired;
	mutex_lock(&ua->lock);
	list_del(&in->node);
	h->n_instances--;
	ua_inst_free(ua, in);
	mutex_unlock(&ua->lock);
	in = NULL;
	goto unlock;
fail:
	mutex_lock(&ua->lock);
	if (in)
		ua_inst_free(ua, in);
	mutex_unlock(&ua->lock);
unlock:
	kfree(rq);
	mutex_unlock(&h->mutex);
	/* Only the pre-query mix check can return ENOSPC. Neither a
	 * firmware error nor an unproven rollback is a clean refusal. */
	if (four) {
		if (quota)
			return -EDQUOT;
		if (ret == -ENOSPC || ret == -EDQUOT || ret == -EADDRINUSE)
			return -EIO;
	}
	return ret;
}

/* Live DESTROY alone can switch a running lane back to its retained
 * strip. Build all inline releases without consuming the leases first.
 * A pre-publication refusal must leave an intact owner for stopped
 * cleanup. Hold all leases until the entire transaction has drained
 * and its epoch and duplex state have been proved again. */
static int ua_mkii_retire_live(struct ua_device *ua, struct ua_plugin_inst *in)
{
	struct ua_plugin_host *h = ua->host;
	struct ua_host_dsp *d = &h->dsp[1];
	struct ua_xact *x;
	unsigned int i, releases = 0;
	int ret;

	lockdep_assert_held(&h->mutex);
	lockdep_assert_held(&ua->lock);
	if (!ua_mkii_insert_ready(ua, true, true) || !h->n_instances ||
	    !in->placed || !in->loaded || !in->strip_override || in->analog_owned ||
	    in->epoch != h->epoch || in->dsp != 1 || !ua_mkii_instance_synch(h, in) ||
	    (h->mkii_virtual <= 1 && in->started != h->mkii_started) ||
	    (in->started && !ua_mkii_instance_confirmed(h, in)))
		return -EBUSY;
	/* As at CREATE, this is strictly before any publication. Preserve
	 * the existing lease and the user's send. Never repurpose EBUSY. */
	if (in->mkii_source && (ua->mkii_monitor.source_busy ||
	    (in->started && (ua->mkii_monitor.direct_mask & BIT(in->synch & 1)))))
		return -EADDRINUSE;
	x = ua_xact_alloc(1, 0);
	if (!x)
		return -ENOMEM;
	x->epoch = in->epoch;
	ua_mkii_bind_live(h, x);
	if (in->started) {
		ua_xact_inline(x, UA_INST_CMD_SYNCH, in->synch, 0, 0);
		ret = ua_strips_restore(ua, x, in->synch, in->strip_generation);
		if (ret)
			goto discard;
	}
	for (i = 0; i < in->n_res; i++) {
		struct ua_cat_entry *e = in->res[i];
		bool last;

		ret = ua_pool_last_hold(d->pools, &in->lease[i], &last);
		if (ret)
			goto discard;
		if (!ua_catalog_resident(e, 1, in->epoch) || e->res[1].base != in->lease[i].base) {
			ret = -ESTALE;
			goto discard;
		}
		if (last) {
			ua_release_build(x, &e->info);
			releases++;
		}
	}
	/* A cancelled duplicate never routed and owns no module
	 * exclusively. Its private rows were already fenced at CREATE.
	 * Do not fabricate a zero-command transaction or release a peer. */
	if (h->mkii_virtual > 1 && !in->started && !releases) {
		unsigned long flags;

		if (!ua_mkii_insert_hold(ua, x, &flags)) {
			ret = -EBUSY;
			goto discard;
		}
		ua_mkii_release_running(ua, flags);
		ua_xact_discard(ua, x);
		return ua_inst_unplace(ua, in, false, false);
	}
	ret = ua_plugin_publish_now(ua, x);
	if (ret)
		return ret;
	/* Keep this exact transaction until completion. The generic last
	 * teardown fence is optional and may disappear on device loss. */
	d->releases += releases;
	h->mkii_writing = true;
	mutex_unlock(&ua->lock);
	ret = ua_xact_wait(ua, x, UA_XACT_WAIT_MS);
	mutex_lock(&ua->lock);
	h->mkii_writing = false;
	if (!ret && (in->lost || !in->placed || in->epoch != h->epoch ||
		     !ua_mkii_live_complete(ua, h, x)))
		ret = -ESTALE;
	ua_xact_done(ua, x);
	if (ret) {
		/* Preserve the handle for stopped cleanup on the quarantined DSP. */
		h->mkii_failed = true;
		ua_plugin_quarantine(ua, 1, "live retirement unproven", ret);
		return ret;
	}
	dev_info(&ua->pdev->dev, "DSP %u teardown consumed: %u stops, %u releases since probe\n",
		 1U, d->stops, d->releases);
	return ua_inst_unplace(ua, in, false, false);
discard:
	ua_xact_discard(ua, x);
	return ret;
}

/* A control owner that exits with Direct on cannot prove silence. */
static bool ua_mkii_input_audible(struct ua_device *ua)
{
	const struct ua_plugin_host *h = ua->host;
	const struct ua_mkii_monitor_state *s = &ua->mkii_monitor;
	const struct ua_plugin_inst *in;

	if (!h->mkii_live_inputs)
		return false;
	list_for_each_entry(in, &h->instances, node)
		if (in->mkii_source && in->started &&
		    (s->direct_busy || s->direct_failed || (s->direct_mask & BIT(in->synch & 1))))
			return true;
	return false;
}

/* host->mutex held. Retain lane ownership through retirement. */
static int ua_inst_retire(struct ua_device *ua, struct ua_plugin_inst *in, bool closing)
{
	struct ua_plugin_host *h = ua->host;
	int ret;

	mutex_lock(&ua->lock);
	if (h->mkii_insert_id && !in->lost &&
	    (ua->mkii_pcm_open || ua->audio.transport_running)) {
		if (h->mkii_live_insert && !closing) {
			ret = ua_mkii_retire_live(ua, in);
			if (ret) {
				mutex_unlock(&ua->lock);
				return ret;
			}
			goto free_instance;
		}
		/* Do not switch a live recording to a different route. Close
		 * cannot return EBUSY. Detach the file and block new PCM opens
		 * until the last stream has stopped the shared transport. */
		if (closing) {
			in->owner = NULL;
			h->mkii_failed = true;
		}
		mutex_unlock(&ua->lock);
		return -EBUSY;
	}
	/* STOP cannot mute a physical send. If the owner vanished before
	 * clearing it, do not switch heads on the still-audible DSP. */
	if (h->mkii_insert_id && !in->lost &&
	    (!ua_mkii_insert_stopped(ua) || ua_mkii_input_audible(ua))) {
		h->mkii_failed = true;
		ua_plugin_quarantine(ua, in->dsp, "insert restore transport unproven", -EIO);
	}
	ret = ua_inst_unplace(ua, in, !in->lost, true);
	mutex_unlock(&ua->lock);
	if (ret > 0)
		ret = ua_plugin_fence_wait(ua, in->dsp);
	ret = ua_inst_analog_restore(ua, in, ret);
	mutex_lock(&ua->lock);
	/* A lost lease or a skipped staged release is not a receipt. Recheck
	 * after waiting: removal may have dropped the fence in the meantime. */
	if (h->mkii_insert_id) {
		if (!ret && (in->lost || h->epoch != in->epoch ||
			     !ua_plugin_dsp_admitted(ua, in->dsp)))
			ret = -EIO;
		if (ret) {
			h->mkii_failed = true;
			ua_plugin_quarantine(ua, in->dsp, "insert retirement unproven", ret);
		}
	}
free_instance:
	if (in->mkii_source)
		ua->mkii_monitor.changed = ua->mixer_rb_generation + 1;
	if (!ret && h->mkii_virtual > 1)
		dev_info(&ua->pdev->dev, "plug-in host: instance %u retired on DSP input %u\n",
			 in->handle, in->synch & 0xffff);
	list_del(&in->node);
	ua->host->n_instances--;
	ua_inst_free(ua, in);
	mutex_unlock(&ua->lock);
	return ret;
}

static int ua_plugin_destroy(struct ua_device *ua, struct ua_file *uf, u32 handle)
{
	struct ua_plugin_host *h = ua->host;
	struct ua_plugin_inst *in;
	int ret;
	if (mutex_lock_killable(&h->mutex))
		return -EINTR;
	mutex_lock(&ua->lock);
	in = ua_inst_find(h, uf, handle);
	mutex_unlock(&ua->lock);
	ret = in ? ua_inst_retire(ua, in, false) : -ENOENT;
	mutex_unlock(&h->mutex);
	return ret;
}

void ua_plugin_file_release(struct ua_file *uf)
{
	struct ua_device *ua = uf->ua;
	struct ua_plugin_host *h = ua->host;
	struct ua_plugin_inst *in, *tmp;
	if (!h || !ua_plugin_host_enabled())
		return;
	mutex_lock(&h->mutex);
	list_for_each_entry_safe (in, tmp, &h->instances, node) {
		if (in->owner == uf)
			ua_inst_retire(ua, in, true);
	}
	mutex_unlock(&h->mutex);
}


/* Called off-lock after the final PCM close. A concurrent file close
 * either left us the orphan or will itself observe a stopped transport. */
void ua_mkii_retire_orphan(struct ua_device *ua)
{
	struct ua_plugin_host *h = ua->host;
	struct ua_plugin_inst *in, *tmp;

	if (!h || !h->mkii_insert_id)
		return;
	mutex_lock(&h->mutex);
	list_for_each_entry_safe(in, tmp, &h->instances, node)
		if (!in->owner)
			ua_inst_retire(ua, in, true);
	mutex_unlock(&h->mutex);
}

/* A ring receipt alone cannot confirm the paired route. The stereo
 * startup reads back both channel counts at each of the three heads
 * before START, then the directory and effect widths again afterwards.
 * Only BX 20 needs the matrix and subsequent mix confirmations. */
static bool ua_mkii_pair_ready(const struct ua_plugin_inst *in)
{
	if (in->mkii_widths != 3)
		return false;
	if (in->render_id != 2181)
		return ua_mkii_stereo_delay(in->render_id) >= 0;
#ifdef UA_BX20_DIAGNOSTIC
	if (in->mkii_bx_pan_pending)
		return false;
#endif
	if (in->mkii_sequence == UA_BX20_MATRIX)
		return true;
	if (in->mkii_sequence == UA_BX20_MATRIX + 3)
		return in->mkii_bx_ack == 7; /* matrix plus both trailing markers */
	return in->mkii_sequence > UA_BX20_MATRIX + 15 || in->mkii_bx_ack == 15;
}

static bool ua_mkii_pair_observe(struct ua_plugin_inst *in, u32 row, u32 word,
				 unsigned int nr, const u32 *values)
{
	u32 seq = in->mkii_sequence - 3;

#ifdef UA_BX20_DIAGNOSTIC
	if (in->mkii_bx_pan_pending) {
		/* Two adjacent markers, then the original setter advances by six. */
		u32 final = in->mkii_sequence - 5;
		u32 same = in->mkii_bx_wide ? 0x3f800000 : 0x3f000000;
		u32 cross = in->mkii_bx_wide ? 0 : 0x3f000000;

		if (row != 33)
			return false;
		if (word == 9 && nr == 1 && *values == final)
			in->mkii_bx_ack |= 1;
		else if (word == 22 && nr == 5 && values[0] == same && values[1] == cross &&
			 values[2] == cross && values[3] == same && values[4] == final)
			in->mkii_bx_ack |= 2;
		else if (word == 633954 && nr == 1 && *values == final)
			in->mkii_bx_ack |= 4;
		else
			return false;
		if (in->mkii_bx_ack == 7)
			in->mkii_bx_pan_pending = false;
		return true;
	}
#endif
	if (word == 1 && nr == 2 && (row == 0 || row == 1 || row == 6)) {
		if (values[0] != 2 || values[1] != 2)
			return false;
		if (!in->started)
			in->mkii_taps |= row == 0 ? 16 : row == 1 ? 32 : 64;
		else if (row != 1)
			in->mkii_widths |= row == 0 ? 1 : 2;
		return true;
	}
	if (!row && !word && nr == 3)
		return values[0] == 0x40000000 && values[1] == 2 && values[2] == 2;
	if (in->render_id != 2181 || !in->started || row != 33 ||
	    seq < UA_BX20_MATRIX || seq > UA_BX20_MATRIX + 12)
		return true;
	if (nr == 1 && (word == 26 || word == 633954)) {
		if (*values != seq)
			return false;
		in->mkii_bx_ack |= word == 26 ? 2 : 4;
	} else if (seq == UA_BX20_MATRIX && word == 9 && nr == 5) {
		if (values[0] != seq || values[1] != 0x3f800000 || values[2] ||
		    values[3] || values[4] != 0x3f800000)
			return false;
		in->mkii_bx_ack |= 1;
	} else if (seq > UA_BX20_MATRIX && word == 9 && nr == 1) {
		if (*values != seq)
			return false;
		in->mkii_bx_ack |= 1;
	} else if (seq > UA_BX20_MATRIX && word == 18 && nr == 4) {
		u32 phase = seq - UA_BX20_MATRIX;
		u32 dry = phase == 6 ? 0x3f800000 : phase == 12 ? 0 : 0x3f6c0535;
		u32 wet = phase == 6 ? 0 : phase == 12 ? 0x3f800000 : 0x3ec64bf8;

		if (values[0] != dry || values[1] != wet || values[2] != dry || values[3] != wet)
			return false;
		in->mkii_bx_ack |= 8;
	}
	return true;
}

/* The four-lane classics use the exact Virtual validators, including
 * address-sensitive payload pins. Only adjust the address words of the
 * checked, kernel-private copy and restore them before publication. */
static bool ua_mkii_live_write(const struct ua_mkii_classic *p, u32 *cmd,
			       unsigned int nw, bool live, u32 next, u32 *advance)
{
	unsigned int i;
	u32 delta;
	bool ok;

	if (!p->input || p->id == 2080 || p->id == 2190)
		return ua_classic_write(p, cmd, nw, live, next, advance);
	delta = ((p->base ? (u32)p->base : 10u) - 6) << 24;
	for (i = 0; i < nw; i += cmd[i] & 0xffff)
		cmd[i + 1] -= delta;
	ok = ua_classic_write(p, cmd, nw, live, next, advance);
	for (i = 0; i < nw; i += cmd[i] & 0xffff)
		cmd[i + 1] += delta;
	return ok;
}

/* A chain SERVICE belongs to exactly one effect. The pinned row ranges
 * select its validator and sequence. No batch may cross an effect boundary.
 * Only dedicated observations can confirm route IDs and record taps. */
static bool ua_mkii_chain_service(struct ua_plugin_inst *in, unsigned int row,
				  u32 word, unsigned int nr, u32 *cmd, unsigned int nw,
				  u32 **sequence, u32 *advance, u32 *bit, u32 *expected)
{
	struct ua_mkii_chain *chain = &in->mkii_chain;
	const struct ua_mkii_classic *p;
	unsigned int i, pos, end;
	bool record = in->mkii_profile->record;

	if (nw) {
		if (nr || !in->started)
			return false;
		row = cmd[1] >> 24;
	}
	if (row < 10) {
		if (nw)
			return false;
		if (!row && nr == 1 && word >= 7 && (word & 1) && word <= 7 + 2 * chain->count) {
			i = (word - 7) / 2;
			*bit = BIT(2 * i);
			*expected = i ? chain->effect[i - 1].id : 0x846;
			return true;
		}
		if (row == 1 && word == 4 && nr == 1) {
			*bit = BIT(1);
			*expected = record ? 0 : 4;
			return true;
		}
		return ua_classic_read(in->mkii_profile, row, word, nr, false, in->started);
	}
	if (row >= in->n_priv)
		return false;
	for (i = 0; i + 1 < chain->count && row >= chain->effect[i + 1].base; i++)
		;
	p = &chain->effect[i];
	if (!nw) {
		if (row == p->base && word == 4 && nr == 1) {
			*bit = BIT(3 + 2 * i);
			*expected = record && i == chain->count - 1 ? 4 : 0;
			return true;
		}
		if (in->started && !(row == p->base && word == 1 && nr == 2)) {
			if (p->id == 2054)
				return ua_mkii_1176_read(row - p->base + 6, word, nr, true);
			return ua_classic_read(p, row - p->base + 10, word, nr, true, true);
		}
		return ua_classic_read(p, row - p->base + 10, word, nr, false, in->started);
	}
	/* ua_inst_check_cmds checked block lengths and links before this walk. */
	end = i + 1 < chain->count ? chain->effect[i + 1].base : in->n_priv;
	for (pos = 0; pos < nw; pos += cmd[pos] & 0xffff)
		if (cmd[pos + 1] < ((u32)p->base << 24) + 5 || cmd[pos + 1] >> 24 >= end)
			return false;
	*sequence = p->id == 2169 && nw == 24 ? &chain->raw_output[i] : &chain->sequence[i];
	if (p->id != 2054)
		return ua_mkii_live_write(p, cmd, nw, true, **sequence, advance);
	*advance = 3;
	return ua_mkii_1176_write(cmd, nw, p->base) &&
	       cmd[161] == **sequence && cmd[177] == **sequence;
}

/* SERVICE uses the CREATE layout, never caller-supplied DSP addresses. */
static int ua_plugin_instance_service(struct ua_device *ua, struct ua_file *uf,
				      const struct ua_plugin_instance *req,
				      u32 *cmd, u32 *values)
{
	struct ua_plugin_host *h = ua->host;
	struct ua_plugin_inst *in;
	struct ua_xact *x = NULL;
	const __le32 *reply;
	__le32 *dest;
	unsigned int nw = req->reserved[1], nr = req->reserved[4];
	unsigned int row = req->reserved[0] >> 24, i, ncmd = 0;
	unsigned int effect = ua_mkii_effect_row(h);
	u32 word = req->reserved[0] & 0xffffff, probe[4];
	const struct ua_mkii_classic *classic;
	u32 advance = 0, bit = 0, expected = 0, *sequence = NULL;
	bool raw_output = false, initializing = false;
#ifdef UA_BX20_DIAGNOSTIC
	u16 *bx_step = NULL;
#endif
	bool resync = false, live, pultec, running;
	u32 stops = 0, clock_changes = 0;
	unsigned int dsp = 0;
	u64 epoch = 0;
	int ret;

	if (mutex_lock_killable(&h->mutex))
		return -EINTR;
	mutex_lock(&ua->lock);
	in = ua_inst_find(h, uf, req->handle);
	if (!in) {
		ret = -ENOENT;
		goto unlock;
	}
	if (in->lost || !in->placed || in->epoch != h->epoch ||
	    req->epoch != in->epoch || !ua_plugin_dsp_admitted(ua, in->dsp)) {
		ret = -ESTALE;
		goto unlock;
	}
	live = h->mkii_virtual && (ua->mkii_pcm_open || ua->audio.transport_running);
	/* Static Virtual leases snapshot the counters before admission.
	 * The live desktop has a fixed baseline for the entire session. */
	if (live && !h->mkii_live_insert) {
		stops = READ_ONCE(ua->audio.mkii_stops);
		clock_changes = ua->audio.clock_lock_changes;
	}
	if ((h->mkii_insert_id || live) &&
	    !ua_mkii_insert_ready(ua, h->mkii_live_insert || (in->started && (!nw || live)), !live)) {
		ret = -EBUSY;
		goto unlock;
	}
	if (!in->loaded || (!in->started && !in->strip_override)) {
		ret = -EINVAL;
		goto unlock;
	}
	classic = h->mkii_live_insert ? in->mkii_profile : h->mkii_classic;
	if (in->mkii_source)
		effect = 10;
	pultec = !in->mkii_source && h->mkii_virtual && (classic ? classic->id : h->mkii_insert_id) == 2067;
	/* All live desktop recipes use the same staged readback protocol.
	 * START does not authorize edits to the carrier or directory. The
	 * mono LN has its own live coefficient and meter validator below. */
	if (h->mkii_live_insert &&
	    (!live || !classic || classic->id != in->render_id || in->dsp != 1 ||
	     !ua_mkii_instance_synch(h, in) || !in->strip_override)) {
		ret = -EPERM;
		goto unlock;
	}
#ifdef UA_BX20_DIAGNOSTIC
	/* Only the linked setter needs this additional live confirmation. */
	if (in->render_id == 2181 && in->started && row == 33 && word == 22 &&
	    nr == 5 && !in->mkii_bx_pan_pending) {
		ret = -EPERM;
		goto unlock;
	}
	/* No early read, combined request, or repeat after the final check. */
	if (h->mkii_live_insert && in->render_id == 2181 && !in->started) {
		bx_step = &in->mkii_bx_step;
		initializing = *bx_step < UA_BX20_PAGES;
		if (!classic->stereo || classic->input || h->mkii_virtual != 4 ||
		    in->synch != 0x00190018 || h->n_instances != 1 || in->mkii_chain.count ||
		    in->mkii_tap_words[0] || in->mkii_tap_words[1] != 4 ||
		    (initializing ? (!nw || nr || in->mkii_taps) :
				    (nw || !ua_bx20_stage_read(*bx_step, row, word, nr)))) {
			ret = -EPERM;
			goto unlock;
		}
	} else
#endif
	/* Both Ampeg pages must complete before the first read. */
	if (h->mkii_live_insert && in->render_id == 2248 && !in->started &&
	    in->mkii_ampeg_pages < UA_AMPEG_PAGES) {
		if (!nw || nr || h->mkii_virtual != 4 || classic->input ||
		    in->mkii_chain.count || in->mkii_taps || in->mkii_tap_words[0] ||
		    in->mkii_tap_words[1] != 4) {
			ret = -EPERM;
			goto unlock;
		}
		initializing = true;
	} else if (in->mkii_chain.count) {
		if ((nw && ua_inst_check_cmds(in->rows, in->n_priv, cmd, nw) < 0) ||
		    !ua_mkii_chain_service(in, row, word, nr, cmd, nw, &sequence,
					   &advance, &bit, &expected)) {
			ret = -EPERM;
			goto unlock;
		}
	} else if (h->mkii_live_insert &&
	    (!in->started || (nr && ua_mkii_route_read(row == effect ? 6 : row, word, nr)))) {
		if (nw || !nr || !ua_classic_read(classic, row, word, nr, false, in->started)) {
			ret = -EPERM;
			goto unlock;
		}
	} else if (classic && (classic->id != 2054 || classic->stereo)) {
		if (in->render_id != classic->id || in->dsp != 1 || !in->strip_override ||
		    !ua_mkii_instance_synch(h, in) || ((live || nw) && !in->started) ||
		    (classic->id == 2054 && !ua_mkii_1176_live(h, in)) ||
		    (pultec && !ua_mkii_pultec_rows(in->rows, in->n_priv, classic->stereo)) ||
		    (nr && (nw || !ua_classic_read(classic, row, word, nr, live, in->started)))) {
			ret = -EPERM;
			goto unlock;
		}
	} else if (pultec && (live || nw)) {
		if (in->render_id != 2067 || in->dsp != 1 || !in->strip_override ||
		    !in->started || !ua_mkii_instance_synch(h, in) ||
		    !ua_mkii_pultec_rows(in->rows, in->n_priv, false) ||
		    (nr && (nw || !ua_mkii_pultec_read(row, word, nr)))) {
			ret = -EPERM;
			goto unlock;
		}
	} else if (live && (!ua_mkii_1176_live(h, in) ||
			    (nr && (nw || row < effect ||
				    !ua_mkii_1176_read(row - effect + 6, word, nr, true))))) {
		ret = -EPERM;
		goto unlock;
	}
	/* Only the paired LN uses classic width receipts and the live sequence
	 * validator. Physical and mono Virtual LN keep their own write path. */
	if (classic && classic->id == 2054 && !classic->stereo)
		classic = NULL;
	if (nw) {
		ret = sequence ? 0 : ua_inst_check_cmds(in->rows, in->n_priv, cmd, nw);
		if (ret < 0)
			goto unlock;
		if (initializing) {
			bool valid;

#ifdef UA_BX20_DIAGNOSTIC
			if (bx_step)
				valid = ua_bx20_initialize(*bx_step, cmd, nw);
			else
#endif
				valid = ua_ampeg_initialize(in->mkii_ampeg_pages, cmd, nw, classic->stereo);
			if (!valid) {
				ret = -EPERM;
				goto unlock;
			}
			h->payload_until = jiffies + msecs_to_jiffies(250);
		} else if (h->mkii_insert_id) {
			/* The driver checks the two BX20 calibration mixes in order.
			 * Userspace must send silence and discard the Virtual return
			 * through setup. The driver cannot verify PCM silence. */
			bool stereo = classic && classic->stereo;
			bool initial_mix = h->mkii_live_insert && in->render_id == 2181 &&
					   (stereo ? (in->mkii_sequence == UA_BX20_MATRIX + 3 ||
						      in->mkii_sequence == UA_BX20_MATRIX + 6) :
						     in->mkii_sequence < 29);

#ifdef UA_BX20_DIAGNOSTIC
			if (stereo && in->render_id == 2181 && nw == 64 &&
			    in->mkii_bx_wide == (cmd[11] == 0x3f800000)) {
				ret = -EPERM;
				goto unlock;
			}
#endif
			/* Raw's 24-word dual gain edit has a separate sequence.
			 * The validator below checks both markers and the complete shape. */
			raw_output = classic && classic->id == 2169 && nw == 24;
			if (!in->started || (stereo && !ua_mkii_pair_ready(in)) ||
			    !ua_mkii_effect_write(cmd, nw, effect) ||
			    (pultec && !classic && !ua_mkii_pultec_write(cmd, nw, in->mkii_sequence)) ||
			    (!sequence && classic && !ua_mkii_live_write(classic, cmd, nw, live && !initial_mix,
							   raw_output ? in->mkii_raw_output : in->mkii_sequence,
							   &advance)) ||
			    (!sequence && live && !classic && !pultec &&
			     (!ua_mkii_1176_write(cmd, nw, effect) ||
			      (in->mkii_source && (cmd[161] != in->mkii_sequence ||
						   cmd[177] != in->mkii_sequence))))) {
				ret = -EPERM;
				goto unlock;
			}
			if (in->mkii_source && in->mkii_post_taps != ua_mkii_route_mask(in)) {
				ret = -EBUSY;
				goto unlock;
			}
			/* EADDRINUSE tells the owner this edit never reached the
			 * ring. Missing acknowledgements are never a clean refusal. */
			if (in->mkii_source &&
			    ua_mkii_input_source(ua, in->synch & 1, true) != in->mkii_source) {
				ret = -EADDRINUSE;
				goto unlock;
			}
			h->payload_until = jiffies + msecs_to_jiffies(250);
		}
		if (in->strip_override && ua_inst_writes_directory(cmd, nw)) {
			ret = -EINVAL;
			goto unlock;
		}
	}
	if (nr && (row >= in->n_priv || word >= in->rows[row].dwords ||
		   nr > in->rows[row].dwords - word)) {
		ret = -EINVAL;
		goto unlock;
	}
	x = ua_xact_alloc(in->dsp, nw ? UA_XACT_PIECE : 0);
	if (!x) {
		ret = -ENOMEM;
		goto unlock;
	}
	x->epoch = in->epoch;
	if (live) {
		/* Bind even a read before dropping ua->lock. A racing close
		 * must never turn a queued update into a stopped SERVICE. */
		if (h->mkii_virtual <= 1 && !h->mkii_service_gen)
			h->mkii_service_gen = ua->audio.transport_gen;
		if (h->mkii_live_insert) {
			ua_mkii_bind_live(h, x);
			/* Interlock Direct-on before dropping the device lock. The
			 * owner confirms coefficients before rechecking all
			 * route words. No edit may change the carrier itself. */
			if (nw && in->mkii_source) {
				x->mkii_source = in->mkii_source;
				x->mkii_input = in->synch & 1;
				x->mkii_coefficient_edit = true;
				in->mkii_post_taps = 0;
			}
		} else {
			x->mkii_transport = h->mkii_service_gen;
			x->mkii_stops = stops;
			x->mkii_clock_changes = clock_changes;
		}
	}
	if (nw) {
		dest = ua_xact_cmd(x, nw);
		if (dest)
			ncmd = ua_inst_cmd_copy(dest, cmd, nw, in->lease + in->n_res);
	}
	if (nr) {
		x->mkii_service_read = h->mkii_live_insert && !nw;
		x->rx_fill = 0xffcccccc;
		ua_xact_rx(x, nr + 2);
		ua_xact_inline(x, 0x000c0004,
			       in->lease[in->n_res + row].base + word, nr, word);
	}
	/* Teardown can clear started while this request is in flight. */
	running = in->started;
	/* Keep PCM open excluded through publication, retries and completion. */
	if (h->mkii_insert_id && nw)
		h->mkii_writing = true;
	mutex_unlock(&ua->lock);
	ret = ua_xact_run(ua, x, UA_XACT_WAIT_MS);
	mutex_lock(&ua->lock);
	if (h->mkii_insert_id && nw)
		h->mkii_writing = false;
	if (x->state >= UA_XACT_PUBLISHED)
		h->dsp[in->dsp].writes += ncmd;
	if (!ret && (in->lost || h->epoch != in->epoch))
		ret = -ESTALE;
	/* A STOP or clock transition after the doorbell makes a developer
	 * edit uncertain even if the command ring passed the descriptor. */
	if (!ret && (classic || h->mkii_live_insert) && live &&
	    (READ_ONCE(ua->audio.mkii_stops) != x->mkii_stops ||
	     ua->audio.transport_gen != x->mkii_transport ||
	     ua->audio.clock_lock_changes != x->mkii_clock_changes))
		ret = -ESTALE;
	if (ret && nw && in->mkii_source) {
		if (ret == -EADDRINUSE)
			ret = -EIO;
		if (x->state < UA_XACT_PUBLISHED) {
			in->mkii_post_taps = ua_mkii_route_mask(in);
			if (ret == -EBUSY && x->check.reason &&
			    !strcmp(x->check.reason, "input_changed"))
				ret = -EADDRINUSE;
		}
	}
	if (!ret && initializing) {
		if (in->render_id == 2248)
			in->mkii_ampeg_pages++;
	} else if (!ret && (classic || pultec || in->mkii_source) && nw) {
		if (classic && classic->stereo && classic->id == 2181 && in->mkii_sequence < UA_BX20_MATRIX + 15)
			in->mkii_bx_ack = 0;
#ifdef UA_BX20_DIAGNOSTIC
		if (classic && classic->stereo && classic->id == 2181 && nw == 64) {
			in->mkii_bx_ack = 0;
			in->mkii_bx_wide = !in->mkii_bx_wide;
			in->mkii_bx_pan_pending = true;
		}
#endif
		if (sequence)
			*sequence += advance;
		else if (raw_output)
			in->mkii_raw_output += advance;
		else
			in->mkii_sequence += classic ? advance : 3;
	}
	if (!ret && nr) {
		reply = ua_xact_reply(x, 0);
		if (!reply || le32_to_cpu(reply[0]) != (0x80010000u | (nr + 2)) ||
		    le32_to_cpu(reply[1]) != word) {
			ret = -EPROTO;
			dev_warn(&ua->pdev->dev,
				 "plug-in host: DSP %u SERVICE read of %u words at row %u word %u (DSP address 0x%x) got a reply that is not its own\n",
				 in->dsp, nr, row, word,
				 in->lease[in->n_res + row].base + word);
			ua_xact_report_reply(ua, x, 0, "SERVICE read");
			/* A different length than the refused read's: its late
			 * reply cannot pass for the probe's.
			 */
			probe[0] = 0x000c0004;
			probe[1] = in->lease[in->n_res + row].base + word;
			probe[2] = nr == 1 && in->rows[row].dwords - word >= 2 ? 2 : 1;
			probe[3] = word;
			dsp = in->dsp;
			epoch = in->epoch;
			resync = true;
		} else {
			u16 *taps = h->mkii_virtual > 1 ? &in->mkii_taps : &h->mkii_taps;

			if (in->mkii_source && in->started)
				taps = &in->mkii_post_taps;
			for (i = 0; i < nr; i++) {
				values[i] = le32_to_cpu(reply[i + 2]);
				if ((live || classic) && values[i] == x->rx_fill)
					ret = -EPROTO;
			}
			if (!ret && classic && classic->stereo &&
			    !ua_mkii_pair_observe(in, row, word, nr, values))
				ret = -EPROTO;
			if (in->mkii_chain.count && bit) {
				if (values[0] != expected)
					ret = -EPROTO;
				else if (!ret)
					*taps |= bit;
			}
			if (!in->mkii_chain.count && h->mkii_insert_id && (row == 1 || row == effect) &&
			    word <= 4 && word + nr > 4) {
				u32 tap = values[4 - word];

				if (tap == x->rx_fill || tap != in->mkii_tap_words[row == effect])
					ret = -EPROTO;
				else
					*taps |= row == effect ? 2 : 1;
			}
			if (!in->mkii_chain.count && h->mkii_virtual && !row) {
				for (i = 7; i <= 9; i += 2) {
					if (word > i || word + nr <= i)
						continue;
					if (values[i - word] != (i == 7 ? (in->mkii_source ? 0x846 : 0x83e) :
									 in->render_id))
						ret = -EPROTO;
					else
						*taps |= i == 7 ? 4 : 8;
				}
			}
		}
	}
#ifdef UA_BX20_DIAGNOSTIC
	/* Commit only after retirement, the live generation checks and all
	 * existing reply checks. One receipt belongs to exactly one handle. */
	if (!ret && bx_step) {
		if (nr && !ua_bx20_matches(*bx_step, values, nr))
			ret = -EPROTO;
		else
			(*bx_step)++;
	}
	if (ret && bx_step && nw && x->state >= UA_XACT_PUBLISHED)
		dev_warn(&ua->pdev->dev, "plug-in host: BX 20 staged page %u unconfirmed, err=%d\n",
			 *bx_step, ret);
#endif
	if (ret && x->mkii_service_read)
		ua_mkii_report_activation(ua, in, x, ret, running, row, word, nr);
	/* A pre-publication STOP leaves both rings untouched. */
	if (h->mkii_insert_id && ret &&
	    !(live && (ret == -EBUSY || h->mkii_live_insert) && x->state < UA_XACT_PUBLISHED)) {
		h->mkii_failed = true;
		resync = false;
	}
	ua_xact_done(ua, x);
unlock:
	mutex_unlock(&ua->lock);
	if (resync)
		ua_xact_resync_replies(ua, dsp, epoch, probe,
				       0x80010000u | (probe[2] + 2));
	mutex_unlock(&h->mutex);
	return ret;
}

static long ua_plugin_ioctl_service(struct ua_device *ua, struct ua_file *uf,
				    const struct ua_plugin_instance *req)
{
	u32 *cmd = NULL, *values = NULL;
	unsigned int nw = req->reserved[1], nr = req->reserved[4];
	long ret = -ENOMEM;

	if (!req->handle || !req->epoch || req->flags || req->render_id ||
	    req->dsp || req->n_resources || req->n_private || req->resources ||
	    req->reserved[5] || nw > UA_PLUGIN_CMD_WORDS_MAX ||
	    (nw && nw < 4) || nr > UA_PLUGIN_READ_WORDS_MAX || (!nw && !nr) ||
	    (!nw && (req->reserved[2] || req->reserved[3])) ||
	    (!nr && (req->reserved[0] || req->privates)) || (nr && !req->privates))
		return -EINVAL;
	if (nw) {
		cmd = kvmalloc_array(nw, sizeof(*cmd), GFP_KERNEL);
		if (!cmd)
			goto out;
		if (copy_from_user(cmd, u64_to_user_ptr((u64)req->reserved[3] << 32 |
						       req->reserved[2]), nw * sizeof(*cmd))) {
			ret = -EFAULT;
			goto out;
		}
	}
	if (nr) {
		values = kvmalloc_array(nr, sizeof(*values), GFP_KERNEL);
		if (!values)
			goto out;
	}
	ret = ua_plugin_instance_service(ua, uf, req, cmd, values);
	if (!ret && nr && copy_to_user(u64_to_user_ptr(req->privates), values,
				      nr * sizeof(*values)))
		ret = -EFAULT;
out:
	kvfree(cmd);
	kvfree(values);
	return ret;
}

/* A reversible route handoff. Neither allocation is retired by SWAP. */
static int ua_plugin_swap(struct ua_device *ua, struct ua_file *uf,
			  const struct ua_plugin_instance *req)
{
	struct ua_plugin_host *h = ua->host;
	struct ua_plugin_inst *from, *to;
	struct ua_xact *x = NULL;
	u32 generation, input[2];
	unsigned int k;
	int ret;

	if (!req->handle || !req->epoch || !req->reserved[0] || req->handle == req->reserved[0] ||
	    req->flags || req->render_id || req->dsp || req->n_resources || req->n_private ||
	    req->resources || req->privates ||
	    memchr_inv(req->reserved + 1, 0, sizeof(req->reserved) - sizeof(u32)))
		return -EINVAL;
	if (mutex_lock_killable(&h->mutex))
		return -EINTR;
	mutex_lock(&ua->lock);
	from = ua_inst_find(h, uf, req->handle);
	to = ua_inst_find(h, uf, req->reserved[0]);
	if (!from || !to) {
		ret = -ENOENT;
		goto unlock;
	}
	if (from->lost || to->lost || !from->placed || !to->placed || from->epoch != req->epoch ||
	    to->epoch != req->epoch || h->epoch != req->epoch ||
	    !ua_plugin_dsp_admitted(ua, from->dsp)) {
		ret = -ESTALE;
		goto unlock;
	}
	if (!from->loaded || !to->loaded || !from->started || to->started ||
	    !from->strip_override || !to->strip_override || from->dsp != to->dsp ||
	    from->synch != to->synch) {
		ret = -EINVAL;
		goto unlock;
	}
	ret = ua_strips_override_target(ua, from->dsp, from->synch, req->epoch, &generation, 0);
	if (ret)
		goto unlock;
	if (generation != from->strip_generation || generation != to->strip_generation) {
		ret = -ESTALE;
		goto unlock;
	}
	if (to->unison) {
		if (from->analog_owned) {
			to->analog_base = from->analog_base;
			if (!to->analog_current.valid)
				to->analog_current = from->analog_current;
		} else if (!to->analog_owned || !to->unison_begun) {
			ret = -EPERM;
			goto unlock;
		}
	}
	x = ua_xact_alloc(from->dsp, 0);
	if (!x) {
		ret = -ENOMEM;
		goto unlock;
	}
	x->epoch = req->epoch;
	ua_xact_inline(x, UA_INST_CMD_SYNCH, from->synch, 0, 0);
	ua_xact_inline(x, UA_INST_CMD_SYNCH, to->synch, to->lease[to->n_res].base, 0);
	input[0] = to->synch & 0xffff;
	input[1] = to->synch >> 16;
	for (k = 0; k < 2; k++) {
		if (input[k] == UA_INST_SPAN_NONE)
			continue;
		ua_xact_inline(x, UA_INST_CMD_INPUT, input[k], UA_INST_INPUT_SPAN,
			       UA_INST_SPAN_NONE);
		ua_xact_inline(x, UA_INST_CMD_INPUT, input[k], UA_INST_INPUT_SPAN,
			       UA_INST_SPAN_NONE);
		ua_xact_inline(x, UA_INST_CMD_INPUT, input[k], UA_INST_INPUT_ROUTE,
			       UA_INST_ROUTE_NONE);
	}
	mutex_unlock(&ua->lock);
	ret = ua_xact_run(ua, x, UA_XACT_WAIT_MS);
	mutex_lock(&ua->lock);
	if (!ret && (from->lost || to->lost || h->epoch != req->epoch))
		ret = -ESTALE;
	if (!ret) {
		/* Ownership is transferred only after the route transaction is proven. */
		if (to->unison) {
			if (from->analog_owned)
				to->analog_base = from->analog_base;
			ret = ua_unison_apply_locked(ua, &to->analog_current);
		} else if (from->analog_owned) {
			mutex_unlock(&ua->lock);
			ret = ua_unison_restore(ua, req->epoch, &from->analog_base);
			mutex_lock(&ua->lock);
		}
		if (!ret && to->unison) {
			mutex_unlock(&ua->lock);
			ret = ua_unison_drain(ua, req->epoch, NULL);
			mutex_lock(&ua->lock);
		}
		if (!ret) {
			if (from->analog_owned && !to->unison)
				ua_unison_set_owned_locked(ua, from->synch, false);
			from->analog_owned = false;
			to->analog_owned = to->unison;
			from->started = false;
			to->started = true;
			to->unison_begun = false;
			to->route_pending = false;
		}
	}
	if (ret && (from->analog_owned || to->unison)) {
		ua_inst_analog_failed(ua, from, ret);
		ua_inst_analog_failed(ua, to, ret);
	}
	ua_xact_done(ua, x);
unlock:
	mutex_unlock(&ua->lock);
	mutex_unlock(&h->mutex);
	return ret;
}

/*
 * UA_PLUGIN_INST_START: route an initialized STAGE instance on its inputs, as
 * CREATE with START would have, when no instance owns them. A chain whose
 * startup is over one command page is created STAGE and initialized with
 * SERVICE writes; without an anchor to SWAP from it would never be routed.
 */
static int ua_plugin_start_staged(struct ua_device *ua, struct ua_file *uf,
				  const struct ua_plugin_instance *req)
{
	struct ua_plugin_host *h = ua->host;
	struct ua_plugin_inst *in, *other;
	u32 generation;
	int ret;

	if (!req->handle || !req->epoch || req->flags || req->render_id || req->dsp ||
	    req->n_resources || req->n_private || req->resources || req->privates ||
	    memchr_inv(req->reserved, 0, sizeof(req->reserved)))
		return -EINVAL;
	if (mutex_lock_killable(&h->mutex))
		return -EINTR;
	mutex_lock(&ua->lock);
	in = ua_inst_find(h, uf, req->handle);
	ret = !in ? -ENOENT : 0;
	if (!ret && h->mkii_insert_id &&
	    (!ua_mkii_instance_confirmed(h, in) ||
	     !ua_mkii_insert_ready(ua, h->mkii_live_insert, true)))
		ret = -EPERM;
	if (!ret && (in->unison || !in->loaded || in->started || in->route_pending ||
		     !in->strip_override))
		ret = -EPERM;
	if (!ret && (in->lost || !in->placed || in->epoch != req->epoch ||
		     h->epoch != req->epoch || !ua_plugin_dsp_admitted(ua, in->dsp)))
		ret = -ESTALE;
	if (!ret && in->mkii_source &&
	    ua_mkii_input_source(ua, in->synch & 1, false) != in->mkii_source)
		ret = -EBUSY;
	if (!ret) {
		list_for_each_entry (other, &h->instances, node)
			if (other != in && other->placed && !other->lost &&
			    (h->mkii_virtual > 1 || other->started || other->route_pending) &&
			    ua_inst_inputs_overlap(in->synch, other->synch)) {
				ret = -EBUSY;
				break;
			}
	}
	if (!ret)
		ret = ua_strips_override_target(ua, in->dsp, in->synch, req->epoch, &generation, 0);
	if (!ret && generation != in->strip_generation)
		ret = -ESTALE;
	if (ret)
		goto out;
	if (h->mkii_virtual > 1)
		h->mkii_writing = true;
	mutex_unlock(&ua->lock);
	ret = ua_inst_start(ua, in, NULL, 0, in->synch, true);
	mutex_lock(&ua->lock);
	if (h->mkii_virtual > 1)
		h->mkii_writing = false;
	if (!ret && (in->lost || h->epoch != req->epoch))
		ret = -ESTALE;
	if (h->mkii_insert_id) {
		if (h->mkii_virtual <= 1)
			h->mkii_started = !ret;
		if (ret && (!h->mkii_live_insert || in->started))
			h->mkii_failed = true;
	}
	if (!ret)
		dev_info(&ua->pdev->dev, "plug-in host: instance %u started on its DSP input\n",
			 in->handle);
out:
	mutex_unlock(&ua->lock);
	mutex_unlock(&h->mutex);
	return ret;
}

static long ua_plugin_unison_lifecycle(struct ua_device *ua, struct ua_file *uf,
				       struct ua_plugin_instance *req)
{
	struct ua_plugin_host *h = ua->host;
	struct ua_plugin_inst *in, *other;
	u32 generation, seq = 0;
	int ret;
	bool begin = req->op == UA_PLUGIN_INST_BEGIN_UNISON;
	if (!req->handle || !req->epoch || req->flags || req->render_id || req->dsp ||
	    req->n_resources || req->n_private || req->resources || req->privates ||
	    memchr_inv(req->reserved, 0, sizeof(req->reserved)))
		return -EINVAL;
	if (mutex_lock_killable(&h->mutex))
		return -EINTR;
	mutex_lock(&ua->lock);
	in = ua_inst_find(h, uf, req->handle);
	ret = !in ? -ENOENT : 0;
	if (!ret && (in->lost || !in->placed || in->epoch != req->epoch || h->epoch != req->epoch ||
		     !ua_plugin_dsp_admitted(ua, in->dsp)))
		ret = -ESTALE;
	if (!ret && (!in->unison || !in->loaded || in->started))
		ret = -EPERM;
	if (ret)
		goto out;
	ret = ua_strips_override_target(ua, in->dsp, in->synch, req->epoch, &generation, 0);
	if (ret)
		goto out;
	if (generation != in->strip_generation) {
		ret = -ESTALE;
		goto out;
	}
	if (begin) {
		list_for_each_entry (other, &h->instances, node) {
			if (other != in && other->owner != uf && other->placed && !other->lost &&
			    (other->started || other->route_pending) &&
			    ua_inst_inputs_overlap(in->synch, other->synch)) {
				ret = -EBUSY;
				goto out;
			}
		}
		if (in->analog_owned || in->unison_begun) {
			ret = -EALREADY;
			goto out;
		}
		mutex_unlock(&ua->lock);
		ret = ua_unison_drain(ua, in->epoch, NULL);
		mutex_lock(&ua->lock);
		if (!ret && (in->lost || h->epoch != req->epoch))
			ret = -ESTALE;
		if (!ret)
			ret = ua_unison_capture_locked(ua, in->synch, &in->analog_base);
		if (!ret) {
			in->analog_rollback = in->analog_current;
			in->analog_current = in->analog_base;
			in->analog_owned = true;
			in->unison_begun = true;
			in->route_pending = true;
			ua_unison_set_owned_locked(ua, in->synch, true);
		}
		mutex_unlock(&ua->lock);
		if (!ret)
			ret = ua_inst_analog_bootstrap(ua, in, &seq);
		mutex_lock(&ua->lock);
	} else {
		if (!in->analog_owned || !in->unison_begun) {
			ret = -EPERM;
			goto out;
		}
		list_for_each_entry (other, &h->instances, node)
			if (other != in && other->placed && !other->lost &&
			    (other->started || other->route_pending) &&
			    ua_inst_inputs_overlap(in->synch, other->synch)) {
				ret = -EBUSY;
				goto out;
			}
		mutex_unlock(&ua->lock);
		ret = ua_inst_start(ua, in, NULL, 0, in->synch, true);
		if (!ret)
			ret = ua_unison_drain(ua, in->epoch, &seq);
		mutex_lock(&ua->lock);
		if (!ret && (in->lost || h->epoch != req->epoch))
			ret = -ESTALE;
		if (ret)
			ua_inst_analog_failed(ua, in, ret);
		else
			in->unison_begun = false;
	}
out:
	if (!ret) {
		req->reserved[4] = seq;
		req->reserved[5] = 1;
	}
	mutex_unlock(&ua->lock);
	mutex_unlock(&h->mutex);
	return ret;
}

static long ua_plugin_unison_params(struct ua_device *ua, struct ua_file *uf,
				    struct ua_plugin_instance *req)
{
	struct ua_plugin_host *h = ua->host;
	struct ua_plugin_inst *in;
	u32 *words = NULL, nw = req->reserved[1], seq = 0;
	u64 ptr = (u64)req->reserved[3] << 32 | req->reserved[2];
	int ret;
	if (!req->handle || !req->epoch || req->flags || req->render_id || req->dsp ||
	    req->n_resources || req->n_private || req->resources || req->privates ||
	    req->reserved[0] || req->reserved[4] || req->reserved[5] || nw % 3 ||
	    nw > UA_PLUGIN_UNISON_WORDS_MAX || (!nw && ptr) || (nw && !ptr))
		return -EINVAL;
	if (nw) {
		words = kvmalloc_array(nw, sizeof(*words), GFP_KERNEL);
		if (!words)
			return -ENOMEM;
		if (copy_from_user(words, u64_to_user_ptr(ptr), nw * sizeof(*words))) {
			kvfree(words);
			return -EFAULT;
		}
	}
	if (mutex_lock_killable(&h->mutex)) {
		kvfree(words);
		return -EINTR;
	}
	mutex_lock(&ua->lock);
	in = ua_inst_find(h, uf, req->handle);
	ret = !in ? -ENOENT : 0;
	if (!ret && (in->lost || in->epoch != req->epoch || h->epoch != req->epoch ||
		     !ua_plugin_dsp_admitted(ua, in->dsp)))
		ret = -ESTALE;
	if (!ret && (!in->unison || (!in->started && !in->unison_begun) || !in->loaded ||
		     !in->analog_owned))
		ret = -EPERM;
	if (!ret && nw)
		ret = ua_unison_patch_locked(ua, &in->analog_current, words, nw);
	mutex_unlock(&ua->lock);
	if (!ret) {
		ret = ua_unison_drain(ua, req->epoch, &seq);
		if (ret) {
			mutex_lock(&ua->lock);
			ua_inst_analog_failed(ua, in, ret);
			mutex_unlock(&ua->lock);
		}
	}
	if (!ret) {
		req->reserved[4] = seq;
		req->reserved[5] = 1;
	}
	mutex_unlock(&h->mutex);
	kvfree(words);
	return ret;
}

long ua_plugin_ioctl_delay(struct ua_device *ua, unsigned long arg)
{
	struct ua_plugin_delay q;
	u32 values[3][4];
	int ret;

	if (!ua_plugin_host_enabled())
		return -EOPNOTSUPP;
	if (copy_from_user(&q, (void __user *)arg, sizeof(q)))
		return -EFAULT;
	if (q.struct_size != sizeof(q) || q.flags & ~7u ||
	    (q.flags && (!q.epoch || q.input_mask != 0xf)) ||
	    (!q.flags && (q.epoch || q.generation || q.input_mask ||
			 memchr_inv(q.record, 0, sizeof(q.record)) ||
			 memchr_inv(q.monitor, 0, sizeof(q.monitor)) ||
			 memchr_inv(q.capacity, 0, sizeof(q.capacity)))))
		return -EINVAL;
	memcpy(values[0], q.record, sizeof(q.record));
	memcpy(values[1], q.monitor, sizeof(q.monitor));
	memcpy(values[2], q.capacity, sizeof(q.capacity));
	ret = ua_strips_delay(ua, &q.epoch, &q.generation, q.flags, values);
	if (ret)
		return ret;
	memcpy(q.record, values[0], sizeof(q.record));
	memcpy(q.monitor, values[1], sizeof(q.monitor));
	memcpy(q.capacity, values[2], sizeof(q.capacity));
	q.input_mask = 0xf;
	return copy_to_user((void __user *)arg, &q, sizeof(q)) ? -EFAULT : 0;
}

/* UA_INSTANCE_END */

/*
 * UA_IOCTL_PLUGIN_INSTANCE.  Out fields are copied back on success and,
 * for CREATE, when the device's answer refused (-EACCES), so the caller
 * sees which state refused it.
 */
long ua_plugin_ioctl_instance(struct ua_device *ua, struct ua_file *uf,
			      unsigned long arg)
{
	struct ua_plugin_instance req;
	struct ua_plugin_private *priv = NULL;
	struct ua_memspec_row *rows = NULL;
	u32 *cmd = NULL;
	u8 (*sha)[32] = NULL;
	unsigned int i, nw = 0, nids = 0;
	u32 taps[2] = {};
	struct ua_mkii_chain chain = {};
	const struct ua_mkii_classic *profile = NULL;
	u32 ids[5], carrier = 0x846;	/* the strip a START/STAGE replaces */
	long ret;

	if (!ua_plugin_host_enabled())
		return -EOPNOTSUPP;
	if (copy_from_user(&req, (void __user *)arg, sizeof(req)))
		return -EFAULT;
	if (req.struct_size != sizeof(req) || req.license_state || req.license_word)
		return -EINVAL;
	if (ua->host->mkii_insert_id) {
		switch (req.op) {
		case UA_PLUGIN_INST_CREATE:
			if ((!ua->host->mkii_live_insert && req.render_id != ua->host->mkii_insert_id) ||
			    req.dsp != 1 ||
			    req.flags != (UA_PLUGIN_CREATE_F_STAGE | UA_PLUGIN_CREATE_F_CHAIN) ||
			    (ua->host->mkii_virtual ?
			     (!ua_mkii_virtual_synch(ua->host, req.reserved[0]) &&
			      !(ua_mkii_member(req.render_id, 0) &&
				ua_mkii_input_synch(ua->host, req.reserved[0])) &&
			      !(ua_mkii_stereo_delay(req.render_id) >= 0 &&
				ua_mkii_stereo_synch(ua->host, req.reserved[0]))) :
			     req.reserved[0] != (UA_INST_SPAN_NONE << 16)))
				return -EPERM;
			break;
		case UA_PLUGIN_INST_START:
		case UA_PLUGIN_INST_SERVICE:
		case UA_PLUGIN_INST_DESTROY:
			break;
		default:
			return -EOPNOTSUPP;
		}
	}
	if (req.op == UA_PLUGIN_INST_BEGIN_UNISON || req.op == UA_PLUGIN_INST_ACTIVATE_UNISON) {
		ret = ua_plugin_unison_lifecycle(ua, uf, &req);
		if (!ret && copy_to_user((void __user *)arg, &req, sizeof(req)))
			ret = -EFAULT;
		return ret;
	}
	if (req.op == UA_PLUGIN_INST_UNISON_PARAMS) {
		ret = ua_plugin_unison_params(ua, uf, &req);
		if (!ret && copy_to_user((void __user *)arg, &req, sizeof(req)))
			ret = -EFAULT;
		return ret;
	}
	if (req.op == UA_PLUGIN_INST_SERVICE)
		return ua_plugin_ioctl_service(ua, uf, &req);
	if (req.op == UA_PLUGIN_INST_SWAP)
		return ua_plugin_swap(ua, uf, &req);
	if (req.op == UA_PLUGIN_INST_START)
		return ua_plugin_start_staged(ua, uf, &req);
	if (req.op == UA_PLUGIN_INST_CREATE &&
	    (req.flags & (UA_PLUGIN_CREATE_F_START | UA_PLUGIN_CREATE_F_STAGE))) {
		nw = req.reserved[1];
		if ((req.flags & (UA_PLUGIN_CREATE_F_START | UA_PLUGIN_CREATE_F_STAGE)) ==
		    (UA_PLUGIN_CREATE_F_START | UA_PLUGIN_CREATE_F_STAGE) ||
		    req.dsp == UA_PLUGIN_DSP_ANY ||
		    (req.reserved[0] & 0xffff) >= UA_INST_SPAN_NONE ||
		    (req.reserved[0] >> 16) > UA_INST_SPAN_NONE ||
		    (req.reserved[0] & 0xffff) == (req.reserved[0] >> 16) ||
		    nw < 4 || nw > UA_PLUGIN_CMD_WORDS_MAX ||
		    ((req.reserved[4] || req.reserved[5]) &&
		     req.dsp == UA_PLUGIN_DSP_ANY))
			return -EINVAL;
	} else if (memchr_inv(req.reserved, 0, sizeof(req.reserved))) {
		return -EINVAL;
	}
	if (req.struct_size != sizeof(req) ||
	    req.epoch || req.license_state || req.license_word)
		return -EINVAL;

	switch (req.op) {
	case UA_PLUGIN_INST_DESTROY:
		if (req.flags || !req.handle)
			return -EINVAL;
		return ua_plugin_destroy(ua, uf, req.handle);
	case UA_PLUGIN_INST_CREATE:
		break;
	default:
		return -EINVAL;
	}

 if ((req.flags & (UA_PLUGIN_CREATE_F_UNISON | UA_PLUGIN_CREATE_F_START)) ==
     (UA_PLUGIN_CREATE_F_UNISON | UA_PLUGIN_CREATE_F_START))
  return -EOPNOTSUPP;
	if ((req.flags & UA_PLUGIN_CREATE_F_UNISON) &&
	    !(req.flags & UA_PLUGIN_CREATE_F_CHAIN))
		return -EINVAL;
	if ((req.flags & UA_PLUGIN_CREATE_F_CHAIN) &&
	    (!(req.flags & (UA_PLUGIN_CREATE_F_START | UA_PLUGIN_CREATE_F_STAGE)) ||
	     (req.flags & UA_PLUGIN_CREATE_F_CHECK)))
		return -EINVAL;
	if (req.handle ||
	    (req.flags & ~(UA_PLUGIN_CREATE_F_CHECK | UA_PLUGIN_CREATE_F_START |
		       UA_PLUGIN_CREATE_F_STAGE | UA_PLUGIN_CREATE_F_CHAIN |
		       UA_PLUGIN_CREATE_F_UNISON)) ||
	    ((req.flags & UA_PLUGIN_CREATE_F_CHECK) &&
	     (req.flags & UA_PLUGIN_CREATE_F_STAGE)) ||
	    (req.dsp != UA_PLUGIN_DSP_ANY && req.dsp >= ua->num_dsps))
		return -EINVAL;
	if (!(req.flags & UA_PLUGIN_CREATE_F_CHECK) &&
	    (!req.n_resources || req.n_resources > UA_PLUGIN_RES_MAX ||
	     !req.n_private || req.n_private > UA_PLUGIN_PRIV_MAX))
		return -EINVAL;
	if (req.flags & UA_PLUGIN_CREATE_F_CHECK) {
		req.n_resources = 0;
		req.n_private = 0;
	} else {
		ret = -ENOMEM;
		sha = kvmalloc_array(req.n_resources, sizeof(*sha), GFP_KERNEL);
		priv = kvmalloc_array(req.n_private, sizeof(*priv), GFP_KERNEL);
		rows = kvmalloc_array(req.n_private, sizeof(*rows), GFP_KERNEL);
		if (!sha || !priv || !rows)
			goto out;
		ret = -EFAULT;
		if (copy_from_user(sha, u64_to_user_ptr(req.resources),
				   req.n_resources * sizeof(*sha)) ||
		    copy_from_user(priv, u64_to_user_ptr(req.privates),
				   req.n_private * sizeof(*priv)))
			goto out;
		for (i = 0; i < req.n_private; i++)
			rows[i] = (struct ua_memspec_row){ priv[i].pool,
				priv[i].dwords, priv[i].link, priv[i].flags };
		/* the rows are checked whole before the device is asked */
		ret = ua_inst_check_rows(rows, req.n_private);
		if (ret)
			goto out;
		if (nw) {
			ret = -ENOMEM;
			cmd = kvmalloc_array(nw, sizeof(*cmd), GFP_KERNEL);
			if (!cmd)
				goto out;
			ret = -EFAULT;
			if (copy_from_user(cmd, u64_to_user_ptr((u64)req.reserved[3] << 32 |
							       req.reserved[2]),
					   nw * sizeof(*cmd)))
				goto out;
			/* UA's WRITEs, inside their rows, clear of the links */
			ret = ua_inst_check_cmds(rows, req.n_private, cmd, nw);
			if (ret < 0)
				goto out;
		}
		if (nw) {
			ret = ua_inst_chain_ids(rows, req.n_private, cmd, nw,
				!!(req.flags & UA_PLUGIN_CREATE_F_CHAIN),
				!!(req.flags & UA_PLUGIN_CREATE_F_UNISON), req.render_id, ids, &nids,
				&carrier);
			if (ret)
				goto out;
		}
	}

	if (ua->host->mkii_insert_id) {
		bool input = ua_mkii_input_synch(ua->host, req.reserved[0]);

		ret = -EPERM;
		if (!nids || (!input && nids != 1) ||
		    carrier != (ua->host->mkii_virtual && !input ? 0x83e : 0x846))
			goto out;
		if (ua->host->mkii_live_insert) {
			if (input && nids > 1) {
				if (!ua_mkii_input_chain(&chain, &req, sha, rows, cmd, ids, nids))
					goto out;
				profile = chain.effect;
			} else {
				profile = ua_mkii_live_recipe(&req, sha, rows, cmd,
							      ua->host->mkii_virtual == 4);
			}
			if (!profile || profile->input != input ||
			    profile->stereo != ua_mkii_stereo_synch(ua->host, req.reserved[0]) ||
			    (ua->host->mkii_virtual > 1 && profile->id == 2181 && !profile->stereo))
				goto out;
		} else {
			profile = ua->host->mkii_classic;
			if (profile && !ua_classic_recipe(profile, &req, sha, rows, cmd))
				goto out;
		}
#ifdef UA_BX20_DIAGNOSTIC
		if (req.render_id == 2181 && (!profile || !profile->stereo || !ua_bx20_manifest()))
			goto out;
#endif
		if (!chain.count && !ua_mkii_insert_recipe(rows, req.n_private, cmd, nw, ua->host, profile, taps))
			goto out;
	}
	ret = ua_plugin_create(ua, uf, &req, (const u8 (*)[32])sha, rows, cmd, ids, nids,
			       carrier, taps, profile, &chain);
	if ((!ret || ret == -EACCES) &&
	    copy_to_user((void __user *)arg, &req, sizeof(req)))
		ret = -EFAULT;
out:
	kvfree(sha);
	kvfree(priv);
	kvfree(rows);
	kvfree(cmd);
	return ret;
}
