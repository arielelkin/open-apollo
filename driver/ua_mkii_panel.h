/* SPDX-License-Identifier: GPL-2.0-only */
/* Included only by ua_core.c. Isolated, one-way MON mute experiment. */
struct ua_mkii_observation {
	u32 flags, monitor, gain, alt, seq;
	u64 generation;
};

/* ua->lock held. Never infer acknowledgement from the write cache. */
static int ua_mkii_observe(struct ua_device *ua, struct ua_mkii_observation *obs)
{
	u32 *rb = ua->mixer_rb_data;
	unsigned int i;

	if (!ua->mkii_test || !ua_mkii_panel_test || ua->mkii_pcm_open ||
	    ua->mkii_capture_used || ua->audio.transport_running ||
	    !READ_ONCE(ua->audio.dsp_service_running) ||
	    READ_ONCE(ua->audio.dsp_service_count) < 5 ||
	    ua->audio.ax_fault_latch || !ua->mixer_ready || !ua->mixer_rb_seen ||
	    !ua->mixer_rb_generation || !ua->host || ua_strips_live(ua) ||
	    !ua_mkii_link_ready(ua) || rb[0] == U32_MAX || rb[2] == U32_MAX ||
	    rb[3] == U32_MAX || rb[6] == U32_MAX || rb[38] == U32_MAX ||
	    rb[39] == U32_MAX || UA_RB_HIZ_DETECT(rb[0], 0) ||
	    UA_RB_ALTMON_SEL(rb[6]) || UA_RB_MON_VOLUME(rb[2]) > 192)
		return -EIO;
	for (i = 0; i < 2; i++)
		if (!UA_RB_PREAMP_MICLINE(rb[0], i) || UA_RB_PREAMP_48V(rb[0], i))
			return -EPERM;
	if (ua->mixer_dirty || ua->mixer_zero_pending ||
	    ua_read(ua, UA_REG_MIXER_SEQ_WR) != ua->mixer_seq_wr ||
	    ua_read(ua, UA_REG_MIXER_SEQ_RD) != ua->mixer_seq_wr)
		return -EAGAIN;
	for (i = 0; i < UA_MIXER_BATCH_COUNT; i++)
		if (ua->mixer_mask[i])
			return -EAGAIN;
	*obs = (struct ua_mkii_observation) {
		.flags = rb[0], .monitor = rb[2], .gain = rb[3], .alt = rb[6],
		.seq = ua->mixer_seq_wr, .generation = ua->mixer_rb_generation,
	};
	return 0;
}

/* Publish immediately. The service loop owns the zero pass.
 * Wait outside the mutex. A failed or interrupted verification after
 * staging never permits a second request in the same probe.
 */
static int ua_mkii_panel_mute(struct ua_device *ua)
{
	struct ua_mkii_observation base, obs;
	unsigned int n, confirmed = 0;
	unsigned long deadline = jiffies + msecs_to_jiffies(1200);
	int ret;

	mutex_lock(&ua->lock);
	ret = ua_mkii_observe(ua, &base);
	if (!ret && (ua->mkii_panel_used || base.monitor & BIT(16) ||
		     base.seq >= U32_MAX - 2))
		ret = -EALREADY;
	mutex_unlock(&ua->lock);
	if (ret)
		return ret;

	for (n = 0; n < 60; n++) {
		msleep(20);
		mutex_lock(&ua->lock);
		ret = ua_mkii_observe(ua, &obs);
		if (!ret && (time_after_eq(jiffies, deadline) || ua->mkii_panel_used ||
			     obs.flags != base.flags ||
			     obs.gain != base.gain || obs.alt != base.alt ||
			     obs.monitor != base.monitor || obs.seq != base.seq))
			ret = -ESTALE;
		if (!ret && obs.generation > base.generation) {
			u32 saved = ua->mixer_val[2];

			ua->mkii_panel_used = true;
			ret = ua_mixer_write_setting_locked(ua, 2, BIT(16), BIT(16));
			if (!ret) {
				ua_mixer_flush_settings(ua);
				/* Host publication only. Device acceptance is fenced below. */
				ua->mkii_panel_published = ua->mixer_seq_wr != base.seq;
				if (ua->mixer_seq_wr == base.seq &&
				    ua->mixer_mask[2] == BIT(16)) {
					/* No publication. No other writer held the lock. */
					ua->mixer_val[2] = saved;
					ua->mixer_mask[2] = 0;
					ua->mixer_dirty = false;
					ret = -EAGAIN;
				} else if (ua->mixer_seq_wr != base.seq + 1 ||
					   ua->mixer_mask[2] ||
					   ua->mixer_zero_pending != BIT_ULL(2)) {
					ret = -EIO;
				}
			}
			mutex_unlock(&ua->lock);
			break;
		}
		mutex_unlock(&ua->lock);
		if (ret)
			return ret;
	}
	if (n == 60 || ret)
		return ret ? ret : -ETIMEDOUT;

	for (n = 0; n < 100; n++) {
		msleep(20);
		mutex_lock(&ua->lock);
		ret = ua_mkii_observe(ua, &obs);
		mutex_unlock(&ua->lock);
		if (ret == -EAGAIN && !confirmed)
			continue;
		if (ret)
			return ret;
		if (obs.flags != base.flags || obs.gain != base.gain ||
		    obs.alt != base.alt || obs.seq != base.seq + 2)
			return -ESTALE;
		if (!confirmed) {
			base.generation = obs.generation;
			confirmed++;
		} else if (obs.generation > base.generation) {
			if (obs.monitor != (base.monitor | BIT(16)))
				return -EIO;
			base.generation = obs.generation;
			if (++confirmed == 3)
				return 0;
		}
	}
	return -ETIMEDOUT;
}
