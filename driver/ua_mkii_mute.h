/* SPDX-License-Identifier: GPL-2.0-only */
/* Included by ua_core.c. One write-only control, lease and transaction
 * for one-way mute, full-range outputs or outputs plus ordinary preamps.
 * The ordinary ALSA mixer and raw device stay closed on all profiles.
 */
enum ua_mkii_operation {
	UA_MKII_LEVEL = 1,
	UA_MKII_MUTE = 2,
	UA_MKII_SEND1 = 3,
	UA_MKII_SEND2 = 4,
	UA_MKII_HP = 5,
	UA_MKII_DIM = 6,
	UA_MKII_MONO = 7,
	UA_MKII_GAIN1 = 8,
	UA_MKII_GAIN2 = 9,
	/* 10 and 11 are retired. */
	UA_MKII_LOWCUT1 = 12,
	UA_MKII_LOWCUT2 = 13,
	UA_MKII_PHASE1 = 14,
	UA_MKII_PHASE2 = 15,
	UA_MKII_MICLINE1 = 16,
	UA_MKII_MICLINE2 = 17,
	UA_MKII_MICPAD1 = 18,
	UA_MKII_MICPAD2 = 19,
	UA_MKII_LINK = 20,
	/* Leave 21 and 22 reserved for the separate 48V controls. */
	UA_MKII_RENEW = 23,
};

static enum ua_mkii_offer ua_mkii_profile(struct ua_device *ua)
{
	if (!ua->mkii_duplex || mkii_mute_on == mkii_outputs ||
	    (mkii_preamps && !mkii_outputs) || (mkii_direct && !mkii_preamps))
		return UA_MKII_NO_CONTROL;
	if (mkii_preamps)
		return UA_MKII_PANEL;
	return mkii_outputs ? UA_MKII_OUTPUTS : UA_MKII_MUTE_ONLY;
}

static void ua_mkii_mute_retire(struct ua_device *ua)
{
	unsigned long flags;

	spin_lock_irqsave(&ua->audio.timer_lock, flags);
	ua->audio.mkii_mute_stopped = true;
	spin_unlock_irqrestore(&ua->audio.timer_lock, flags);
}

static bool ua_mkii_mute_fresh(struct ua_device *ua)
{
	return ua->mkii_panel_sample_ns &&
		ktime_get_boottime_ns() - ua->mkii_panel_sample_ns < 200 * NSEC_PER_MSEC;
}

/* dma_sem read, audio lock and timer_lock held through the last post or receipt. */
static bool ua_mkii_duplex_locked(struct ua_device *ua, u64 expires)
{
	struct ua_audio *a = &ua->audio;

	return a->play_sub && a->rec_sub &&
		a->stream_rate[UA_DIR_PLAY] == 48000 && a->stream_rate[UA_DIR_REC] == 48000 &&
		!atomic_read(&ua->shutdown) && !READ_ONCE(ua->mkii_pcm_failed) &&
		a->transport_running && a->transport_gen == 1 && !a->mkii_mute_stopped &&
		a->running_subs == (BIT(UA_DIR_PLAY) | BIT(UA_DIR_REC)) &&
		READ_ONCE(a->dsp_service_running) && a->period_timer_running &&
		!a->irq_subs && !a->irq_dead && !a->ax_fault_latch &&
		!READ_ONCE(a->mkii_play_stopped) && !READ_ONCE(a->mkii_staging) &&
		smp_load_acquire(&a->mkii_play_ready) && ua_mkii_mute_fresh(ua) &&
		(!mkii_direct || ua_mkii_lease_available_locked(ua)) &&
		ktime_get_boottime_ns() < expires;
}

/* Only these posts may advance the batch. Consume the pending mask
 * on the zero pass so a later software or hardware retreat cannot repeat it.
 */
static void ua_mkii_mute_post(struct ua_device *ua)
{
	ua_mixer_post_settings(ua, true);
	if (ua->mkii_output.published)
		ua->mkii_output.pending = 0;
}

/* The last PCI read can stall. Recheck time, STOP and teardown after it,
 * with the same locks held through publication or the final receipt.
 * No PCI reads or sleeping under timer_lock. Signals may cancel the
 * initial write. After publication finish the zero pass and verification
 * within the original deadline, even if the caller receives a signal.
 * Only retirement of a live send may require a separate drain below.
 */
static bool ua_mkii_mute_fence(struct ua_device *ua, u64 expires, bool publish)
{
	struct ua_audio *a = &ua->audio;
	unsigned long flags;
	bool ok;

	if (!down_read_trylock(&a->dma_sem))
		return false;
	/* close detaches the pointers before clearing the open mask.
	 * hw_free clears the stream rates under ua->lock.
	 */
	spin_lock_irqsave(&a->lock, flags);
	spin_lock(&a->timer_lock);
	ok = ua_mkii_duplex_locked(ua, expires) &&
		(!publish || !mkii_direct || (ua->mkii_output.edit_mask ?
			ua->lease.owner == task_tgid(current) : !ua_mkii_lease_enabled_locked(ua))) &&
		(!publish || ua->mixer_zero_pending || !signal_pending(current));
	if (ok && publish)
		ua_mkii_mute_post(ua);
	spin_unlock(&a->timer_lock);
	spin_unlock_irqrestore(&a->lock, flags);
	up_read(&a->dma_sem);
	return ok;
}

