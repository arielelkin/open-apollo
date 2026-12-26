/* SPDX-License-Identifier: GPL-2.0-only */
/* Included only by ua_core.c. Isolated MON mailbox checks. */
struct ua_mkii_observation {
	u32 flags, monitor, gain, alt, seq;
	u64 generation;
};

/* Private QA only. A delayed privileged writer must not act on a stale
 * confirmation. Accept exactly "mute " and 16 lowercase hex digits giving
 * an absolute CLOCK_BOOTTIME deadline in nanoseconds.
 */
static int ua_mkii_parse_deadline(const char *buf, size_t count, u64 *expires)
{
	u64 value = 0;
	unsigned int i;

	if (count != 16)
		return -EINVAL;
	for (i = 0; i < count; i++) {
		char c = buf[i];

		value <<= 4;
		if (c >= '0' && c <= '9')
			value |= c - '0';
		else if (c >= 'a' && c <= 'f')
			value |= c - 'a' + 10;
		else
			return -EINVAL;
	}
	*expires = value;
	return 0;
}

static int ua_mkii_mute_deadline(const char *buf, size_t count, u64 *expires)
{
	if (count != 21 || memcmp(buf, "mute ", 5))
		return -EINVAL;
	return ua_mkii_parse_deadline(buf + 5, count - 5, expires);
}

static bool ua_mkii_mute_current(u64 expires)
{
	u64 now = ktime_get_boottime_ns();

	return expires > now && expires - now <= 15ULL * NSEC_PER_SEC;
}

static bool ua_mkii_panel_words_valid(const u32 *rb)
{
	return rb[0] != U32_MAX && rb[2] != U32_MAX && rb[3] != U32_MAX &&
		rb[6] != U32_MAX && rb[38] != U32_MAX && rb[39] != U32_MAX &&
		UA_RB_HP1_VOLUME(rb[2]) <= 192;
}

/* ua->lock held. Never infer acknowledgement from the write cache. */
static int ua_mkii_panel_snapshot(struct ua_device *ua, struct ua_mkii_observation *obs)
{
	u32 *rb = ua->mixer_rb_data;
	unsigned int i;

	if (!ua->mkii_test ||
	    !READ_ONCE(ua->audio.dsp_service_running) ||
	    READ_ONCE(ua->audio.dsp_service_count) < 5 ||
	    ua->audio.ax_fault_latch || !ua->mixer_ready || !ua->mixer_rb_seen ||
	    !ua->mixer_rb_generation || !ua->host ||
	    (ua_mkii_panel_test && (ua_strips_live(ua) || !ua_mkii_link_ready(ua))) ||
	    !ua_mkii_panel_words_valid(rb) || UA_RB_HIZ_DETECT(rb[0], 0) ||
	    UA_RB_ALTMON_SEL(rb[6]))
		return -EIO;
	/* Recheck the attended test conditions under the same lock as
	 * publication. Userspace checks can age while waiting for sudo.
	 * Runtime effect transitions are checked by the typed request
	 * and exact readback checks. Legacy tests require both bits off.
	 */
	if ((!mkii_controls && (UA_RB_MON_DIM(rb[2]) || UA_RB_MON_MONO(rb[2]))) ||
	    UA_RB_TALKBACK(rb[6]) ||
	    !UA_RB_HP_FOCUS_VALID(rb[0]) || UA_RB_HP_FOCUS_HP(rb[0]))
		return -EPERM;
	for (i = 0; i < 2; i++) {
		int gain = ua_preamp_gain_db_from_code(UA_RB_PREAMP_GAINC(rb[3], i));

		if (!UA_RB_PREAMP_MICLINE(rb[0], i) || UA_RB_PREAMP_48V(rb[0], i) ||
		    UA_RB_PREAMP_LINK(rb[0], i) || (!mkii_controls && gain < 28) || gain > 47)
			return -EPERM;
	}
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

static int ua_mkii_observe(struct ua_device *ua, struct ua_mkii_observation *obs)
{
	if (!ua->mkii_test || !ua_mkii_panel_test || ua->mkii_pcm_open ||
	    ua->mkii_capture_used || ua->audio.transport_running)
		return -EIO;
	if (UA_RB_MON_VOLUME(ua->mixer_rb_data[2]))
		return -EPERM;
	return ua_mkii_panel_snapshot(ua, obs);
}

/* Only the driver's typed control encoders construct these. A preamp
 * gain change uses one atomic batch for its three settings.
 */
struct ua_mkii_setting {
	u32 index, mask, value;
};

/* The caller holds ua->lock and checked that the entire mailbox was idle.
 * A changed host sequence is publication, not hardware acknowledgement.
 * Roll back only when every change is still private to the write cache.
 */
static int ua_mkii_publish(struct ua_device *ua, const struct ua_mkii_setting *batch,
			   unsigned int count, u64 expires, bool *published)
{
	u32 saved[3], seq = ua->mixer_seq_wr;
	unsigned int i;
	u64 pending = 0;
	int ret = 0;

	*published = false;
	if (count < 1 || count > 3)
		return -EINVAL;
	for (i = 0; i < count; i++) {
		u32 index = batch[i].index;

		if (index >= UA_MIXER_BATCH_COUNT || !batch[i].mask ||
		    (pending & BIT_ULL(index)))
			return -EINVAL;
		pending |= BIT_ULL(index);
		saved[i] = ua->mixer_val[index];
	}
	for (i = 0; i < count; i++) {
		ret = ua_mixer_write_setting_locked(ua, batch[i].index,
						    batch[i].value, batch[i].mask);
		if (ret)
			goto undo;
	}
	if (!ua_mkii_mute_current(expires))
		ret = -ETIMEDOUT;
	else
		ua_mixer_flush_before(ua, expires);
	*published = ua->mixer_seq_wr != seq;
	if (!*published)
		goto undo;
	if (ua->mixer_seq_wr != seq + 1 || ua->mixer_zero_pending != pending)
		return -EIO;
	for (i = 0; i < count; i++)
		if (ua->mixer_mask[batch[i].index])
			return -EIO;
	return ret;

undo:
	for (i = 0; i < count; i++) {
		ua->mixer_val[batch[i].index] = saved[i];
		ua->mixer_mask[batch[i].index] = 0;
	}
	ua->mixer_dirty = false;
	return ret ? ret : -EAGAIN;
}

/* Publish immediately. The service loop owns the zero pass.
 * Wait outside the mutex. A failed or interrupted verification after
 * staging never permits a second request in the same probe.
 */
static int ua_mkii_panel_mute(struct ua_device *ua, u64 expires)
{
	const struct ua_mkii_setting mute = { 2, BIT(16), BIT(16) };
	struct ua_mkii_observation base, obs;
	unsigned int n, confirmed = 0;
	unsigned long deadline = jiffies + msecs_to_jiffies(1200);
	int ret;

	mutex_lock(&ua->lock);
	ret = ua_mkii_mute_current(expires) ? ua_mkii_observe(ua, &base) : -ETIMEDOUT;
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
		if (!ret && !ua_mkii_mute_current(expires))
			ret = -ETIMEDOUT;
		if (!ret && obs.generation > base.generation) {
			ua->mkii_panel_used = true;
			ret = ua_mkii_publish(ua, &mute, 1, expires,
					      &ua->mkii_panel_published);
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
