/* SPDX-License-Identifier: GPL-2.0-only */
/* Included by ua_core.c. One absolute edit on the original duplex run. */
enum ua_mkii_control {
	UA_MKII_LEVEL = 1, UA_MKII_MUTE,
	UA_MKII_DIRECT1, UA_MKII_DIRECT2, UA_MKII_HP,
};

static bool ua_mkii_fresh(struct ua_mkii_monitor_state *s)
{
	return s->sample_ns && ktime_get_boottime_ns() - s->sample_ns < 200 * NSEC_PER_MSEC;
}

/* Only irreversible changes end the session. The second stream and
 * playback staging can still be pending on the first serviced pages.
 */
static bool ua_mkii_original_run(struct ua_device *ua)
{
	struct ua_audio *a = &ua->audio;

	lockdep_assert_held(&a->timer_lock);
	return a->transport_running && a->transport_gen == 1 && !a->mkii_stopped &&
		a->clock_lock_changes == ua->mkii_monitor.clock_changes;
}

/* Observe every serviced page, including transient motion between polls.
 * Before publication the whole panel must stay put. Afterwards allow
 * unrelated changes but never a third value or a reversal of the target.
 */
void ua_mkii_monitor_readback(struct ua_device *ua, u64 sample_ns)
{
	struct ua_mkii_monitor_state *s = &ua->mkii_monitor;
	struct ua_audio *a = &ua->audio;
	const u32 *rb = ua->mixer_rb_data;
	u32 value = rb[2] & s->mask;
	unsigned long flags;

	lockdep_assert_held(&ua->lock);
	if (!mkii_controls || (!s->changed && !a->transport_running))
		return;
	if (!s->changed)
		s->clock_changes = a->clock_lock_changes;
	spin_lock_irqsave(&a->timer_lock, flags);
	if (!ua_mkii_original_run(ua))
		s->invalid = true;
	spin_unlock_irqrestore(&a->timer_lock, flags);
	if (!sample_ns || rb[0] == U32_MAX || rb[2] == U32_MAX || rb[3] == U32_MAX ||
	    rb[6] == U32_MAX || rb[38] == U32_MAX || rb[39] == U32_MAX ||
	    UA_RB_MON_VOLUME(rb[2]) > 192 || UA_RB_HP1_VOLUME(rb[2]) > 192 ||
	    (!UA_RB_HP_FOCUS_VALID(rb[0]) && UA_RB_SEL_INPUT(rb[3]) >= 2) ||
	    (!s->direct_busy && ua_strips_mkii_monitor(ua) < 0)) {
		s->changed = ua->mixer_rb_generation + 1;
		s->sample_ns = 0;
		if (s->direct_busy || s->published != s->verified)
			s->invalid = true;
		return;
	}
	if (!ua_mkii_fresh(s)) {
		s->changed = ua->mixer_rb_generation;
		if (s->direct_busy || s->published != s->verified)
			s->invalid = true;
	}
	if (s->published != s->verified) {
		if (value == s->target)
			s->moved = true;
		else if (s->moved || value != s->before)
			s->invalid = true;
	}
	if (s->flags != rb[0] || s->monitor != rb[2] || s->gain != rb[3] || s->alt != rb[6]) {
		s->flags = rb[0];
		s->monitor = rb[2];
		s->gain = rb[3];
		s->alt = rb[6];
		s->changed = ua->mixer_rb_generation;
	}
	s->sample_ns = sample_ns;
}

/* All PCI reads precede timer_lock. Only posted writes or the receipt
 * commit run under it. A STOP or clock transition ends write access.
 */
static bool ua_mkii_running(struct ua_device *ua, u64 expires)
{
	struct ua_audio *a = &ua->audio;
	struct ua_mkii_monitor_state *s = &ua->mkii_monitor;
	u64 now = ktime_get_boottime_ns();

	lockdep_assert_held(&a->timer_lock);
	return !atomic_read(&ua->shutdown) && !s->invalid && ua_mkii_fresh(s) &&
		now < expires && expires - now <= 4ULL * NSEC_PER_SEC &&
		ua_mkii_original_run(ua) &&
		a->running_subs == (BIT(UA_DIR_PLAY) | BIT(UA_DIR_REC)) &&
		READ_ONCE(a->dsp_service_running) && a->period_timer_running &&
		a->clock_lock_valid && READ_ONCE(a->clock_locked) &&
		!a->irq_subs && !a->irq_dead &&
		smp_load_acquire(&a->mkii_play_ready) && !READ_ONCE(a->mkii_staging) &&
		!READ_ONCE(a->mkii_play_stopped) && !a->ax_fault_latch;
}

static bool ua_mkii_live(struct ua_device *ua)
{
	struct ua_mkii_monitor_state *s = &ua->mkii_monitor;

	return !atomic_read(&ua->shutdown) && !s->invalid && ua_mkii_fresh(s) &&
		ua->mkii_prepared && ua->mkii_pcm_open == (BIT(SNDRV_PCM_STREAM_CAPTURE) |
							    BIT(SNDRV_PCM_STREAM_PLAYBACK)) &&
		ua->audio.transport_running && READ_ONCE(ua->audio.dsp_service_running) &&
		READ_ONCE(ua->audio.dsp_service_count) >= 5 && ua->mixer_ready &&
		(s->direct_busy || ua_strips_mkii_monitor(ua) >= 0) && ua_mkii_io_ready(ua);
}