#define UA_MKII_TRANSITIONS (BIT(12) | BIT(13))
#define UA_MKII_LINK_BITS (BIT(2) | BIT(8))

static bool ua_mkii_native_clock(const struct ua_audio *a)
{
	return a->connected && a->mkii_clock_confirmed && a->sample_rate == 48000 &&
		a->rate_acked == 48000 && a->clock_source == 0x0c && a->rate_index == 2;
}

/* In addition to ua_mkii_cached_ready's phantom and front jack checks.
 * On the very first clear page of a posted unlink the gains can already
 * move independently. Never relax the range or ownership checks.
 */
static bool ua_mkii_pair_ready(const struct ua_device *ua, bool unlinking)
{
	const struct ua_audio *a = &ua->audio;
	const u32 *rb = ua->mixer_rb_data;
	u32 flags = rb[0];
	unsigned int ch;

	if (!ua_mkii_native_clock(a) || !ua->host || ua->host->n_instances ||
	    (rb[3] & UA_MKII_TRANSITIONS) ||
	    UA_RB_PREAMP_LINK(flags, 0) != UA_RB_PREAMP_LINK(flags, 1) ||
	    UA_RB_PREAMP_PAD(flags, 0) != UA_RB_PREAMP_PAD(flags, 1) ||
	    UA_RB_PREAMP_LOWCUT(flags, 0) != UA_RB_PREAMP_LOWCUT(flags, 1) ||
	    UA_RB_PREAMP_PHASE(flags, 0) != UA_RB_PREAMP_PHASE(flags, 1))
		return false;
	for (ch = 0; ch < 2; ch++) {
		u32 code = UA_RB_PREAMP_GAINC(rb[3], ch);

		if (!UA_RB_PREAMP_MICLINE(flags, ch) || !code || code > 56 ||
		    a->preamp[ch].custom || a->preamp[ch].unison_owned)
			return false;
	}
	return (unlinking && !(flags & UA_MKII_LINK_BITS)) ||
		UA_RB_PREAMP_GAINC(rb[3], 0) == UA_RB_PREAMP_GAINC(rb[3], 1);
}

/* Only control operations on the running duplex may admit a linked pair.
 * PCM open, prepare and peer join use ua_mkii_admission_ready instead.
 */
static bool ua_mkii_running_panel(struct ua_device *ua)
{
	return ua->mkii_prepared && ua->audio.transport_running &&
		ua->mkii_pcm_open == (BIT(SNDRV_PCM_STREAM_CAPTURE) | BIT(SNDRV_PCM_STREAM_PLAYBACK)) &&
		ua_mkii_cached_ready(ua) &&
		(!(ua->mixer_rb_data[0] & UA_MKII_LINK_BITS) ||
		 (ua_mkii_profile(ua) == UA_MKII_PANEL && ua_mkii_pair_ready(ua, false)));
}

static bool ua_mkii_mute_pcm_ready(struct ua_device *ua)
{
	if (ua->mkii_output.edit_mask)
		return ua_mkii_running_transport(ua) && !ua_mkii_direct_idle(ua);
	return ua_mkii_running_panel(ua) && ua_mkii_transport_ready(ua);
}

/* The full-range profile may accept independent panel motion after a
 * post. Check the cached input, route and PCM constraints on every page.
 * The waiter additionally validates the live link at actuation.
 */
static bool ua_mkii_output_ready(struct ua_device *ua)
{
	return ua->mixer_ready && READ_ONCE(ua->audio.dsp_service_count) >= 5 &&
		ua_mkii_running_panel(ua) && (mkii_direct || !ua_strips_mkii_monitor(ua)) &&
		ua_mkii_mute_fence(ua, S64_MAX, false);
}

static bool ua_mkii_page_ready(struct ua_device *ua)
{
	const u32 *rb = ua->mixer_rb_data;

	return ua_mkii_mute_fresh(ua) && ua->audio.transport_running &&
		READ_ONCE(ua->audio.running_subs) == (BIT(UA_DIR_PLAY) | BIT(UA_DIR_REC)) &&
		rb[0] != U32_MAX && rb[2] != U32_MAX && rb[3] != U32_MAX &&
		rb[6] != U32_MAX && rb[38] != U32_MAX && rb[39] != U32_MAX &&
		UA_RB_MON_VOLUME(rb[2]) <= 192 && UA_RB_HP1_VOLUME(rb[2]) <= 192 &&
		(UA_RB_HP_FOCUS_VALID(rb[0]) || UA_RB_SEL_INPUT(rb[3]) < 2) &&
		!UA_RB_ALTMON_SEL(rb[6]) && !UA_RB_TALKBACK(rb[6]) &&
		(mkii_outputs ? ua_mkii_output_ready(ua) : !(rb[0] & UA_MKII_LINK_BITS));
}

