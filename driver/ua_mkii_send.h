/* SPDX-License-Identifier: GPL-2.0-only */
/* Included by ua_mkii_mute.h. The strips own all send state. Keep the
 * physical panel baseline independent of an occupied or draining pair.
 */
static bool ua_mkii_send_panel(struct ua_device *ua)
{
	struct ua_mkii_output *s = &ua->mkii_output;
	const u32 *old = ua->audio.rb_synced, *rb = ua->mixer_rb_data;

	return s->since && !s->failed && s->generation == ua->mixer_rb_generation &&
		ua->audio.rb_synced_valid && old[0] == rb[0] && old[2] == rb[2] &&
		old[3] == rb[3] && old[6] == rb[6] && ua->host && !ua->host->n_instances &&
		ua_mkii_native_clock(&ua->audio) && s->gain_mask == 3 &&
		ua_mkii_gain_mask(ua) == 3 && ua_mkii_page_ready(ua);
}

static bool ua_mkii_send_clean(struct ua_device *ua)
{
	return !ua->mkii_output.mailbox_lost && ua->mixer_ready && ua->mixer_seq_wr != U32_MAX &&
		!ua->mixer_dirty && !ua->mixer_zero_pending && ua_mkii_masks_clear(ua);
}

static bool ua_mkii_send_idle(struct ua_device *ua, u32 wr, u32 rd)
{
	return wr == ua->mixer_seq_wr && wr == rd && ua_mkii_send_clean(ua);
}

/* The reserved route must stay confirmed through an ordinary edit.
 * Proc validates the cached acknowledgement, service supplies live reads.
 * Neither may skip panel checks or turn a busy edit into a new offer.
 */
static bool ua_mkii_send_evidence(struct ua_device *ua, int mask, u32 wr, u32 rd)
{
	struct ua_mkii_output *s = &ua->mkii_output;

	if (s->edit_mask) {
		if (!ua_mkii_mute_sequence(ua, wr, rd) || !s->busy || s->relay ||
		    s->scope == UA_MKII_PAIR_EDIT || mask != s->edit_mask)
			return false;
	} else if (s->busy || !ua_mkii_send_idle(ua, wr, rd) || (!s->direct_busy && mask < 0)) {
		return false;
	}
	return ua_mkii_send_panel(ua);
}

/* Also run on service ticks with no new page. One disqualifying sample
 * ends an active lease, even if the caller never saw that sample.
 */
void ua_mkii_send_service(struct ua_device *ua, u32 wr, u32 rd)
{
	lockdep_assert_held(&ua->lock);
	if (!ua_mkii_send_evidence(ua, ua_mkii_direct_mask(ua), wr, rd))
		ua_mkii_send_lost(ua);
}

void ua_mkii_send_status(struct ua_device *ua, int *mask, u64 *revision, bool *offer)
{
	struct ua_mkii_output *s = &ua->mkii_output;
	unsigned long flags;

	lockdep_assert_held(&ua->lock);
	*mask = ua_mkii_direct_mask(ua);
	*offer = ua_mkii_send_evidence(ua, *mask, ua->mixer_seq_wr,
				       s->edit_mask ? s->rd : ua->mixer_seq_wr);
	if (!*offer)
		ua_mkii_send_lost(ua);
	*offer = *offer && !s->busy && !s->direct_busy && *mask >= 0;
	spin_lock_irqsave(&ua->audio.timer_lock, flags);
	*offer = *offer && s->generation > s->direct_floor && ua_mkii_lease_available_locked(ua) &&
		ua_mkii_lease_enabled_locked(ua) == !!*mask;
	*revision = ua_mkii_lease_revision_locked(ua);
	spin_unlock_irqrestore(&ua->audio.timer_lock, flags);
}

/* No PCI reads under the final fence. Before staging and after consumption
 * verify the transport independently of PCM substreams or panel ownership.
 */
static bool ua_mkii_send_transport(struct ua_device *ua)
{
	unsigned long flags;
	u32 wr, rd;
	bool live;

	spin_lock_irqsave(&ua->audio.timer_lock, flags);
	live = ua_mkii_lease_live_locked(ua);
	spin_unlock_irqrestore(&ua->audio.timer_lock, flags);
	if (!live || !ua_mkii_running_transport(ua))
		return false;
	wr = ua_read(ua, UA_REG_MIXER_SEQ_WR);
	rd = ua_read(ua, UA_REG_MIXER_SEQ_RD);
	return ua_mkii_send_idle(ua, wr, rd);
}

static u64 ua_mkii_send_until_locked(struct ua_device *ua)
{
	return ua_mkii_lease_live_locked(ua) ? ua_mkii_lease_until_locked(ua) : 0;
}

/* Once posted, always resolve both endpoints. A late receipt is distinct
 * from uncertain consumption. STOP can deny success while still leaving
 * reliable proof of an ON that the queued worker must now clear.
 */