static bool ua_mkii_idle(struct ua_device *ua, u32 seq)
{
	unsigned int i;

	if (ua->mixer_dirty || ua->mixer_zero_pending || ua->mixer_seq_wr != seq ||
	    ua_read(ua, UA_REG_MIXER_SEQ_WR) != seq || ua_read(ua, UA_REG_MIXER_SEQ_RD) != seq)
		return false;
	for (i = 0; i < UA_MIXER_BATCH_COUNT; i++)
		if (ua->mixer_mask[i])
			return false;
	return true;
}

/* Require a serviced page after the request, with no intervening edits. */
static bool ua_mkii_unchanged(struct ua_device *ua, u64 generation, u64 expires, u32 seq)
{
	struct ua_mkii_monitor_state *s = &ua->mkii_monitor;
	u64 last = ua->mixer_rb_generation;
	unsigned int i;

	for (i = 0; i < 60; i++) {
		mutex_unlock(&ua->lock);
		msleep(20);
		mutex_lock(&ua->lock);
		if (signal_pending(current) || generation < s->changed ||
		    ktime_get_boottime_ns() >= expires || !ua_mkii_fresh(s))
			return false;
		if (ua->mixer_rb_generation > last)
			return ua_mkii_live(ua) && ua_mkii_idle(ua, seq);
	}
	return false;
}

/* ua_strips_mkii_monitor established synch == input, DSP 1 ownership
 * and both cached weights. Only parameter 0 (control room) changes.
 * The record/default route belongs exclusively to strip setup.
 */
static int ua_mkii_direct_change(struct ua_device *ua, unsigned int input,
				 bool on, u64 generation, u64 expires)
{
	struct ua_mkii_monitor_state *s = &ua->mkii_monitor;
	u32 gen[2], seq = ua->mixer_seq_wr, target = s->direct_mask ^ BIT(input);
	u64 epoch = ua->host->epoch;
	unsigned long flags;
	unsigned int i;
	int ret = 0;

	if (on && !ua_mkii_inputs_ready(ua->mixer_rb_data[0]))
		return -EPERM;
	if (!!(s->direct_mask & BIT(input)) == on)
		return -EALREADY;
	if (on && (!ua_mkii_unchanged(ua, generation, expires, seq) ||
		   ua->host->epoch != epoch || !ua_mkii_inputs_ready(ua->mixer_rb_data[0])))
		return -ESTALE;
	for (i = 0; i < 2; i++) {
		struct ua_dsp_ring *r = &ua->dsp[i].cmd;

		if (!ua->dsp[i].rings_allocated || !r->live || !r->capacity ||
		    ua_dsp_ring_update_pos(ua, r) || ua_dsp_ring_pending(r) ||
		    ua_dsp_ring_free_slots(r) < 4)
			return -EBUSY;
		gen[i] = r->gen;
	}
	spin_lock_irqsave(&ua->audio.timer_lock, flags);
	if (!ua_mkii_running(ua, expires) || signal_pending(current)) {
		spin_unlock_irqrestore(&ua->audio.timer_lock, flags);
		return -ESTALE;
	}
	s->direct_busy = true;
	for (i = 0; i < 2 && !ret; i++)
		ret = ua_dsp_set_bus_param(ua, input, 0, i, on ? UA_MKII_CENTER_GAIN : 0);
	spin_unlock_irqrestore(&ua->audio.timer_lock, flags);
	mutex_unlock(&ua->lock);
	if (!ret)
		ret = ua_xact_wait_commands(ua, epoch, gen);
	mutex_lock(&ua->lock);
	if (ret || ua->host->epoch != epoch || ua->dsp[0].cmd.gen != gen[0] ||
	    ua->dsp[1].cmd.gen != gen[1] || !ua_mkii_live(ua) || !ua_mkii_idle(ua, seq))
		ret = -EIO;
	spin_lock_irqsave(&ua->audio.timer_lock, flags);
	s->direct_busy = false;
	if (!ret && ua_mkii_running(ua, expires)) {
		s->direct_mask = target;
		s->changed = ua->mixer_rb_generation + 1;
		if (ua_strips_mkii_monitor(ua) != (int)target)
			ret = -EIO;
	} else {
		ret = -EIO;
	}
	if (ret)
		s->direct_failed = s->invalid = true;
	spin_unlock_irqrestore(&ua->audio.timer_lock, flags);
	return ret;
}

/* One fresh unchanged sample before publication. After the write and
 * the service loop's zero pass have drained, require three newer samples
 * confirming the addressed field. Never retry an uncertain publication.
 */