/* LINK or either transition withholds both preamps. Check raw GainC before
 * the display decoder clamps reserved codes to 65 dB.
 */
static u32 ua_mkii_gain_mask(const struct ua_device *ua)
{
	const u32 *rb = ua->mixer_rb_data;
	unsigned int ch;
	u32 mask = 0;

	if (!mkii_preamps || (rb[0] & UA_MKII_LINK_BITS) || (rb[3] & UA_MKII_TRANSITIONS))
		return 0;
	for (ch = 0; ch < 2; ch++) {
		const struct ua_preamp_state *p = &ua->audio.preamp[ch];
		u32 code = UA_RB_PREAMP_GAINC(rb[3], ch);

		if (!p->custom && !p->unison_owned && code <= 56 &&
		    (code || UA_RB_PREAMP_MICLINE(rb[0], ch)))
			mask |= BIT(ch);
	}
	return mask;
}

/* Additional checks on a valid duplex page with both sends off. This
 * cold profile has no clock conversion or physical insert path. The
 * pulse allowance is zero for offers and through initial publication.
 */
static u32 ua_mkii_relay_mask(const struct ua_device *ua, u32 pulse)
{
	const struct ua_audio *a = &ua->audio;
	const u32 *rb = ua->mixer_rb_data;
	u32 mask = BIT(0) | BIT(1); /* both sources */
	unsigned int ch;

	if (!ua_mkii_native_clock(a) || (rb[0] & UA_MKII_LINK_BITS) ||
	    UA_RB_MON_VOLUME(rb[2]) || !UA_RB_MON_MUTE(rb[2]) ||
	    UA_RB_MON_DIM(rb[2]) || UA_RB_MON_MONO(rb[2]) ||
	    (rb[3] & UA_MKII_TRANSITIONS & ~pulse))
		return 0;
	for (ch = 0; ch < 2; ch++) {
		u32 code = UA_RB_PREAMP_GAINC(rb[3], ch);

		if (!code || code > 38 || a->preamp[ch].custom || a->preamp[ch].unison_owned)
			return 0;
		if (!UA_RB_PREAMP_MICLINE(rb[0], ch))
			mask |= BIT(2 + ch); /* PAD only on the addressed MIC */
	}
	return mask;
}

static bool ua_mkii_source_ready(const struct ua_device *ua, u32 gain_mask)
{
	const struct ua_mkii_output *s = &ua->mkii_output;

	if (s->scope == UA_MKII_PAIR_EDIT)
		return ua_mkii_pair_ready(ua, s->published && !s->batch[0].value);
	if (s->relay)
		return ua_mkii_relay_mask(ua, s->published ? BIT(12 + s->channel) : 0) & s->relay;
	return s->scope == UA_MKII_OUTPUT_EDIT || ((gain_mask & BIT(s->channel)) &&
		UA_RB_PREAMP_MICLINE(ua->mixer_rb_data[0], s->channel) == s->line);
}

/* Keep the first rejection even if another page arrives before the
 * waiter wakes. A mailbox or deadline failure uses the last cached page.
 */
static void ua_mkii_mute_fail(struct ua_device *ua)
{
	struct ua_mkii_output *s = &ua->mkii_output;

	if (s->relay && !s->failed)
		dev_warn(&ua->pdev->dev,
			 "MkII relay %#x target %#x unconfirmed at generation %llu, words 0/2/3/6 %08x %08x %08x %08x\n",
			 s->relay, s->batch[0].value, ua->mixer_rb_generation,
			 ua->mixer_rb_data[0], ua->mixer_rb_data[2],
			 ua->mixer_rb_data[3], ua->mixer_rb_data[6]);
	s->failed = true;
}

/* The preceding serviced page is the baseline at publication. Each
 * subsequent page may change only the requested bit, HP, focus and one
 * optional pulse. A rising edge needs the old setting on the preceding
 * page. A falling edge needs the target on this page. Together with the
 * reversal check this excludes late, short and repeated pulses.
 */
static bool ua_mkii_relay_step(const struct ua_mkii_setting *field, u32 pulse,
			       const u32 *old, const u32 *rb)
{
	if (((old[0] ^ rb[0]) & ~(field->mask | GENMASK(27, 26))) ||
	    ((old[2] ^ rb[2]) & ~GENMASK(15, 8)) ||
	    ((old[3] ^ rb[3]) & ~(pulse | GENMASK(30, 28))) || old[6] != rb[6])
		return false;
	if (!((old[3] ^ rb[3]) & pulse))
		return true;
	if (rb[3] & pulse)
		return (old[0] & field->mask) != field->value;
	return (rb[0] & field->mask) == field->value;
}

static void ua_mkii_send_lost(struct ua_device *ua)
{
	unsigned long flags;

	ua->mkii_output.direct_floor = ua->mixer_rb_generation;
	spin_lock_irqsave(&ua->audio.timer_lock, flags);
	ua_mkii_lease_retire_locked(ua);
	spin_unlock_irqrestore(&ua->audio.timer_lock, flags);
}

