/* SPDX-License-Identifier: GPL-2.0-only */
/* Included by ua_core.c. One write-only control, lease and transaction
 * for either the one-way mute or the explicit full-range output profile.
 * The ordinary ALSA mixer and raw device stay closed on both profiles.
 */
enum ua_mkii_operation {
	UA_MKII_LEVEL = 1,
	UA_MKII_MUTE = 2,
	UA_MKII_HP = 5,
	UA_MKII_DIM = 6,
	UA_MKII_MONO = 7,
};

static enum ua_mkii_offer ua_mkii_profile(struct ua_device *ua)
{
	if (!ua->mkii_duplex || mkii_mute_on == mkii_outputs)
		return UA_MKII_NO_CONTROL;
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

/* The last PCI read can stall. Recheck time, STOP and teardown after it,
 * with the same locks held through publication or the final receipt.
 * No PCI reads or sleeping under timer_lock. Signals may cancel the
 * initial write. After publication finish the zero pass and verification
 * within the original deadline, even if the caller receives a signal.
 */
static bool ua_mkii_mute_fence(struct ua_device *ua, u64 expires, bool publish)
{
	struct ua_audio *a = &ua->audio;
	unsigned long flags;
	bool ok;

	if (!down_read_trylock(&a->dma_sem))
		return false;
	spin_lock_irqsave(&a->timer_lock, flags);
	ok = !atomic_read(&ua->shutdown) && !READ_ONCE(ua->mkii_pcm_failed) &&
		a->transport_running && a->transport_gen == 1 && !a->mkii_mute_stopped &&
		a->running_subs == (BIT(UA_DIR_PLAY) | BIT(UA_DIR_REC)) &&
		READ_ONCE(a->dsp_service_running) && a->period_timer_running &&
		!a->irq_subs && !a->irq_dead && !a->ax_fault_latch &&
		!READ_ONCE(a->mkii_play_stopped) && !READ_ONCE(a->mkii_staging) &&
		smp_load_acquire(&a->mkii_play_ready) && ua_mkii_mute_fresh(ua) &&
		(!publish || ua->mixer_zero_pending || !signal_pending(current)) &&
		ktime_get_boottime_ns() < expires;
	if (ok && publish)
		ua_mixer_post_settings(ua, true);
	spin_unlock_irqrestore(&a->timer_lock, flags);
	up_read(&a->dma_sem);
	return ok;
}

/* The full-range profile may accept independent panel motion after a
 * post. Check the cached input, route and PCM constraints on every page.
 * The waiter additionally validates the live link at actuation.
 */
static bool ua_mkii_output_ready(struct ua_device *ua)
{
	return ua->mkii_prepared &&
		ua->mkii_pcm_open == (BIT(SNDRV_PCM_STREAM_CAPTURE) | BIT(SNDRV_PCM_STREAM_PLAYBACK)) &&
		ua->mixer_ready && READ_ONCE(ua->audio.dsp_service_count) >= 5 &&
		ua_mkii_admission_ready(ua, false) && !ua_strips_mkii_monitor(ua) &&
		ua_mkii_mute_fence(ua, S64_MAX, false);
}

/* Observe every serviced page before rb_synced is replaced. During an
 * output edit, remember even a physical change that reverses between
 * waiter wakes. An invalid page can never be repaired for this request.
 */
void ua_mkii_mute_observe(struct ua_device *ua)
{
	struct ua_mkii_output *s = &ua->mkii_output;
	const u32 *old = ua->audio.rb_synced, *rb = ua->mixer_rb_data;
	u64 gen = ua->mixer_rb_generation;
	bool continuous, other;
	u32 delta;

	if (!ua_mkii_profile(ua))
		return;
	lockdep_assert_held(&ua->lock);
	continuous = s->generation + 1 == gen && ua->audio.rb_synced_valid;
	s->generation = gen;
	other = old[0] != rb[0] || old[3] != rb[3] || old[6] != rb[6];
	delta = old[2] ^ rb[2];
	if (mkii_outputs) {
		bool target = s->published && (rb[2] & s->mask) == s->target;

		/* Keep this generation visible even when the offer is zero.
		 * Only the posted field reaching its target is exempt.
		 */
		if (!continuous || other || (delta && (!target || (delta & ~s->mask))))
			s->manual = gen;
		/* A third value or a reversal always ends verification. */
		if (s->published && (!continuous || ((delta & s->mask) && !target)))
			s->failed = true;
	}
	if (!ua_mkii_mute_fresh(ua) || !ua->audio.transport_running ||
	    READ_ONCE(ua->audio.running_subs) != (BIT(UA_DIR_PLAY) | BIT(UA_DIR_REC)) ||
	    rb[0] == U32_MAX || rb[2] == U32_MAX || rb[3] == U32_MAX ||
	    rb[6] == U32_MAX || rb[38] == U32_MAX || rb[39] == U32_MAX ||
	    UA_RB_MON_VOLUME(rb[2]) > 192 || UA_RB_HP1_VOLUME(rb[2]) > 192 ||
	    (!UA_RB_HP_FOCUS_VALID(rb[0]) && UA_RB_SEL_INPUT(rb[3]) >= 2) ||
	    UA_RB_ALTMON_SEL(rb[6]) || UA_RB_TALKBACK(rb[6]) ||
	    (mkii_outputs && !ua_mkii_output_ready(ua))) {
		s->since = 0;
		if (s->published)
			s->failed = true;
		return;
	}

	/* Rebuild the baseline after any invalid page. Only the one-way
	 * profile keeps its previous generation across a rising mute.
	 */
	if (mkii_outputs && !s->since)
		s->manual = gen;
	if (!s->since || !continuous || other ||
	    (delta && (mkii_outputs || rb[2] != (old[2] | BIT(16)))))
		s->since = gen;
}

/* A cached eligibility hint for the same panel page. No MMIO or state
 * changes here. Only the put path can validate the actual link and mailbox.
 */
enum ua_mkii_offer ua_mkii_mute_offer(struct ua_device *ua, u64 *since)
{
	enum ua_mkii_offer profile = ua_mkii_profile(ua);
	struct ua_mkii_output *s = &ua->mkii_output;