static int ua_mkii_send_complete(struct ua_device *ua, int target, u64 expires)
{
	struct ua_mkii_output *s = &ua->mkii_output;
	struct ua_audio *a = &ua->audio;
	unsigned long flags;
	bool valid, dma;
	u64 until;
	int ret;

	s->direct_busy = true;
	for (;;) {
		spin_lock_irqsave(&a->timer_lock, flags);
		if (expires && ktime_get_boottime_ns() >= expires)
			ua_mkii_lease_retire_locked(ua);
		until = ua_mkii_send_until_locked(ua);
		spin_unlock_irqrestore(&a->timer_lock, flags);
		ret = ua_mkii_direct_poll(ua, until);
		if (ret != -EAGAIN)
			break;
		mutex_unlock(&ua->lock);
		msleep(5);
		mutex_lock(&ua->lock);
		if (!ua_mkii_present(ua)) {
			ret = ua_mkii_direct_poll(ua, 0);
			break;
		}
	}

	valid = !ret && ua_mkii_send_transport(ua);
	dma = expires && !ret && ua_mkii_send_panel(ua) && down_read_trylock(&a->dma_sem);
	spin_lock_irqsave(&a->lock, flags);
	spin_lock(&a->timer_lock);
	if (!ret)
		ret = ua_mkii_direct_finish(ua, valid &&
					    ktime_get_boottime_ns() < ua_mkii_send_until_locked(ua));
	s->direct_busy = false;
	s->direct_floor = ua->mixer_rb_generation;
	/* Keep validating the physical page between service ticks, but
	 * no pre-transition gesture may be used for a mailbox edit.
	 */
	if (s->since)
		s->since = s->generation + 1;
	ua_mkii_lease_changed_locked(ua);
	if (expires) {
		if (ret || !dma || !ua_mkii_duplex_locked(ua, expires)) {
			ua_mkii_lease_retire_locked(ua);
			ret = -EIO;
		} else if (!target) {
			ua_mkii_lease_empty_locked(ua);
		}
	}
	spin_unlock(&a->timer_lock);
	spin_unlock_irqrestore(&a->lock, flags);
	if (dma)
		up_read(&a->dma_sem);
	return ret;
}

/* Called only by the retirement worker, behind any in-flight put. Stage
 * one zero per confirmed bit under the original shared cleanup deadline.
 */
static int ua_mkii_send_withdraw(struct ua_device *ua, u64 until)
{
	unsigned long flags;
	int mask, ret;
	unsigned int ch;

	mask = ua_mkii_direct_mask(ua);
	if (mask <= 0)
		return mask;
	for (ch = 0; ch < 2; ch++) {
		if (!(mask & BIT(ch)))
			continue;
		if (ktime_get_boottime_ns() >= until || !ua_mkii_send_transport(ua))
			return -EIO;
		ret = ua_mkii_direct_stage(ua, ch, false);
		if (ret)
			return ret;
		spin_lock_irqsave(&ua->audio.timer_lock, flags);
		ret = ua_mkii_direct_publish(ua, ua_mkii_lease_live_locked(ua) &&
					    ktime_get_boottime_ns() < until);
		if (!ret)
			ua_mkii_lease_changed_locked(ua);
		spin_unlock_irqrestore(&ua->audio.timer_lock, flags);
		if (ret)
			return ret;
		mask &= ~BIT(ch);
		ret = ua_mkii_send_complete(ua, mask, 0);
		if (ret || ua_mkii_direct_mask(ua) != mask)
			return -EIO;
	}
	return 0;
}

/* Hold ioctl_sem read and host->mutex throughout. Require a serviced
 * page armed after admission, unchanged since the caller's observation.
 * Renewal also proves both rings are idle without posting any entries.
 */
static int ua_mkii_send_request(struct ua_device *ua, const s64 *req)
{
	struct ua_mkii_output *s = &ua->mkii_output;
	struct ua_audio *a = &ua->audio;
	u64 start = ktime_get_boottime_ns(), expires = req[3], generation = req[2];
	u64 initial = ua->mixer_rb_generation, revision;
	bool renew = req[0] == UA_MKII_RENEW, on = req[1] != 0;
	unsigned int ch = req[0] - UA_MKII_SEND1;
	unsigned long flags;
	bool offer, dma, ok;
	int mask, ret;

	if (req[1] < (renew ? 1 : 0) || req[1] > (renew ? 3 : 1))
		return -EINVAL;
	if (expires <= start || expires - start > 2 * NSEC_PER_SEC || generation > initial)
		return -ESTALE;
	for (;;) {
		ua_mkii_send_status(ua, &mask, &revision, &offer);
		if (!offer || generation <= s->direct_floor || generation < s->since ||
		    signal_pending(current) || ktime_get_boottime_ns() >= expires)
			return -ESTALE;
		if (renew && (mask != req[1] || generation <= s->renewed))
			return -ESTALE;
		if (!renew && !!(mask & BIT(ch)) == on)
			return -EALREADY;
		if (s->generation > initial && ua->mkii_panel_sample_ns >= start)
			break;
		mutex_unlock(&ua->lock);
		msleep(20);
		mutex_lock(&ua->lock);
	}
	if (!ua_mkii_send_transport(ua)) {
		ua_mkii_send_lost(ua);
		return -ESTALE;
	}
	ret = renew ? ua_mkii_direct_idle(ua) : ua_mkii_direct_stage(ua, ch, on);
	if (ret) {
		ua_mkii_send_lost(ua);
		return ret;
	}
	dma = down_read_trylock(&a->dma_sem);
	spin_lock_irqsave(&a->lock, flags);
	spin_lock(&a->timer_lock);
	ok = dma && ua_mkii_duplex_locked(ua, S64_MAX);
	if (!ok)
		ua_mkii_lease_retire_locked(ua);
	ok = ok && !signal_pending(current) && ktime_get_boottime_ns() < expires &&
		(!on || ua_mkii_lease_arm_locked(ua, expires, renew));
	if (renew) {
		ret = ok ? 0 : -ESTALE;
		if (ok)
			s->renewed = s->generation;
	} else {
		ret = ua_mkii_direct_publish(ua, ok);
		if (ret && ok && !mask)
			ua_mkii_lease_empty_locked(ua);
		if (!ret)
			ua_mkii_lease_changed_locked(ua);
	}
	spin_unlock(&a->timer_lock);
	spin_unlock_irqrestore(&a->lock, flags);
	if (dma)
		up_read(&a->dma_sem);
	if (!ret && !renew)
		ret = ua_mkii_send_complete(ua, mask ^ BIT(ch), expires);
	return ret ? ret : 1;
}