/* Observe every serviced page before rb_synced is replaced. During an
 * edit, remember even a physical change that reverses between
 * waiter wakes. An invalid page can never be repaired for this request.
 */
void ua_mkii_mute_observe(struct ua_device *ua)
{
	struct ua_mkii_output *s = &ua->mkii_output;
	const struct ua_mkii_setting *field = &s->batch[0];
	const u32 *old = ua->audio.rb_synced, *rb = ua->mixer_rb_data;
	u64 gen = ua->mixer_rb_generation;
	u32 pulse = s->published && s->relay ? BIT(12 + s->channel) : 0;
	bool continuous, other, pair = s->published && s->scope == UA_MKII_PAIR_EDIT;
	u32 gain_mask, delta, word;

	if (!ua_mkii_profile(ua))
		return;
	lockdep_assert_held(&ua->lock);
	continuous = s->generation + 1 == gen && ua->audio.rb_synced_valid;
	s->generation = gen;
	gain_mask = ua_mkii_gain_mask(ua);
	word = s->published ? field->index : 2;
	other = (word != 0 && old[0] != rb[0]) ||
		(word != 2 && old[2] != rb[2]) ||
		(word != 3 && ((old[3] ^ rb[3]) & ~pulse)) ||
		old[6] != rb[6] || (!pulse && !pair && gain_mask != s->gain_mask);
	s->gain_mask = gain_mask;
	if (mkii_direct && (!continuous || gain_mask != 3 || !ua_mkii_native_clock(&ua->audio) ||
			    !ua->host || ua->host->n_instances))
		ua_mkii_send_lost(ua);
	delta = old[word] ^ rb[word];
	if (mkii_outputs) {
		bool target = s->published && (rb[word] & field->mask) == field->value;

		/* Keep this generation visible even when the offer is zero.
		 * A relay pulse or LINK changes the gain mask by design.
		 * Pair validation still checks ownership of both inputs.
		 */
		if (!continuous || other || (delta && (!target || (delta & ~field->mask))))
			s->manual = gen;
		/* A third value or a reversal always ends verification. */
		if (s->published && (!continuous || !ua_mkii_source_ready(ua, gain_mask) ||
				     (!pair && ((old[0] ^ rb[0]) & UA_MKII_LINK_BITS)) ||
				     ((delta & field->mask) && !target) ||
				     (pulse && !ua_mkii_relay_step(field, pulse, old, rb))))
			ua_mkii_mute_fail(ua);
	}
	if (!ua_mkii_page_ready(ua) ||
	    (s->busy && !s->published && (s->relay || s->scope == UA_MKII_PAIR_EDIT) &&
	     !ua_mkii_source_ready(ua, gain_mask))) {
		s->since = 0;
		if (mkii_direct)
			ua_mkii_send_lost(ua);
		if (s->published)
			ua_mkii_mute_fail(ua);
		return;
	}

	/* Rebuild the baseline after any invalid page. Only the one-way
	 * profile keeps its previous generation across a rising mute.
	 */
	if (mkii_outputs && !s->since)
		s->manual = gen;
	if (!s->since || !continuous || other || ((old[3] ^ rb[3]) & pulse) ||
	    (delta && (mkii_outputs || rb[2] != (old[2] | BIT(16)))))
		s->since = gen;
}

static int ua_mkii_mailbox_mask(struct ua_device *ua, bool writing);

/* Ownership can change without another page. Retire that baseline until
 * the service observes a fresh page. Only put validates link and mailbox.
 */
enum ua_mkii_offer ua_mkii_mute_offer(struct ua_device *ua, u64 *since, u32 *relays, bool *link)
{
	enum ua_mkii_offer profile = ua_mkii_profile(ua);
	struct ua_mkii_output *s = &ua->mkii_output;
	int mask;

	lockdep_assert_held(&ua->lock);
	*relays = 0;
	*link = false;
	if (!profile)
		return UA_MKII_NO_CONTROL;
	*since = 0;
	if (!s->since || s->since > s->generation || s->generation != ua->mixer_rb_generation ||
	    s->busy || s->failed || !ua->mixer_ready || !ua->mixer_rb_seen || !ua->host ||
	    READ_ONCE(ua->audio.dsp_service_count) < 5)
		return profile;
	mask = ua_mkii_mailbox_mask(ua, false);
	if (mask < 0)
		return profile;
	if (s->gain_mask != ua_mkii_gain_mask(ua)) {
		s->since = 0;
		return profile;
	}
	if (mkii_outputs ? ua_mkii_output_ready(ua) :
	    !UA_RB_MON_MUTE(ua->mixer_rb_data[2]) && ua_mkii_mute_fence(ua, S64_MAX, false))
		*since = s->since;
	if (*since && profile == UA_MKII_PANEL && !mask) {
		*relays = ua_mkii_relay_mask(ua, 0);
		*link = ua_mkii_pair_ready(ua, false);
	} else if (profile == UA_MKII_PANEL && (ua->mixer_rb_data[0] & UA_MKII_LINK_BITS)) {
		/* The gain mask is already zero while linked. */
		s->since = 0;
	}
	return profile;
}