static int ua_mkii_monitor_change(struct ua_device *ua, unsigned int id, u32 value,
				  u64 generation, u64 expires)
{
	struct ua_mkii_monitor_state *s = &ua->mkii_monitor;
	u32 seq = ua->mixer_seq_wr, saved = ua->mixer_val[2];
	u32 param = id == UA_MKII_HP ? UA_MON_PARAM_HP1_VOL : UA_MON_PARAM_LEVEL;
	unsigned int index, i, confirm = 0;
	u64 last;
	unsigned long flags;
	bool mute = id == UA_MKII_MUTE;
	int ret;

	ret = ua_monitor_setting(ua, !mute, mute ? UA_MON_PARAM_MUTE : param,
				 mute ? UA_MON_MUTE_ON : value, &index, &s->mask, &s->target);
	if (ret != 1 || index != 2 || !s->mask)
		return -EINVAL;
	if (mute) {
		/* SetOtherParam normally addresses mono and mute together. */
		s->mask = s->target;
		if (!value)
			s->target = 0;
	}
	s->before = s->monitor & s->mask;
	if (s->before == s->target)
		return -EALREADY;
	if (seq >= U32_MAX - 2 || s->attempted == U32_MAX)
		return -EOVERFLOW;
	if (!ua_mkii_unchanged(ua, generation, expires, seq))
		return -ESTALE;
	ret = ua_mixer_write_setting_locked(ua, 2, s->target, s->mask);
	if (ret)
		return ret;
	spin_lock_irqsave(&ua->audio.timer_lock, flags);
	if (!ua_mkii_running(ua, expires) || signal_pending(current)) {
		ua->mixer_val[2] = saved;
		ua->mixer_mask[2] = 0;
		ua->mixer_dirty = false;
		spin_unlock_irqrestore(&ua->audio.timer_lock, flags);
		return -ESTALE;
	}
	s->attempted++;
	s->moved = false;
	ua_mixer_flush_idle(ua, seq);
	s->published = s->attempted;
	spin_unlock_irqrestore(&ua->audio.timer_lock, flags);
	if (ua->mixer_seq_wr != seq + 1 || ua->mixer_zero_pending != BIT_ULL(2) ||
	    ua->mixer_mask[2])
		goto failed;
	last = ua->mixer_rb_generation;
	for (i = 0; i < 100; i++) {
		mutex_unlock(&ua->lock);
		msleep(20);
		mutex_lock(&ua->lock);
		if (!ua_mkii_fresh(s) || s->invalid || atomic_read(&ua->shutdown) ||
		    ktime_get_boottime_ns() >= expires)
			break;
		if (ua->mixer_rb_generation == last)
			continue;
		last = ua->mixer_rb_generation;
		if (!ua_mkii_live(ua))
			break;
		if (!ua_mkii_idle(ua, seq + 2)) {
			if (confirm || ua->mixer_seq_wr > seq + 2)
				break;
			continue;
		}
		if (confirm && !s->moved)
			break;
		if (++confirm < 3)
			continue;
		spin_lock_irqsave(&ua->audio.timer_lock, flags);
		ret = -EIO;
		if (ua_mkii_running(ua, expires)) {
			s->verified = s->published;
			s->changed = last;
			ret = 0;
		}
		spin_unlock_irqrestore(&ua->audio.timer_lock, flags);
		if (!ret)
			return 0;
		break;
	}
failed:
	s->invalid = true;
	return -EIO;
}

/* Write-only CARD tuple. Validate all four signed fields before narrowing.
 * Take the strip teardown mutex across receipts, release ua->lock for waits.
 */
static int ua_mkii_control_request(struct ua_device *ua, const s64 *request)
{
	struct ua_mkii_monitor_state *s = &ua->mkii_monitor;
	s64 id = request[0], value = request[1];
	u64 generation = request[2], expires = request[3];
	u64 now = ktime_get_boottime_ns();
	int ret = -ESTALE;

	if (!ua->mkii_duplex || mkii_controls != 3 || atomic_read(&ua->shutdown) || !ua->host)
		return -EPERM;
	if (id < UA_MKII_LEVEL || id > UA_MKII_HP || value < 0 ||
	    value > (id == UA_MKII_LEVEL || id == UA_MKII_HP ? 192 : 1) ||
	    request[2] <= 0 || request[3] <= 0)
		return -EINVAL;
	if (expires <= now || expires - now > 4ULL * NSEC_PER_SEC)
		return -ESTALE;
	if (!mutex_trylock(&ua->host->mutex))
		return -EBUSY;
	mutex_lock(&ua->lock);
	if (s->busy || s->invalid || s->attempted != s->verified) {
		ret = -EIO;
		goto out;
	}
	if (!s->changed || generation < s->changed || generation > ua->mixer_rb_generation ||
	    !ua_mkii_live(ua) || !ua_mkii_idle(ua, ua->mixer_seq_wr))
		goto out;
	s->busy = true;
	if (id == UA_MKII_DIRECT1 || id == UA_MKII_DIRECT2)
		ret = ua_mkii_direct_change(ua, id - UA_MKII_DIRECT1, value, generation, expires);
	else
		ret = ua_mkii_monitor_change(ua, id, value, generation, expires);
	s->busy = false;
out:
	mutex_unlock(&ua->lock);
	mutex_unlock(&ua->host->mutex);
	return ret;
}
