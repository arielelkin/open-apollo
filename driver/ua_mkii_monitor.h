/* SPDX-License-Identifier: GPL-2.0-only */
/* Included by ua_core.c after ua_mkii_panel.h. A finite, attended duplex
 * check. There is deliberately no general mixer write, reset or retry.
 */
#define UA_MKII_MON_FIELDS (BIT(16) | 0xffU)

struct ua_mkii_monitor_change {
	const char *command;
	u32 before, after;
};

/* The operator establishes the upper bound physically. First attenuate,
 * exercise mute at the lower position, then restore the original level.
 * No request both selects a level and changes mute.
 */
static const struct ua_mkii_monitor_change ua_mkii_steps[] = {
	{ "level 136 ", 148, 136 },
	{ "mute 1 ", 136, 136 | BIT(16) },
	{ "mute 0 ", 136 | BIT(16), 136 },
	{ "level 148 ", 136, 148 },
};

/* Called under ua->lock on every serviced snapshot, even while the DSP
 * mailbox is busy or the requesting task is asleep. A transient panel
 * change must not disappear behind the next sample. After publication
 * allow only the old state followed by the exact target, never a reversal.
 */
void ua_mkii_monitor_readback(struct ua_device *ua, u64 sample_ns)
{
	struct ua_mkii_monitor_state *s = &ua->mkii_monitor;
	const struct ua_mkii_monitor_change *change;
	u32 *rb = ua->mixer_rb_data;
	u32 fields = rb[2] & UA_MKII_MON_FIELDS;

	lockdep_assert_held(&ua->lock);
	if (!mkii_monitor_test)
		return;
	if (!s->transport || s->verified >= ARRAY_SIZE(ua_mkii_steps)) {
		s->sample_ns = sample_ns;
		return;
	}
	change = &ua_mkii_steps[s->verified];
	if (!ua_mkii_monitor_fresh(ua) || rb[0] != s->flags || rb[3] != s->gain ||
	    rb[6] != s->alt || rb[38] == U32_MAX || rb[39] == U32_MAX ||
	    (rb[2] & ~UA_MKII_MON_FIELDS) != s->other)
		s->invalid = true;
	if (s->published > s->verified && fields == change->after)
		s->moved = true;
	else if (s->moved || fields != change->before)
		s->invalid = true;
	s->sample_ns = sample_ns;
}

static int ua_mkii_monitor_parse(const char *buf, size_t count,
				  unsigned int *step, u64 *expires)
{
	unsigned int i;

	for (i = 0; i < ARRAY_SIZE(ua_mkii_steps); i++) {
		const char *prefix = ua_mkii_steps[i].command;
		size_t len = strlen(prefix);

		if (count == len + 16 && !memcmp(buf, prefix, len)) {
			*step = i;
			return ua_mkii_parse_deadline(buf + len, 16, expires);
		}
	}
	return -EINVAL;
}

static bool ua_mkii_monitor_current(u64 expires)
{
	u64 now = ktime_get_boottime_ns();

	return now < expires && expires - now <= 4ULL * NSEC_PER_SEC;
}

/* Compare every unrelated field, including the other bits of word 2.
 * This baseline stays fixed across all four transactions.
 */
static bool ua_mkii_matches(const struct ua_mkii_monitor_state *s,
			    const struct ua_mkii_observation *o, u32 expected)
{
	return o->seq == s->seq && o->flags == s->flags && o->gain == s->gain &&
		o->alt == s->alt && o->monitor == (s->other | expected);
}

static int ua_mkii_monitor_sample(struct ua_device *ua,
				   struct ua_mkii_observation *obs)
{
	unsigned long flags;
	int ret;

	if (!ua->host || !READ_ONCE(ua->audio.dsp_service_running) ||
	    !ua_mkii_monitor_fresh(ua) || !ua_mkii_monitor_ready(ua))
		return -EIO;
	ret = ua_mkii_panel_snapshot(ua, obs);
	/* A stop or stale sample during either SEQ read invalidates even
	 * the last acknowledgement. No PCI access inside the fence.
	 */
	if (!ua_mkii_hold_running(ua, &flags))
		return -EIO;
	ua_mkii_release_running(ua, flags);
	return ret;
}

/* Enter and leave with ua->lock held. Never sleep while holding it.
 * attempted > verified is a permanent interlock after any failure.
 */