static bool ua_mkii_masks_clear(struct ua_device *ua)
{
	unsigned int i;

	for (i = 0; i < UA_MIXER_BATCH_COUNT; i++)
		if (ua->mixer_mask[i])
			return false;
	return true;
}

/* Match one exact batch before publication, between posts and after
 * the zero pass. No other dirty word can ride along with the zeroes.
 */
static bool ua_mkii_mailbox_private(struct ua_device *ua)
{
	struct ua_mkii_output *s = &ua->mkii_output;
	u32 wr = ua->mixer_seq_wr;

	if (s->mailbox_lost || !ua->mixer_ready || !ua_mkii_masks_clear(ua))
		return false;
	if (s->published && s->pending)
		return wr == s->seq + 1 && ua->mixer_dirty && ua->mixer_zero_pending == s->pending;
	return !ua->mixer_dirty && !ua->mixer_zero_pending && wr == s->seq + (s->published ? 2 : 0);
}

/* Consume even the service loop's intermediate observations. A bad
 * pair, including a retreat after acknowledgement, expires the baseline
 * permanently for this request. The waiter latches EIO if it published.
 * Sequence wrap is excluded at admission.
 */
bool ua_mkii_mute_sequence(struct ua_device *ua, u32 wr, u32 rd)
{
	struct ua_mkii_output *s = &ua->mkii_output;

	lockdep_assert_held(&ua->lock);
	if (wr != ua->mixer_seq_wr || rd < s->rd || rd > wr ||
	    (s->edit_mask && !ua_mkii_mailbox_private(ua))) {
		if (s->edit_mask) {
			s->mailbox_lost = s->published;
			ua_mkii_send_lost(ua);
		}
		s->since = 0;
		if (s->published)
			ua_mkii_mute_fail(ua);
		return false;
	}
	s->rd = rd;
	return true;
}

static int ua_mkii_mute_mailbox(struct ua_device *ua)
{
	u32 wr = ua->mixer_seq_wr, hw_wr, rd;

	if (!ua_mkii_mailbox_private(ua))
		return -EIO;
	hw_wr = ua_read(ua, UA_REG_MIXER_SEQ_WR);
	rd = ua_read(ua, UA_REG_MIXER_SEQ_RD);
	if (!ua_mkii_mute_sequence(ua, hw_wr, rd))
		return -EIO;
	return rd == wr ? 0 : -EAGAIN;
}

#include "ua_mkii_send.h"

/* Only the issuing process can reserve an active route for a settings
 * edit. The service and proc readers may inspect it from any process.
 */
static int ua_mkii_mailbox_mask(struct ua_device *ua, bool writing)
{
	unsigned long flags;
	int mask;
	bool ok;

	if (!mkii_direct)
		return 0;
	mask = ua_mkii_direct_mask(ua);
	if (mask < 0) {
		if (!ua->mkii_output.direct_busy)
			ua_mkii_send_lost(ua);
		return -ESTALE;
	}
	if (mask && (!ua_mkii_send_clean(ua) || !ua_mkii_send_panel(ua))) {
		ua_mkii_send_lost(ua);
		return -ESTALE;
	}
	spin_lock_irqsave(&ua->audio.timer_lock, flags);
	ok = ua_mkii_lease_available_locked(ua) && ua_mkii_lease_enabled_locked(ua) == !!mask &&
		(!mask || !writing || ua->lease.owner == task_tgid(current));
	spin_unlock_irqrestore(&ua->audio.timer_lock, flags);
	return ok ? mask : -ESTALE;
}

/* The publisher still owns both writer locks. After retirement, resolve
 * only the two acknowledgements and the exact outstanding zero pass.
 * The worker needs the rest of the same absolute budget for the rings.
 */
static bool ua_mkii_mute_drain(struct ua_device *ua)
{
	struct ua_mkii_output *s = &ua->mkii_output;
	unsigned long flags;
	u64 until, checked;
	bool live;
	int ret;

	for (;;) {
		spin_lock_irqsave(&ua->audio.timer_lock, flags);
		until = ua_mkii_send_until_locked(ua);
		spin_unlock_irqrestore(&ua->audio.timer_lock, flags);
		if (ktime_get_boottime_ns() >= until || !ua_mkii_mailbox_private(ua) ||
		    ua_mkii_direct_mask(ua) != s->edit_mask || !ua_mkii_mute_pcm_ready(ua))
			return false;
		ret = ua_mkii_mute_mailbox(ua);
		if (ret && ret != -EAGAIN)
			return false;

		spin_lock_irqsave(&ua->audio.timer_lock, flags);
		checked = ktime_get_boottime_ns();
		live = ua_mkii_lease_live_locked(ua) && checked < until;
		if (live && !ret && ua->mixer_dirty)
			ua_mkii_mute_post(ua);
		spin_unlock_irqrestore(&ua->audio.timer_lock, flags);
		if (!live || s->rd == s->seq + 2)
			return live;
		if (until - checked <= 5 * NSEC_PER_MSEC)
			return false;
		mutex_unlock(&ua->lock);
		msleep(5);
		mutex_lock(&ua->lock);
	}
}

