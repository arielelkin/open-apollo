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
	/* With output focus unset, only the two Twin preamps are valid
	 * selections. Bit 26 has meaning only when bit 27 is set.
	 */
	return rb[0] != U32_MAX && rb[2] != U32_MAX && rb[3] != U32_MAX &&
		rb[6] != U32_MAX && rb[38] != U32_MAX && rb[39] != U32_MAX &&
		UA_RB_HP1_VOLUME(rb[2]) <= 192 &&
		(UA_RB_HP_FOCUS_VALID(rb[0]) || UA_RB_SEL_INPUT(rb[3]) < 2);
}

enum ua_mkii_panel_scope {
	UA_MKII_MONITOR, UA_MKII_HEADPHONES, UA_MKII_LINE, UA_MKII_BENCH_INPUT,
};

static bool ua_mkii_muted(u32 mon)
{
	return UA_RB_MON_MUTE(mon) &&
		!UA_RB_MON_DIM(mon) && !UA_RB_MON_MONO(mon);
}

static bool ua_mkii_parked(u32 mon)
{
	return !UA_RB_MON_VOLUME(mon) && ua_mkii_muted(mon);
}

static bool ua_mkii_line_parked(u32 mon)
{
	return ua_mkii_parked(mon) && !UA_RB_HP1_VOLUME(mon);
}

/* During playback the bench has one fixed MON checkpoint. The desktop
 * also requires an observed unmute at zero and the current restore limit.
 */
static bool ua_mkii_hp_live(struct ua_device *ua, u32 mon)
{
	u32 raw = UA_RB_MON_VOLUME(mon);

	if (!raw || raw > 136 || UA_RB_MON_MUTE(mon) || UA_RB_MON_DIM(mon) ||
	    UA_RB_MON_MONO(mon))
		return false;
	if (mkii_controls == 2)
		return raw == 136;
	return mkii_controls == 1 && ua->mkii_monitor.unmuted_at_zero &&
		raw <= ua->mkii_monitor.resume_level;
}

static bool ua_mkii_hp_position(struct ua_device *ua)
{
	u32 mon = ua->mixer_rb_data[2];

	return ua_mkii_parked(mon) || ua_mkii_hp_live(ua, mon);
}

static bool ua_mkii_link_matched(const u32 *rb)
{
	u32 f = rb[0];

	return UA_RB_PREAMP_MICLINE(f, 0) && UA_RB_PREAMP_MICLINE(f, 1) &&
		UA_RB_PREAMP_GAINC(rb[3], 0) == UA_RB_PREAMP_GAINC(rb[3], 1) &&
		UA_RB_PREAMP_PAD(f, 0) == UA_RB_PREAMP_PAD(f, 1) &&
		UA_RB_PREAMP_LOWCUT(f, 0) == UA_RB_PREAMP_LOWCUT(f, 1) &&
		UA_RB_PREAMP_PHASE(f, 0) == UA_RB_PREAMP_PHASE(f, 1);
}

/* Cached observations only. Learned limits may survive a change of MON
 * volume. Commands still require the appropriate output position below.
 */