static int ua_mkii_monitor_change(struct ua_device *ua, unsigned int step,
				   u64 expires)
{
	const struct ua_mkii_monitor_change *change = &ua_mkii_steps[step];
	struct ua_mkii_monitor_state *s = &ua->mkii_monitor;
	struct ua_mkii_observation obs;
	unsigned int i, confirm = 0;
	unsigned long flags;
	u32 mask = (change->before ^ change->after) & BIT(16) ? BIT(16) : 0xff;
	bool published;
	int ret;

	if (!step) {
		spin_lock_irqsave(&ua->audio.timer_lock, flags);
		s->transport = ua->audio.transport_gen;
		s->stops = ua->audio.mkii_stops;
		s->clock_changes = ua->audio.clock_lock_changes;
		spin_unlock_irqrestore(&ua->audio.timer_lock, flags);
	}
	if (!s->transport || !ua_mkii_monitor_current(expires))
		return -ETIMEDOUT;
	ret = ua_mkii_monitor_sample(ua, &obs);
	if (ret)
		return ret;
	if (!step) {
		s->flags = obs.flags;
		s->gain = obs.gain;
		s->alt = obs.alt;
		s->other = obs.monitor & ~UA_MKII_MON_FIELDS;
		s->seq = obs.seq;
	}
	if (!ua_mkii_matches(s, &obs, change->before) ||
	    obs.seq >= U32_MAX - 2 || obs.generation < s->generation)
		return -ESTALE;
	s->generation = obs.generation;

	for (i = 0; i < 60; i++) {
		mutex_unlock(&ua->lock);
		msleep(20);
		mutex_lock(&ua->lock);
		if (signal_pending(current))
			return -EINTR;
		if (!ua_mkii_monitor_current(expires) || !ua_mkii_monitor_fresh(ua))
			return -ETIMEDOUT;
		if (ua->mixer_rb_generation == s->generation)
			continue;
		ret = ua_mkii_monitor_sample(ua, &obs);
		if (ret)
			return ret;
		if (obs.generation <= s->generation ||
		    !ua_mkii_matches(s, &obs, change->before))
			return -ESTALE;
		if (signal_pending(current))
			return -EINTR;
		if (!ua_mkii_monitor_current(expires) || !ua_mkii_monitor_fresh(ua))
			return -ETIMEDOUT;
		ret = ua_mkii_publish(ua, change->after & mask, mask, expires, &published);
		if (published)
			s->published = step + 1;
		if (ret)
			return ret;
		s->generation = obs.generation;
		s->seq += 2;
		break;
	}
	if (i == 60)
		return -ETIMEDOUT;

	/* Wait for the DSP to consume both the write and the zero pass.
	 * The first idle sample starts the fence. Two newer samples must
	 * then match exactly, with no change in any other field.
	 */
	for (i = 0; i < 100; i++) {
		mutex_unlock(&ua->lock);
		msleep(20);
		mutex_lock(&ua->lock);
		if (!ua_mkii_monitor_current(expires) || !ua_mkii_monitor_fresh(ua))
			return -ETIMEDOUT;
		if (ua->mixer_rb_generation == s->generation)
			continue;
		ret = ua_mkii_monitor_sample(ua, &obs);
		if (ret == -EAGAIN && !confirm)
			continue;
		if (ret)
			return ret;
		if (obs.generation <= s->generation || obs.seq != s->seq ||
		    obs.flags != s->flags || obs.gain != s->gain || obs.alt != s->alt ||
		    (obs.monitor & ~UA_MKII_MON_FIELDS) != s->other)
			return -ESTALE;
		if (!ua_mkii_matches(s, &obs, change->after) &&
		    (confirm || !ua_mkii_matches(s, &obs, change->before)))
			return -EIO;
		s->generation = obs.generation;
		if (++confirm == 3) {
			/* Commit verification in the same critical section as the
			 * final STOP check. A later STOP blocks the next step.
			 */
			if (!ua_mkii_hold_running(ua, &flags))
				return -EIO;
			ret = -ETIMEDOUT;
			if (s->moved && ua_mkii_monitor_current(expires)) {
				s->verified = step + 1;
				s->moved = false;
				ret = 0;
			}
			ua_mkii_release_running(ua, flags);
			return ret;
		}
	}
	return -ETIMEDOUT;
}

static int ua_mkii_monitor_request(struct ua_device *ua, unsigned int step,
				    u64 expires)
{
	struct ua_mkii_monitor_state *s = &ua->mkii_monitor;
	int ret;

	if (!mkii_monitor_test || !ua->mkii_test || !ua_mkii_duplex ||
	    ua_mkii_panel_test || mkii_capture_once || step >= ARRAY_SIZE(ua_mkii_steps))
		return -EPERM;
	mutex_lock(&ua->lock);
	if (s->busy || s->invalid || s->attempted != s->verified || step != s->verified) {
		mutex_unlock(&ua->lock);
		return -EALREADY;
	}
	s->busy = true;
	s->attempted = step + 1;
	ret = ua_mkii_monitor_change(ua, step, expires);
	s->busy = false;
	mutex_unlock(&ua->lock);
	return ret;
}