static bool ua_mkii_mute_publish(struct ua_device *ua, u64 expires)
{
	struct ua_mkii_output *s = &ua->mkii_output;
	u32 saved[ARRAY_SIZE(s->batch)];
	unsigned int i;

	/* The mailbox check proved that all masks and pending bits were
	 * clear. Save the whole value, including any cached peer lane.
	 */
	for (i = 0; i < s->count; i++)
		saved[i] = ua->mixer_val[s->batch[i].index];
	for (i = 0; i < s->count; i++) {
		const struct ua_mkii_setting *f = &s->batch[i];

		if (ua_mixer_write_setting_locked(ua, f->index, f->value, f->mask))
			goto undo;
	}
	if (ua_mkii_mute_fence(ua, expires, true))
		return true;
undo:
	/* Nothing posted. Do not let a later service tick send the request. */
	for (i = 0; i < s->count; i++) {
		ua->mixer_val[s->batch[i].index] = saved[i];
		ua->mixer_mask[s->batch[i].index] = 0;
	}
	ua->mixer_dirty = false;
	return false;
}

/* Enter and leave with ua->lock held. Never infer success from the cache
 * of intended settings. After publication any uncertainty retires writes.
 */
static int ua_mkii_mute_request(struct ua_device *ua, u64 generation, u64 expires)
{
	struct ua_mkii_output *s = &ua->mkii_output;
	const struct ua_mkii_setting *field = &s->batch[0];
	u64 start = ktime_get_boottime_ns(), last = 0, idle = 0;
	u64 initial = ua->mixer_rb_generation;
	u32 seq = ua->mixer_seq_wr;
	unsigned int confirmed = 0;
	int status;

	if (expires <= start || expires - start > 2 * NSEC_PER_SEC ||
	    generation > initial || seq >= U32_MAX - 2)
		return -ESTALE;

	s->seq = s->rd = seq;
	for (;;) {
		u32 gain_mask = ua_mkii_gain_mask(ua);

		if (s->edit_mask && !ua_mkii_send_evidence(ua, ua_mkii_direct_mask(ua),
							   ua->mixer_seq_wr, s->rd)) {
			ua_mkii_send_lost(ua);
			break;
		}
		/* Recheck paired inputs, routing and transport even on a
		 * wake without a page. Only the observer can accept a change.
		 */
		if (s->relay || s->scope == UA_MKII_PAIR_EDIT ||
		    ((ua->mixer_rb_data[0] | ua->audio.rb_synced[0]) & UA_MKII_LINK_BITS)) {
			const u32 *old = ua->audio.rb_synced, *rb = ua->mixer_rb_data;

			if (!ua_mkii_page_ready(ua) || !ua->audio.rb_synced_valid ||
			    old[0] != rb[0] || old[2] != rb[2] || old[3] != rb[3] || old[6] != rb[6]) {
				s->since = 0;
				break;
			}
		}
		if (gain_mask != s->gain_mask) {
			if (!s->published)
				s->since = 0;
			else if (s->since) {
				s->manual = s->since = s->generation;
				s->gain_mask = gain_mask;
			}
		}
		if (atomic_read(&ua->shutdown) || (!s->published && signal_pending(current)) ||
		    ktime_get_boottime_ns() >= expires || !ua_mkii_mute_fresh(ua) ||
		    !s->since || s->failed || !ua_mkii_source_ready(ua, gain_mask) ||
		    ((!s->published || mkii_mute_on) && generation < s->since) ||
		    s->generation != ua->mixer_rb_generation ||
		    !ua->mixer_ready || !ua->mixer_rb_seen || !ua->host ||
		    READ_ONCE(ua->audio.dsp_service_count) < 5)
			break;
		if (last == ua->mixer_rb_generation)
			goto wait;
		last = ua->mixer_rb_generation;
		if (!ua_mkii_mute_fence(ua, expires, false) || !ua_mkii_mute_pcm_ready(ua)) {
			if (s->edit_mask)
				ua_mkii_send_lost(ua);
			break;
		}
		status = ua_mkii_mute_mailbox(ua);
		if (status == -EAGAIN && !idle)
			goto wait;
		/* Both the first write and its zero pass are synchronous with
		 * this waiter. Never overwrite an unexpected hardware SEQ_WR.
		 */
		if (status || !ua_mkii_mute_fence(ua, expires, s->published && ua->mixer_dirty))
			break;
		if (!s->published) {
			if ((ua->mixer_rb_data[field->index] & field->mask) == field->value)
				return -EALREADY;
			/* Require another observation armed after admission. */
			if (last == initial || ua->mkii_panel_sample_ns < start)
				goto wait;
			if (!ua_mkii_mute_publish(ua, expires))
				break;
			s->published = true;
		} else if (s->rd != seq + 2) {
			goto wait;
		} else if (!idle) {
			idle = ktime_get_boottime_ns();
		} else if (ua->mkii_panel_sample_ns >= idle) {
			/* The original relay state can outlast both ACKs. A
			 * target observed under a pulse cannot confirm either.
			 */
			if (s->relay && ((ua->mixer_rb_data[3] & UA_MKII_TRANSITIONS) ||
					 (ua->mixer_rb_data[0] & field->mask) != field->value))
				goto wait;
			if ((ua->mixer_rb_data[field->index] & field->mask) != field->value)
				break;
			if (++confirmed == 2)
				return 1;
		}
wait:
		mutex_unlock(&ua->lock);
		msleep(20);
		mutex_lock(&ua->lock);
	}
	if (!s->published) {
		/* Even a refused first post may have seen expiry or STOP on
		 * its final PCI read. A cancelled gesture alone is harmless.
		 */
		if (s->edit_mask && !ua_mkii_send_panel(ua))
			ua_mkii_send_lost(ua);
		return -ESTALE;
	}
	ua_mkii_mute_fail(ua);
	if (s->edit_mask) {
		ua_mkii_send_lost(ua);
		s->mailbox_lost = !ua_mkii_mute_drain(ua);
	}
	return -EIO;
}