static bool ua_mkii_panel_eligible(struct ua_device *ua, enum ua_mkii_panel_scope scope)
{
	const u32 *rb = ua->mixer_rb_data;
	bool bench = scope == UA_MKII_BENCH_INPUT;
	bool independent = bench && ua_mkii_relay_profile();
	bool input = bench || scope == UA_MKII_LINE;
	bool hp = scope == UA_MKII_HEADPHONES;
	unsigned int i;

	if (!ua_mkii_panel_words_valid(rb))
		return false;
	if (ua_mkii_desktop() && !bench)
		return scope == UA_MKII_MONITOR && UA_RB_MON_VOLUME(rb[2]) <= 192;
	if (UA_RB_HIZ_DETECT(rb[0], 0) ||
	    UA_RB_ALTMON_SEL(rb[6]) || UA_RB_TALKBACK(rb[6]))
		return false;
	/* Only the combined desktop profile addresses relays independently
	 * of the encoder. Its selector and output levels must still match
	 * the original snapshot throughout the operation.
	 */
	if (mkii_controls != 1 && !independent &&
	    (!UA_RB_HP_FOCUS_VALID(rb[0]) || UA_RB_HP_FOCUS_HP(rb[0])))
		return false;
	if (!mkii_controls && (UA_RB_MON_DIM(rb[2]) || UA_RB_MON_MONO(rb[2])))
		return false;
	if (input || hp) {
		if (!mkii_controls || ua_strips_mkii_monitor(ua))
			return false;
		if (bench && mkii_controls != 2 && !(ua_mkii_desktop() && mkii_source_switch))
			return false;
		if (independent) {
			/* MON mute does not silence HP. Never move either level. */
			if (!ua_mkii_muted(rb[2]) || UA_RB_MON_VOLUME(rb[2]) > 192 ||
			    UA_RB_HP1_VOLUME(rb[2]))
				return false;
		} else if (bench && !ua_mkii_line_parked(rb[2]))
			return false;
		if (hp && (UA_RB_MON_VOLUME(rb[2]) > 136 ||
			   UA_RB_MON_DIM(rb[2]) || UA_RB_MON_MONO(rb[2])))
			return false;
		if (scope == UA_MKII_LINE &&
		    (mkii_controls != 1 || UA_RB_MON_VOLUME(rb[2]) > 148 ||
		     UA_RB_MON_DIM(rb[2]) || UA_RB_MON_MONO(rb[2])))
			return false;
	}
	for (i = 0; i < 2; i++) {
		/* Do not admit reserved GainC codes that display as 65 dB. */
		int gain = UA_RB_PREAMP_GAIN_DB(rb[3], i);

		if (UA_RB_PREAMP_48V(rb[0], i) || (!mkii_controls && gain < 28) ||
		    gain > (independent ? UA_PREAMP_GAIN_MAX_DB : 47))
			return false;
		if (input) {
			if (gain < UA_PREAMP_GAIN_MIN_DB || ua->audio.preamp[i].custom ||
			    ua->audio.preamp[i].unison_owned)
				return false;
		}
		if (independent && UA_RB_PREAMP_LINK(rb[0], i))
			return false;
		if (!bench && (!UA_RB_PREAMP_MICLINE(rb[0], i) || UA_RB_PREAMP_LINK(rb[0], i)))
			return false;
	}
	/* The only bench states are unlinked with at most one MIC,
	 * or a matched LINE pair with both link bits set.
	 */
	if (!bench || independent)
		return true;
	if (UA_RB_PREAMP_LINK(rb[0], 0) != UA_RB_PREAMP_LINK(rb[0], 1))
		return false;
	if (UA_RB_PREAMP_LINK(rb[0], 0))
		return mkii_controls == 2 && ua_mkii_link_matched(rb);
	return UA_RB_PREAMP_MICLINE(rb[0], 0) || UA_RB_PREAMP_MICLINE(rb[0], 1);
}

static bool ua_mkii_panel_allowed(struct ua_device *ua, enum ua_mkii_panel_scope scope)
{
	return (scope != UA_MKII_LINE || ua_mkii_line_parked(ua->mixer_rb_data[2])) &&
		(scope != UA_MKII_HEADPHONES || ua_mkii_hp_position(ua)) &&
		ua_mkii_panel_eligible(ua, scope);
}

/* ua->lock held. Never infer acknowledgement from the write cache. */
static int ua_mkii_panel_snapshot(struct ua_device *ua, struct ua_mkii_observation *obs,
				  enum ua_mkii_panel_scope scope)
{
	u32 *rb = ua->mixer_rb_data;
	unsigned int i;

	if (!ua->mkii_test ||
	    !READ_ONCE(ua->audio.dsp_service_running) ||
	    READ_ONCE(ua->audio.dsp_service_count) < 5 ||
	    ua->audio.ax_fault_latch || !ua->mixer_ready || !ua->mixer_rb_seen ||
	    !ua->mixer_rb_generation || !ua->host ||
	    (ua_mkii_panel_test && (ua_strips_live(ua) || !ua_mkii_link_ready(ua))))
		return -EIO;
	if (!ua_mkii_panel_allowed(ua, scope))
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

static int ua_mkii_observe(struct ua_device *ua, struct ua_mkii_observation *obs)
{
	if (!ua->mkii_test || !ua_mkii_panel_test || ua->mkii_pcm_open ||
	    ua->mkii_capture_used || ua->audio.transport_running)
		return -EIO;
	if (UA_RB_MON_VOLUME(ua->mixer_rb_data[2]))
		return -EPERM;
	return ua_mkii_panel_snapshot(ua, obs, UA_MKII_MONITOR);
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