	lockdep_assert_held(&ua->lock);
	if (!profile)
		return UA_MKII_NO_CONTROL;
	*since = 0;
	if (!s->since || s->generation != ua->mixer_rb_generation || s->busy || s->failed ||
	    !ua->mixer_ready || !ua->mixer_rb_seen || !ua->host ||
	    READ_ONCE(ua->audio.dsp_service_count) < 5)
		return profile;
	if (mkii_outputs ? ua_mkii_output_ready(ua) :
	    !UA_RB_MON_MUTE(ua->mixer_rb_data[2]) && ua_mkii_mute_fence(ua, S64_MAX, false))
		*since = s->since;
	return profile;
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
	if (wr != ua->mixer_seq_wr || rd < s->rd || rd > wr) {
		s->since = 0;
		if (s->published)
			s->failed = true;
		return false;
	}
	s->rd = rd;
	return true;
}

/* The whole mailbox must be private to this operation, including the
 * zero pass. Stale masks may survive mixer_mailbox=0.
 */
static int ua_mkii_mute_mailbox(struct ua_device *ua, u32 seq, bool published)
{
	u32 wr = ua->mixer_seq_wr, hw_wr, rd;
	unsigned int i;

	for (i = 0; i < UA_MIXER_BATCH_COUNT; i++)
		if (ua->mixer_mask[i])
			return -EIO;
	if (published && wr == seq + 1) {
		if (!ua->mixer_dirty || ua->mixer_zero_pending != BIT_ULL(2))
			return -EIO;
	} else if (ua->mixer_dirty || ua->mixer_zero_pending || wr != seq + (published ? 2 : 0)) {
		return -EIO;
	}
	hw_wr = ua_read(ua, UA_REG_MIXER_SEQ_WR);
	rd = ua_read(ua, UA_REG_MIXER_SEQ_RD);
	if (!ua_mkii_mute_sequence(ua, hw_wr, rd))
		return -EIO;
	return rd == wr ? 0 : -EAGAIN;
}

static bool ua_mkii_mute_publish(struct ua_device *ua, u64 expires)
{
	struct ua_mkii_output *s = &ua->mkii_output;
	u32 saved = ua->mixer_val[2];

	if (ua_mixer_write_setting_locked(ua, 2, s->target, s->mask))
		return false;
	if (ua_mkii_mute_fence(ua, expires, true))
		return true;
	/* Nothing posted. Do not let a later service tick send the request. */
	ua->mixer_val[2] = saved;
	ua->mixer_mask[2] = 0;
	ua->mixer_dirty = false;
	return false;
}

/* Enter and leave with ua->lock held. Never infer success from the cache
 * of intended settings. After publication any uncertainty retires writes.
 */
static int ua_mkii_mute_request(struct ua_device *ua, u64 generation, u64 expires)
{
	struct ua_mkii_output *s = &ua->mkii_output;
	u64 start = ktime_get_boottime_ns(), last = 0, idle = 0;
	u64 initial = ua->mixer_rb_generation;
	u32 seq = ua->mixer_seq_wr;
	unsigned int confirmed = 0;
	int status;

	if (expires <= start || expires - start > 2 * NSEC_PER_SEC ||
	    generation > initial || seq >= U32_MAX - 2)
		return -ESTALE;

	s->rd = seq;
	for (;;) {
		if (atomic_read(&ua->shutdown) || (!s->published && signal_pending(current)) ||
		    ktime_get_boottime_ns() >= expires || !ua_mkii_mute_fresh(ua) ||
		    !s->since || s->failed ||
		    ((!s->published || mkii_mute_on) && generation < s->since) ||
		    s->generation != ua->mixer_rb_generation ||
		    !ua->mixer_ready || !ua->mixer_rb_seen || !ua->host ||
		    READ_ONCE(ua->audio.dsp_service_count) < 5)
			break;
		if (last == ua->mixer_rb_generation)
			goto wait;
		last = ua->mixer_rb_generation;
		if (!ua_mkii_mute_fence(ua, expires, false) || !ua_mkii_mute_pcm_ready(ua))
			break;
		status = ua_mkii_mute_mailbox(ua, seq, s->published);
		if (status == -EAGAIN && !idle)
			goto wait;
		/* Both the first write and its zero pass are synchronous with
		 * this waiter. Never overwrite an unexpected hardware SEQ_WR.
		 */
		if (status || !ua_mkii_mute_fence(ua, expires, s->published && ua->mixer_dirty))
			break;
		if (!s->published) {
			if ((ua->mixer_rb_data[2] & s->mask) == s->target)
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
			if ((ua->mixer_rb_data[2] & s->mask) != s->target)
				break;
			if (++confirmed == 2)
				return 1;
		}
wait:
		mutex_unlock(&ua->lock);
		msleep(20);
		mutex_lock(&ua->lock);
	}
	if (!s->published)
		return -ESTALE;
	s->failed = true;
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

/* Validate signed ALSA fields before narrowing. The caller supplies
 * neither the setting index nor its mask. Only setting 2 is permitted.
 */
static int ua_mkii_output_encode(struct ua_device *ua, s64 op, s64 target)
{
	struct ua_mkii_output *s = &ua->mkii_output;
	unsigned int index, ch = 0;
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

	ret = ua_monitor_setting(ua, ch, param, raw, &index, &s->mask, &s->target);
	if (ret != 1 || index != 2)
		return -EINVAL;
	if (param == UA_MON_PARAM_MUTE) {
		/* The ordinary mask covers both switches. Encode just the ON
		 * bit to obtain its independent mask, even when clearing it.
		 */
		s->mask = s->target;
		if (!target)
			s->target = 0;
	}
	return 0;
}

static int ua_mkii_mute_put(struct snd_kcontrol *control, struct snd_ctl_elem_value *value)
{
	struct ua_device *ua = snd_kcontrol_chip(control);
	struct ua_mkii_output *s = &ua->mkii_output;
	const s64 *req = value->value.integer64.value;
	int ret = -ENODEV;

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
	if (!ua->removed && !atomic_read(&ua->shutdown)) {
		mutex_lock(&ua->lock);
		if (s->failed)
			ret = -EIO;
		else if (s->busy)
			ret = -EBUSY;
		else if (ua_mkii_output_encode(ua, req[0], req[1]))
			ret = -EINVAL;
		else {
			s->busy = true;
			ret = ua_mkii_mute_request(ua, req[2], req[3]);
			s->published = false;
			s->busy = false;
		}
		mutex_unlock(&ua->lock);
	}
	up_read(&ua->ioctl_sem);
	return ret;
}

int ua_mkii_mute_init(struct ua_device *ua)
{
	const struct snd_kcontrol_new control = {
		.iface = SNDRV_CTL_ELEM_IFACE_CARD,
		.name = mkii_outputs ? "Twin MkII Outputs" : "Twin MkII MON Mute ON",
		.access = SNDRV_CTL_ELEM_ACCESS_WRITE | SNDRV_CTL_ELEM_ACCESS_VOLATILE,
		.info = ua_mkii_mute_info,
		.put = ua_mkii_mute_put,
	};

	if (!ua_mkii_profile(ua))
		return 0;
	return snd_ctl_add(ua->audio.card, snd_ctl_new1(&control, ua));
}