static int ua_mkii_mute_info(struct snd_kcontrol *control, struct snd_ctl_elem_info *info)
{
	info->type = SNDRV_CTL_ELEM_TYPE_INTEGER64;
	info->count = 4;
	info->value.integer64.min = 0;
	info->value.integer64.max = S64_MAX;
	info->value.integer64.step = 1;
	return 0;
}

static int ua_mkii_output_encode(struct ua_device *ua, s64 op, s64 target,
				 struct ua_mkii_setting *field)
{
	unsigned int ch = 0;
	u32 param, raw;
	int ret;

	if (target < 0 || target > (op == UA_MKII_LEVEL || op == UA_MKII_HP ? 192 : 1))
		return -EINVAL;
	raw = target;
	switch (op) {
	case UA_MKII_LEVEL:
	case UA_MKII_HP:
		param = op == UA_MKII_LEVEL ? UA_MON_PARAM_LEVEL : UA_MON_PARAM_HP1_VOL;
		ch = 1;
		break;
	case UA_MKII_DIM:
		param = UA_MON_PARAM_DIM;
		break;
	case UA_MKII_MUTE:
	case UA_MKII_MONO:
		param = UA_MON_PARAM_MUTE;
		raw = op == UA_MKII_MUTE ? UA_MON_MUTE_ON : UA_MON_MONO;
		break;
	default:
		return -EINVAL;
	}

	ret = ua_monitor_setting(ua, ch, param, raw, &field->index, &field->mask, &field->value);
	if (ret != 1 || field->index != 2)
		return -EINVAL;
	if (param == UA_MON_PARAM_MUTE) {
		/* The ordinary mask covers both switches. Encode just the ON
		 * bit to obtain its independent mask, even when clearing it.
		 */
		field->mask = field->value;
		if (!target)
			field->value = 0;
	}
	return 0;
}

/* Validate signed ALSA fields before narrowing. Only the typed encoders
 * select settings and masks. GainC is the only observable triplet field.
 */
