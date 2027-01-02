/* SPDX-License-Identifier: GPL-2.0-only */
/* Included by ua_core.c. The only permitted target is setting 2 bit 16.
 * Keep the ordinary ALSA mixer and the raw device closed on this profile.
 */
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

/* Observe every serviced page before rb_synced is replaced. Even a knob
 * turn and return between waiter wakes expires the request. The only
 * change allowed through confirmation is the rising edge of MON mute.
 */
void ua_mkii_mute_observe(struct ua_device *ua)
{
	const u32 *old = ua->audio.rb_synced, *rb = ua->mixer_rb_data;
	u64 gen = ua->mixer_rb_generation;

	if (!mkii_mute_on)
		return;
	lockdep_assert_held(&ua->lock);
	if (!ua_mkii_mute_fresh(ua) || !ua->audio.transport_running ||
	    READ_ONCE(ua->audio.running_subs) != (BIT(UA_DIR_PLAY) | BIT(UA_DIR_REC)) ||
	    rb[0] == U32_MAX || rb[2] == U32_MAX || rb[3] == U32_MAX ||
	    rb[6] == U32_MAX || rb[38] == U32_MAX || rb[39] == U32_MAX ||
	    UA_RB_MON_VOLUME(rb[2]) > 192 || UA_RB_HP1_VOLUME(rb[2]) > 192 ||
	    (!UA_RB_HP_FOCUS_VALID(rb[0]) && UA_RB_SEL_INPUT(rb[3]) >= 2) ||
	    UA_RB_ALTMON_SEL(rb[6]) || UA_RB_TALKBACK(rb[6])) {
		ua->mkii_mute_since = 0;
	} else if (!ua->mkii_mute_since || ua->mkii_mute_generation + 1 != gen ||
		   !ua->audio.rb_synced_valid || old[0] != rb[0] ||
		   (rb[2] != old[2] && rb[2] != (old[2] | BIT(16))) ||
		   old[3] != rb[3] || old[6] != rb[6]) {
		ua->mkii_mute_since = gen;
	}
	ua->mkii_mute_generation = gen;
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

/* A cached eligibility hint for the same panel page. No MMIO or state
 * changes here. Only the put path can validate the actual link and mailbox.
 */
bool ua_mkii_mute_offer(struct ua_device *ua, u64 *since)
{
	lockdep_assert_held(&ua->lock);
	if (!mkii_mute_on || !ua->mkii_duplex)
		return false;
	*since = 0;
	if (ua->mkii_mute_since && ua->mkii_mute_generation == ua->mixer_rb_generation &&
	    !ua->mkii_mute_busy && !ua->mkii_mute_failed &&
	    ua->mixer_ready && ua->mixer_rb_seen && ua->host &&
	    READ_ONCE(ua->audio.dsp_service_count) >= 5 &&
	    !UA_RB_MON_MUTE(ua->mixer_rb_data[2]) &&
	    ua_mkii_mute_fence(ua, S64_MAX, false))
		*since = ua->mkii_mute_since;
	return true;
}

/* Consume even the service loop's intermediate observations. A bad
 * pair, including a retreat after acknowledgement, expires the baseline
 * permanently for this request. The waiter latches EIO if it published.
 * Sequence wrap is excluded at admission.
 */
bool ua_mkii_mute_sequence(struct ua_device *ua, u32 wr, u32 rd)
{
	lockdep_assert_held(&ua->lock);
	if (wr != ua->mixer_seq_wr || rd < ua->mkii_mute_rd || rd > wr) {
		ua->mkii_mute_since = 0;
		return false;
	}
	ua->mkii_mute_rd = rd;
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
	u32 saved = ua->mixer_val[2];

	if (ua_mixer_write_setting_locked(ua, 2, BIT(16), BIT(16)))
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
	u64 start = ktime_get_boottime_ns(), last = 0, idle = 0;
	u64 initial = ua->mixer_rb_generation;
	u32 seq = ua->mixer_seq_wr;
	unsigned int confirmed = 0;
	bool published = false;
	int status;

	if (expires <= start || expires - start > 2 * NSEC_PER_SEC ||
	    generation > initial || seq >= U32_MAX - 2)
		return -ESTALE;

	ua->mkii_mute_rd = seq;
	for (;;) {
		if (atomic_read(&ua->shutdown) || (!published && signal_pending(current)) ||
		    ktime_get_boottime_ns() >= expires || !ua_mkii_mute_fresh(ua) ||
		    !ua->mkii_mute_since || generation < ua->mkii_mute_since ||
		    ua->mkii_mute_generation != ua->mixer_rb_generation ||
		    !ua->mixer_ready || !ua->mixer_rb_seen || !ua->host ||
		    READ_ONCE(ua->audio.dsp_service_count) < 5)
			break;
		if (last == ua->mixer_rb_generation)
			goto wait;
		last = ua->mixer_rb_generation;
		if (!ua_mkii_mute_fence(ua, expires, false) || !ua_mkii_mute_pcm_ready(ua))
			break;
		status = ua_mkii_mute_mailbox(ua, seq, published);
		if (status == -EAGAIN && !idle)
			goto wait;
		/* Both the first write and its zero pass are synchronous with
		 * this waiter. Never overwrite an unexpected hardware SEQ_WR.
		 */
		if (status || !ua_mkii_mute_fence(ua, expires, published && ua->mixer_dirty))
			break;
		if (!published) {
			if (UA_RB_MON_MUTE(ua->mixer_rb_data[2]))
				return -EALREADY;
			/* Require another observation armed after admission. */
			if (last == initial || ua->mkii_panel_sample_ns < start)
				goto wait;
			if (!ua_mkii_mute_publish(ua, expires))
				break;
			published = true;
		} else if (ua->mkii_mute_rd != seq + 2) {
			goto wait;
		} else if (!idle) {
			idle = ktime_get_boottime_ns();
		} else if (ua->mkii_panel_sample_ns >= idle) {
			if (!UA_RB_MON_MUTE(ua->mixer_rb_data[2]))
				break;
			if (++confirmed == 2)
				return 1;
		}
wait:
		mutex_unlock(&ua->lock);
		msleep(20);
		mutex_lock(&ua->lock);
	}
	if (!published)
		return -ESTALE;
	ua->mkii_mute_failed = true;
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

static int ua_mkii_mute_put(struct snd_kcontrol *control, struct snd_ctl_elem_value *value)
{
	struct ua_device *ua = snd_kcontrol_chip(control);
	const s64 *req = value->value.integer64.value;
	int ret = -ENODEV;

	/* ALSA checks the file against the owner under controls_rwsem.
	 * Require an explicit lease even if nobody else holds the element.
	 */
	if (!mkii_mute_on || !ua->mkii_duplex || !control->vd[0].owner)
		return -EPERM;
	if (req[0] != 2 || req[1] != 1 || req[2] <= 0 || req[3] <= 0)
		return -EINVAL;
	if (!down_read_trylock(&ua->ioctl_sem))
		return -EBUSY;
	if (!ua->removed && !atomic_read(&ua->shutdown)) {
		mutex_lock(&ua->lock);
		if (ua->mkii_mute_failed)
			ret = -EIO;
		else if (ua->mkii_mute_busy)
			ret = -EBUSY;
		else {
			ua->mkii_mute_busy = true;
			ret = ua_mkii_mute_request(ua, req[2], req[3]);
			ua->mkii_mute_busy = false;
		}
		mutex_unlock(&ua->lock);
	}
	up_read(&ua->ioctl_sem);
	return ret;
}

int ua_mkii_mute_init(struct ua_device *ua)
{
	static const struct snd_kcontrol_new control = {
		.iface = SNDRV_CTL_ELEM_IFACE_CARD,
		.name = "Twin MkII MON Mute ON",
		.access = SNDRV_CTL_ELEM_ACCESS_WRITE | SNDRV_CTL_ELEM_ACCESS_VOLATILE,
		.info = ua_mkii_mute_info,
		.put = ua_mkii_mute_put,
	};

	if (!mkii_mute_on || !ua->mkii_duplex)
		return 0;
	return snd_ctl_add(ua->audio.card, snd_ctl_new1(&control, ua));
}