static int ua_mkii_batch_encode(struct ua_device *ua, s64 op, s64 target)
{
	static const u32 params[] = { UA_PREAMP_PARAM_GAIN_C, UA_PREAMP_PARAM_GAIN_A,
				      UA_PREAMP_PARAM_GAIN_B };
	struct ua_mkii_output *s = &ua->mkii_output;
	unsigned int i;

	s->scope = UA_MKII_INPUT_EDIT;
	s->relay = 0;
	switch (op) {
	case UA_MKII_GAIN1:
	case UA_MKII_GAIN2:
		if (!mkii_preamps || target < UA_PREAMP_GAIN_MIN_DB ||
		    target > UA_PREAMP_GAIN_MAX_DB)
			return -EINVAL;
		s->channel = op - UA_MKII_GAIN1;
		s->count = ARRAY_SIZE(params);
		for (i = 0; i < s->count; i++) {
			struct ua_mkii_setting *f = &s->batch[i];
			u32 code = i ? ua_preamp_gain_ab(target) : ua_preamp_gain_c(target);

			if (ua_preamp_setting(ua, s->channel, params[i], code,
					      &f->index, &f->mask, &f->value))
				return -EINVAL;
		}
		break;
	case UA_MKII_LOWCUT1:
	case UA_MKII_LOWCUT2:
	case UA_MKII_PHASE1:
	case UA_MKII_PHASE2:
	case UA_MKII_MICLINE1:
	case UA_MKII_MICLINE2:
	case UA_MKII_MICPAD1:
	case UA_MKII_MICPAD2: {
		static const u32 switches[] = {
			UA_PREAMP_PARAM_LOWCUT, UA_PREAMP_PARAM_PHASE,
			UA_PREAMP_PARAM_MIC_LINE, UA_PREAMP_PARAM_PAD,
		};
		struct ua_mkii_setting *f = &s->batch[0];
		u32 param = switches[(op - UA_MKII_LOWCUT1) / 2];

		if (!mkii_preamps || target < 0 || target > 1)
			return -EINVAL;
		s->channel = (op - UA_MKII_LOWCUT1) % 2;
		if (op >= UA_MKII_MICLINE1)
			s->relay = BIT(op - UA_MKII_MICLINE1);
		s->count = 1;
		if (ua_preamp_setting(ua, s->channel, param, target,
				      &f->index, &f->mask, &f->value) || f->index != 0)
			return -EINVAL;
		break;
	}
	case UA_MKII_LINK: {
		struct ua_mkii_setting *f = &s->batch[0];

		if (!mkii_preamps || target < 0 || target > 1)
			return -EINVAL;
		s->scope = UA_MKII_PAIR_EDIT;
		s->count = 1;
		if (ua_preamp_setting(ua, 0, UA_PREAMP_PARAM_LINK, target,
				      &f->index, &f->mask, &f->value) ||
		    f->index != 0 || f->mask != UA_MKII_LINK_BITS)
			return -EINVAL;
		break;
	}
	default:
		s->scope = UA_MKII_OUTPUT_EDIT;
		s->count = 1;
		if (ua_mkii_output_encode(ua, op, target, s->batch))
			return -EINVAL;
	}
	if (s->scope == UA_MKII_INPUT_EDIT)
		s->line = UA_RB_PREAMP_MICLINE(ua->mixer_rb_data[0], s->channel);
	s->pending = 0;
	for (i = 0; i < s->count; i++) {
		const struct ua_mkii_setting *f = &s->batch[i];

		if (f->index >= UA_MIXER_BATCH_COUNT || !f->mask || (f->value & ~f->mask) ||
		    (s->pending & BIT_ULL(f->index)))
			return -EINVAL;
		s->pending |= BIT_ULL(f->index);
	}
	return 0;
}

static int ua_mkii_mute_put(struct snd_kcontrol *control, struct snd_ctl_elem_value *value)
{
	struct ua_device *ua = snd_kcontrol_chip(control);
	struct ua_mkii_output *s = &ua->mkii_output;
	const s64 *req = value->value.integer64.value;
	struct ua_plugin_host *host = NULL;
	int mask, ret = -ENODEV;

	/* ALSA checks the file against the owner under controls_rwsem.
	 * Require an explicit lease even if nobody else holds the element.
	 */
	if (!ua_mkii_profile(ua) || !control->vd[0].owner)
		return -EPERM;
	if ((mkii_mute_on && (req[0] != UA_MKII_MUTE || req[1] != 1)) ||
	    req[2] <= 0 || req[3] <= 0)
		return -EINVAL;
	if (!down_read_trylock(&ua->ioctl_sem))
		return -EBUSY;
	if (ua->removed || atomic_read(&ua->shutdown))
		goto out;
	if (mkii_direct) {
		host = ua->host;
		if (!host)
			goto out;
		if (!mutex_trylock(&host->mutex)) {
			ret = -EBUSY;
			goto out;
		}
	}
	mutex_lock(&ua->lock);
	if (s->failed)
		ret = -EIO;
	else if (s->busy)
		ret = -EBUSY;
	else if (mkii_direct && (req[0] == UA_MKII_SEND1 || req[0] == UA_MKII_SEND2 ||
				 req[0] == UA_MKII_RENEW))
		ret = ua_mkii_send_request(ua, req);
	else if ((mask = ua_mkii_mailbox_mask(ua, true)) < 0)
		ret = -ESTALE;
	else if (ua_mkii_batch_encode(ua, req[0], req[1]))
		ret = -EINVAL;
	else if (mask && (s->relay || s->scope == UA_MKII_PAIR_EDIT))
		ret = -ESTALE;
	else {
		s->edit_mask = mask;
		s->busy = true;
		ret = ua_mkii_mute_request(ua, req[2], req[3]);
		s->published = false;
		s->busy = false;
		s->edit_mask = 0;
	}
	mutex_unlock(&ua->lock);
	if (host)
		mutex_unlock(&host->mutex);
out:
	up_read(&ua->ioctl_sem);
	return ret;
}

int ua_mkii_mute_init(struct ua_device *ua)
{
	const struct snd_kcontrol_new control = {
		.iface = SNDRV_CTL_ELEM_IFACE_CARD,
		.name = mkii_direct ? "Twin MkII Mixer" : mkii_preamps ? "Twin MkII Preamps" :
			mkii_outputs ? "Twin MkII Outputs" : "Twin MkII MON Mute ON",
		.access = SNDRV_CTL_ELEM_ACCESS_WRITE | SNDRV_CTL_ELEM_ACCESS_VOLATILE,
		.info = ua_mkii_mute_info,
		.put = ua_mkii_mute_put,
	};

	if (!ua_mkii_profile(ua))
		return 0;
	return snd_ctl_add(ua->audio.card, snd_ctl_new1(&control, ua));
}
