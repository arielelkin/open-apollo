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

static bool ua_mkii_fields_match(const struct ua_mkii_monitor_state *s,
				  u32 flags, u32 monitor, u32 gain, u32 alt, bool target)
{
	/* A desktop send is verified by both DSP rings and the route mask.
	 * For a mailbox command, compare the complete panel until publication.
	 * Relay confirmation always includes both preamps and parked MON.
	 * Other desktop edits then require the entire addressed field.
	 */
	if (ua_mkii_desktop() && s->direct_busy)
		return true;
	flags ^= target ? s->target_flags : s->flags;
	monitor ^= target ? s->target_monitor : s->monitor;
	gain ^= target ? s->target_gain : s->gain;
	if (s->source_busy && s->published > s->verified && ua_mkii_relay_profile()) {
		/* The addressed relay never writes HP or selects the encoder.
		 * Their valid physical changes can neither confirm nor reverse
		 * this command. panel_eligible still checks each sample. */
		flags &= ~GENMASK(27, 26);
		monitor &= ~GENMASK(15, 8);
		gain &= ~GENMASK(30, 28);
	}
	if (ua_mkii_desktop() && s->busy && !s->source_busy && s->published > s->verified) {
		switch (s->field_index) {
		case 0: return !(flags & s->field_mask);
		case 2: return !(monitor & s->field_mask);
		case 3: return !(gain & s->field_mask);
		default: return false;
		}
	}
	return !flags && !monitor && !gain && alt == s->alt;
}

/* The addressed source must match the initial observation even after
 * publication, when fields_match checks only the requested field.
 * A front jack overrides the stored source of channel 1 only.
 */
static bool ua_mkii_edit_ready(struct ua_device *ua, unsigned int ch)
{
	u32 flags = ua->mixer_rb_data[0];
	bool line = UA_RB_PREAMP_MICLINE(flags, ch);
	u32 gain = UA_RB_PREAMP_GAIN_DB(ua->mixer_rb_data[3], ch);

	if (line != UA_RB_PREAMP_MICLINE(ua->mkii_monitor.flags, ch) ||
	    ua->audio.preamp[ch].custom || ua->audio.preamp[ch].unison_owned ||
	    UA_RB_PREAMP_LINK(flags, 0) || UA_RB_PREAMP_LINK(flags, 1) ||
	    (!ch && UA_RB_HIZ_DETECT(flags, 0)))
		return false;
	/* Check the unclamped gain so only MIC codes 1..56 qualify. */
	return line || (!UA_RB_PREAMP_48V(flags, ch) &&
			gain >= UA_PREAMP_GAIN_MIN_DB && gain <= UA_PREAMP_GAIN_MAX_DB);
}

/* LINK is a single setting with feedback on both rear inputs. Neither
 * preamp may implicitly acquire the other one's source or gain.
 */
static bool ua_mkii_link_editable(struct ua_device *ua)
{
	const struct ua_mkii_monitor_state *s = &ua->mkii_monitor;
	const u32 *rb = ua->mixer_rb_data;
	unsigned int ch;

	if (UA_RB_HIZ_DETECT(rb[0], 0) ||
	    UA_RB_PREAMP_LINK(rb[0], 0) != UA_RB_PREAMP_LINK(rb[0], 1) ||
	    (rb[3] & (BIT(12) | BIT(13))))
		return false;
	for (ch = 0; ch < 2; ch++) {
		u32 gain = UA_RB_PREAMP_GAIN_DB(rb[3], ch);

		if (!UA_RB_PREAMP_MICLINE(rb[0], ch) || UA_RB_PREAMP_48V(rb[0], ch) ||
		    gain < UA_PREAMP_GAIN_MIN_DB || gain > UA_PREAMP_GAIN_MAX_DB ||
		    ua->audio.preamp[ch].custom || ua->audio.preamp[ch].unison_owned)
			return false;
	}
	/* A physical turn can arrive in the first unlinked sample. Only the
	 * two LINK bits confirm the command once both inputs are independent.
	 */
	if (s->published > s->verified && !(s->target_flags & s->field_mask) &&
	    !UA_RB_PREAMP_LINK(rb[0], 0))
		return true;
	return ua_mkii_link_matched(rb);
}

/* There is no 48V sensor in this readback. Verify the one stored flag,
 * including the return to OFF, without requiring that flag to stay zero.
 * The peer can already be powered. Never select a source on its behalf.
 * The caller holds ua->lock, including on each serviced observation. */
static bool ua_mkii_phantom_ready(struct ua_device *ua, unsigned int ch)
{
	const u32 *rb = ua->mixer_rb_data;
	unsigned int i;

	if (ch >= 2 || !ua_mkii_phantom_profile() || ua->mkii_clock != UA_MKII_CLOCK_NEW ||
	    !ua->host || !ua->host->mkii_live_inputs || !ua_mkii_panel_words_valid(rb) ||
	    !ua_mkii_parked(rb[2]) || ua_strips_mkii_monitor(ua) ||
	    UA_RB_HIZ_DETECT(rb[0], 0) || UA_RB_PREAMP_MICLINE(rb[0], ch) ||
	    UA_RB_ALTMON_SEL(rb[6]) || UA_RB_TALKBACK(rb[6]))
		return false;
	for (i = 0; i < 2; i++) {
		u32 gain = UA_RB_PREAMP_GAIN_DB(rb[3], i);

		if (UA_RB_PREAMP_LINK(rb[0], i) || ua_mkii_input_binding(ua->host, i) ||
		    gain < UA_PREAMP_GAIN_MIN_DB || gain > UA_PREAMP_GAIN_MAX_DB ||
		    ua->audio.preamp[i].custom || ua->audio.preamp[i].unison_owned)
			return false;
	}
	return true;
}

/* Ownership and direct routing can change without advancing the panel
 * generation. Recheck cached state at each wake and serviced sample.
 */
static bool ua_mkii_input_ready(struct ua_device *ua)
{
	struct ua_mkii_monitor_state *s = &ua->mkii_monitor;

	if (s->edit_input == (BIT(0) | BIT(1)))
		return ua_mkii_link_editable(ua);
	if (s->source_busy && s->edit_input)
		return ua_mkii_phantom_ready(ua, s->edit_input - 1);
	return (!s->edit_input || ua_mkii_edit_ready(ua, s->edit_input - 1)) &&
		(!s->source_busy || ua_mkii_panel_eligible(ua, UA_MKII_BENCH_INPUT));
}

static void ua_mkii_hp_reset(struct ua_mkii_monitor_state *s)
{
	s->hp_zero = false;
	s->hp_ceiling = 0;
}

static bool ua_mkii_desktop_eligible(struct ua_device *ua, enum ua_mkii_panel_scope scope)
{
	unsigned long flags;
	bool running;

	if (mkii_controls != 1 || ua->mkii_monitor.invalid || !ua->mkii_prepared ||
	    !ua->mixer_ready || !ua->mixer_rb_seen || READ_ONCE(ua->audio.dsp_service_count) < 5 ||
	    ua->mkii_pcm_open != (BIT(SNDRV_PCM_STREAM_CAPTURE) | BIT(SNDRV_PCM_STREAM_PLAYBACK)) ||
	    !ua_mkii_panel_eligible(ua, scope))
		return false;
	if (scope == UA_MKII_LINE &&
	    (!ua->mkii_test || !ua_mkii_duplex || !ua_mkii_layout_ready(ua, false, NULL) ||
	     !ua->audio.connected || ua->audio.sample_rate != 48000 || ua->audio.rate_acked != 48000 ||
	     ua->audio.clock_source != 0x0c || ua->audio.rate_index != 2))
		return false;
	spin_lock_irqsave(&ua->audio.timer_lock, flags);
	running = ua_mkii_running_locked(ua, 1, 0, ua->mkii_monitor.clock_changes);
	spin_unlock_irqrestore(&ua->audio.timer_lock, flags);
	return running;
}

/* The proc reader and the command path both hold ua->lock. A stale
 * observation must never authorize a raise, even before the next sample.
 */
u32 ua_mkii_hp_ceiling(struct ua_device *ua)
{
	lockdep_assert_held(&ua->lock);
	if (!ua_mkii_monitor_fresh(ua) || !ua_mkii_desktop_eligible(ua, UA_MKII_HEADPHONES) ||
	    !ua_mkii_hp_position(ua))
		return 0;
	return ua->mkii_monitor.hp_ceiling;
}

/* Learn a physical HP limit at fixed MON. Keep it through ordinary MON
 * changes, including muted nonzero and unmuted zero. No HP command or
 * calibration in those intermediate positions. Moving both controls
 * together cannot establish or retain a limit.
 */
static void ua_mkii_hp_observe(struct ua_device *ua)
{
	struct ua_mkii_monitor_state *s = &ua->mkii_monitor;
	const u32 *rb = ua->mixer_rb_data;
	u32 hp = UA_RB_HP1_VOLUME(rb[2]);
	bool position = ua_mkii_hp_position(ua);
	bool moved = hp != s->hp_last;

	if (!ua_mkii_desktop_eligible(ua, UA_MKII_HEADPHONES) || (s->hp_busy && !position)) {
		if (s->hp_busy)
			s->invalid = true;
		ua_mkii_hp_reset(s);
		return;
	}
	if (!ua_mkii_monitor_fresh(ua) ||
	    (moved && (!position || ((s->monitor ^ rb[2]) & UA_MKII_MON_FIELDS))))
		ua_mkii_hp_reset(s);
	if (!s->busy && s->hp_zero && moved &&
	    (hp < s->hp_ceiling || (UA_RB_HP_FOCUS_VALID(rb[0]) && UA_RB_HP_FOCUS_HP(rb[0]))))
		s->hp_ceiling = min_t(u32, hp, 148);
	if (position && !hp)
		s->hp_zero = true;
	s->hp_last = hp;
}

static void ua_mkii_line_reset(struct ua_mkii_monitor_state *s)
{
	s->line_ceiling[0] = s->line_ceiling[1] = 0;
}

/* Learn limits only at parked outputs. During playback a physical gain
 * change discards that input's limit until we park again. Verification
 * commits s->gain before clearing busy, so a software step never looks
 * like a knob turn.
 */
static void ua_mkii_line_observe(struct ua_device *ua)
{
	struct ua_mkii_monitor_state *s = &ua->mkii_monitor;
	bool parked = ua_mkii_line_parked(ua->mixer_rb_data[2]);
	unsigned int i;

	if (!ua_mkii_desktop_eligible(ua, UA_MKII_LINE)) {
		ua_mkii_line_reset(s);
		return;
	}
	if (!ua_mkii_monitor_fresh(ua))
		ua_mkii_line_reset(s);
	if (s->busy)
		return;
	if (parked && (!s->line_ceiling[0] || !s->line_ceiling[1]))
		s->changed = ua->mixer_rb_generation;
	for (i = 0; i < 2; i++) {
		u32 code = UA_RB_PREAMP_GAINC(ua->mixer_rb_data[3], i);

		if (!s->line_ceiling[i] || code != UA_RB_PREAMP_GAINC(s->gain, i))
			s->line_ceiling[i] = parked ? ua_preamp_gain_db_from_code(code) : 0;
	}
}

/* A lost qualification between polls revokes both bounds. Only the
 * observer can establish them again, and never during a transaction.
 */
static bool ua_mkii_line_ready(struct ua_device *ua)
{
	struct ua_mkii_monitor_state *s = &ua->mkii_monitor;

	if (!ua_mkii_monitor_fresh(ua) || !ua_mkii_desktop_eligible(ua, UA_MKII_LINE))
		ua_mkii_line_reset(s);
	return s->line_ceiling[0] && s->line_ceiling[1] &&
		ua_mkii_line_parked(ua->mixer_rb_data[2]);
}

/* Desktop-only proc row. Keep the attended bench format unchanged. */
bool ua_mkii_line_ceilings(struct ua_device *ua, u32 limits[2])
{
	struct ua_mkii_monitor_state *s = &ua->mkii_monitor;

	lockdep_assert_held(&ua->lock);
	if (mkii_controls != 1)
		return false;
	if (s->busy || !ua_mkii_line_ready(ua))
		limits[0] = limits[1] = 0;
	else
		memcpy(limits, s->line_ceiling, sizeof(s->line_ceiling));
	return true;
}

/* On the Twin MkII a physical MIC/LINE or PAD change can raise a bit
 * above the two GainC fields, spanning both the old and new setting.
 * Apply the same strict single-pulse rule to an explicit 48V change.
 * A pulse is optional and cannot itself confirm the new flag.
 */
static u32 ua_mkii_transition_bit(const struct ua_mkii_monitor_state *s)
{
	if (s->field_index != 0)
		return 0;
	if (s->field_mask == BIT(0) || s->field_mask == BIT(1) || s->field_mask == BIT(3))
		return BIT(12);
	if (s->field_mask == BIT(6) || s->field_mask == BIT(7) || s->field_mask == BIT(9))
		return BIT(13);
	return 0;
}

/* Keep the first rejection of a published desktop preamp relay change.
 * The waiter may wake after another sample has replaced the evidence.
 * A bad status has no new sample, so it records the last cached page.
 */
static void ua_mkii_preamp_failed(struct ua_device *ua, const char *reason, int error)
{
	struct ua_mkii_monitor_state *s = &ua->mkii_monitor;
	const u32 *rb = ua->mixer_rb_data;

	lockdep_assert_held(&ua->lock);
	if ((!s->source_busy && !s->edit_input) || s->published != s->attempted ||
	    !ua_mkii_transition_bit(s) || s->preamp_failure.reason)
		return;
	s->preamp_failure = (struct ua_mkii_preamp_failure) {
		.reason = reason, .error = error,
		.generation = ua->mixer_rb_generation, .seq_wr = ua->mixer_seq_wr,
		.input = ua_mkii_transition_bit(s) == BIT(12) ? 1 : 2,
		.pad = !!(s->field_mask & (BIT(1) | BIT(7))),
		.phantom = !!(s->field_mask & (BIT(3) | BIT(9))),
		.target = !!(s->target_flags & s->field_mask), .moved = s->moved,
		.xor0 = s->flags ^ rb[0], .xor2 = s->monitor ^ rb[2],
		.xor3 = s->gain ^ rb[3], .xor6 = s->alt ^ rb[6],
	};
}

/* Called under ua->lock on every serviced snapshot, even while the DSP
 * mailbox is busy or the requesting task is asleep. A transient panel
 * change must not disappear behind the next sample. After publication
 * allow only the old value followed by the exact target, never a reversal.
 */
void ua_mkii_monitor_readback(struct ua_device *ua, u64 sample_ns)
{
	struct ua_mkii_monitor_state *s = &ua->mkii_monitor;
	u32 *rb = ua->mixer_rb_data;
	const char *reason = NULL;
	u32 transition, gain;
	bool target, active;

	lockdep_assert_held(&ua->lock);
	if (!mkii_monitor_test && !mkii_controls)
		return;
	if (mkii_controls && !s->runtime_started && ua->audio.transport_running) {
		/* Pin the clock at the first serviced sample, not the
		 * first click. Never re-arm after a clock loss.
		 */
		s->runtime_started = true;
		s->clock_changes = ua->audio.clock_lock_changes;
		s->changed = ua->mixer_rb_generation;
	}
	/* A bad sample can disappear between two userspace polls. Expire
	 * earlier offers without learning a new unmute or restore level.
	 * A direct change checks its own DSP receipt while it owns the route.
	 */
	if (!sample_ns)
		reason = "status";
	else if (mkii_controls && !ua_mkii_panel_words_valid(rb))
		reason = "words";
	else if ((ua_mkii_desktop() && UA_RB_MON_VOLUME(rb[2]) > 192) ||
		 !ua_mkii_input_ready(ua) ||
		 (ua_mkii_desktop() && ua->audio.transport_running && !s->direct_busy &&
		  !s->source_busy && ua_strips_mkii_monitor(ua) < 0))
		reason = "eligibility";
	if (reason) {
		ua_mkii_preamp_failed(ua, reason, 0);
		ua_mkii_hp_reset(s);
		ua_mkii_line_reset(s);
		s->changed = ua->mixer_rb_generation + 1;
		s->sample_ns = 0;
		if (s->transport)
			s->invalid = true;
		return;
	}
	if (mkii_controls == 1) {
		ua_mkii_hp_observe(ua);
		ua_mkii_line_observe(ua);
	}
	if (mkii_controls && !ua_mkii_desktop() && ua->audio.transport_running) {
		u32 raw = UA_RB_MON_VOLUME(rb[2]);
		bool full = !UA_RB_MON_MUTE(rb[2]) && !UA_RB_MON_DIM(rb[2]) &&
			    !UA_RB_MON_MONO(rb[2]);

		/* Only an unmuted, effects-off observation can establish
		 * or raise the restore limit. Attenuation always lowers it.
		 */
		if (full && !raw)
			s->unmuted_at_zero = true;
		if (!s->unmuted_at_zero || raw > 148)
			s->resume_level = 0;
		else if (full || raw < s->resume_level)
			s->resume_level = raw;
	}
	if (!s->transport) {
		/* Invalidate even a delayed click after a knob moves away and
		 * back. Meter activity alone never expires the panel state.
		 */
		if (mkii_controls && !ua_mkii_fields_match(s, rb[0], rb[2], rb[3], rb[6], false)) {
			s->flags = rb[0];
			s->monitor = rb[2];
			s->gain = rb[3];
			s->alt = rb[6];
			s->changed = ua->mixer_rb_generation;
		}
		s->sample_ns = sample_ns;
		return;
	}
	if (!ua_mkii_monitor_fresh(ua) || rb[38] == U32_MAX || rb[39] == U32_MAX) {
		ua_mkii_preamp_failed(ua, "stale", 0);
		s->invalid = true;
	}
	/* Follow at most one pulse, even between waiter wakes. It can
	 * accompany either edge of the change, but cannot end before it
	 * or begin after it. Keep the raw page for failure diagnostics.
	 */
	transition = s->published > s->verified ? ua_mkii_transition_bit(s) : 0;
	active = rb[3] & transition;
	gain = rb[3] & ~transition;
	target = s->published > s->verified &&
		 ua_mkii_fields_match(s, rb[0], rb[2], gain, rb[6], true);
	if (!target && (s->moved || !ua_mkii_fields_match(s, rb[0], rb[2], gain, rb[6], false))) {
		ua_mkii_preamp_failed(ua, s->moved && !((rb[0] ^ s->flags) & s->field_mask) ?
				      "reversal" : "fields", 0);
		s->invalid = true;
	} else if ((active && !s->preamp_transition && s->moved) ||
		   (!active && s->preamp_transition && !target)) {
		ua_mkii_preamp_failed(ua, "transition", 0);
		s->invalid = true;
	}
	s->preamp_transition = active;
	if (target)
		s->moved = true;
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

static bool ua_mkii_matches(const struct ua_mkii_monitor_state *s,
			    const struct ua_mkii_observation *o, bool target)
{
	return o->seq == s->seq &&
		ua_mkii_fields_match(s, o->flags, o->monitor, o->gain, o->alt, target);
}

static bool ua_mkii_current_panel(struct ua_device *ua, u64 generation)
{
	return ua->mkii_monitor.runtime_started && generation &&
		generation >= ua->mkii_monitor.changed &&
		generation <= ua->mixer_rb_generation;
}

static int ua_mkii_monitor_sample(struct ua_device *ua,
				   struct ua_mkii_observation *obs,
				   enum ua_mkii_panel_scope scope)
{
	struct ua_mkii_monitor_state *s = &ua->mkii_monitor;
	const char *reason;
	unsigned long flags;
	int ret;

	if (!ua->host || !READ_ONCE(ua->audio.dsp_service_running) ||
	    !ua_mkii_monitor_fresh(ua) ||
	    (ua_mkii_desktop() && s->busy && !s->direct_busy && !s->source_busy &&
	     ua_strips_mkii_monitor(ua) < 0) ||
	    (scope == UA_MKII_LINE && !ua_mkii_line_ready(ua)))
		return -EIO;
	reason = ua_mkii_monitor_failure(ua, scope == UA_MKII_BENCH_INPUT && mkii_controls == 2, NULL);
	if (reason) {
		ua_mkii_preamp_failed(ua, reason, -EIO);
		return -EIO;
	}
	ret = ua_mkii_panel_snapshot(ua, obs, scope);
	/* A stop or stale sample during either SEQ read invalidates even
	 * the last acknowledgement. No PCI access inside the fence.
	 */
	if (!ua_mkii_hold_running(ua, &flags)) {
		ua_mkii_preamp_failed(ua, "fence", -EIO);
		return -EIO;
	}
	ua_mkii_release_running(ua, flags);
	return ret;
}

static void ua_mkii_monitor_begin(struct ua_device *ua)
{
	struct ua_mkii_monitor_state *s = &ua->mkii_monitor;
	unsigned long flags;

	spin_lock_irqsave(&ua->audio.timer_lock, flags);
	if (mkii_controls && (ua->audio.transport_gen != 1 || ua->audio.mkii_stops ||
			      ua->audio.clock_lock_changes != s->clock_changes)) {
		s->invalid = true;
		s->transport = 0;
	} else {
		s->transport = ua->audio.transport_gen;
		s->stops = ua->audio.mkii_stops;
		s->clock_changes = ua->audio.clock_lock_changes;
	}
	spin_unlock_irqrestore(&ua->audio.timer_lock, flags);
}

static void ua_mkii_monitor_baseline(struct ua_mkii_monitor_state *s,
				      const struct ua_mkii_observation *obs)
{
	s->flags = obs->flags;
	s->gain = obs->gain;
	s->alt = obs->alt;
	s->monitor = obs->monitor;
	s->seq = obs->seq;
}

/* One input (1 or 2), one explicit state and a short-lived deadline.
 * The old unaddressed command must never select an input implicitly.
 */
static int ua_mkii_direct_parse(const char *buf, size_t count,
				 unsigned int *input, bool *on, u64 *expires)
{
	if (count != 27 || memcmp(buf, "direct ", 7) ||
	    (buf[7] != '1' && buf[7] != '2') || buf[8] != ' ' ||
	    (buf[9] != '0' && buf[9] != '1') || buf[10] != ' ')
		return -EINVAL;
	*input = buf[7] - '1';
	*on = buf[9] == '1';
	return ua_mkii_parse_deadline(buf + 11, 16, expires);
}

/* Share the send-off admission window with preamp relays. A meter read
 * or Virtual SERVICE can hold the host briefly. Never wait with ua->lock
 * held. Callers still check the original deadline and panel generation
 * under ua->lock before publishing anything. */
static bool ua_mkii_lock_before_write(struct ua_device *ua, u64 expires, bool wait)
{
	unsigned int i;

	for (i = 0; !mutex_trylock(&ua->host->mutex); i++) {
		if (!wait || i == 20 || signal_pending(current) || !ua_mkii_monitor_current(expires))
			return false;
		msleep(1);
	}
	return true;
}

/* One analog fader at a time. Never re-open PCM, change the record
 * route or write a preamp/monitor register. The desktop can adjust
 * sends during playback. Its input signal is independent of host volume.
 * The older clients retain their original parked output checks.
 */
static int ua_mkii_direct_change(struct ua_device *ua, unsigned int input,
				 bool on, u64 expires, u64 generation)
{
	struct ua_mkii_monitor_state *s = &ua->mkii_monitor;
	struct ua_mkii_observation obs;
	unsigned long flags;
	unsigned int i;
	u32 gen[2];
	u64 epoch;
	int before, target, ret = -EAGAIN;

	if (input >= 2)
		return -EINVAL;
	if ((!mkii_monitor_test && !mkii_controls) || !ua->mkii_test || !ua_mkii_duplex ||
	    !ua->host || ua_mkii_panel_test || mkii_capture_once)
		return -EPERM;
	if (!ua_mkii_lock_before_write(ua, expires, !on && ua->host->mkii_live_direct))
		return ua->host->mkii_live_direct ? -ESTALE : -EBUSY;
	mutex_lock(&ua->lock);
	before = ua_strips_mkii_monitor(ua);
	/* Silencing a confirmed physical send needs no plug-in allocation
	 * or board query. Never write through an uncertain transaction.
	 * Both directions still require the complete duplex and DSP checks. */
	if (ua->host->mkii_virtual &&
	    (ua->host->mkii_failed || ua->host->xact_leaked || ua->host->fence[0] ||
	     ua->host->fence[1] || (on && !ua_mkii_insert_ready(ua, true, true))))
		goto out;
	if (s->busy || (mkii_monitor_test && s->attempted) || s->invalid || before < 0)
		goto out;
	/* A stale click has not submitted a ring command. Only these
	 * pre-submission refusals can report ESTALE to the local client.
	 */
	if (mkii_controls)
		ret = -ESTALE;
	if ((mkii_controls && !ua_mkii_current_panel(ua, generation)) ||
	    (on && ua_mkii_input_busy(ua->host, input, true)) ||
	    !!(before & BIT(input)) == on ||
	    !ua_mkii_monitor_current(expires))
		goto out;
	ret = -EAGAIN;
	target = before ^ BIT(input);
	ua_mkii_monitor_begin(ua);
	if (!s->transport)
		goto done;
	ret = ua_mkii_monitor_sample(ua, &obs, UA_MKII_MONITOR);
	if (ret) {
		if (mkii_controls && ret == -EPERM)
			ret = -ESTALE;
		goto done;
	}
	ret = mkii_controls ? -ESTALE : -EAGAIN;
	if (!ua_mkii_desktop() &&
	    ((obs.monitor & UA_MKII_MON_FIELDS) != BIT(16) ||
	     (mkii_controls == 1 && on && UA_RB_HP1_VOLUME(obs.monitor)) ||
	     UA_RB_MON_DIM(obs.monitor) || UA_RB_MON_MONO(obs.monitor)))
		goto done;
	ret = -EAGAIN;
	ua_mkii_monitor_baseline(s, &obs);
	epoch = ua->host->epoch;
	/* No position reads inside the PCM STOP fence. Keep the existing
	 * ring headroom on both DSPs. ua->lock excludes other producers.
	 */
	for (i = 0; i < 2; i++) {
		struct ua_dsp_ring *r = &ua->dsp[i].cmd;

		if (!ua->dsp[i].rings_allocated || !r->live || !r->capacity ||
		    ua_dsp_ring_update_pos(ua, r) || ua_dsp_ring_pending(r) ||
		    ua_dsp_ring_free_slots(r) < 4)
			goto done;
		gen[i] = r->gen;
	}
	if (!ua_mkii_hold_running(ua, &flags))
		goto done;
	if (signal_pending(current) || !ua_mkii_monitor_current(expires)) {
		ua_mkii_release_running(ua, flags);
		goto done;
	}
	s->busy = s->direct_busy = true;
	ua_mkii_hp_reset(s);
	ua_mkii_line_reset(s);
	ret = ua_strips_mkii_set_direct(ua, input, on);
	ua_mkii_release_running(ua, flags);
	mutex_unlock(&ua->lock);
	if (!ret)
		ret = ua_xact_wait_commands(ua, epoch, gen);
	mutex_lock(&ua->lock);
	if (!ret && (ua->host->epoch != epoch || ua->dsp[0].cmd.gen != gen[0] ||
		     ua->dsp[1].cmd.gen != gen[1] ||
		     ua_mkii_monitor_sample(ua, &obs, UA_MKII_MONITOR) ||
		     !ua_mkii_matches(s, &obs, false) || !ua_mkii_hold_running(ua, &flags)))
		ret = -EIO;
	s->busy = s->direct_busy = false;
	if (!ret) {
		if (!ua_mkii_monitor_current(expires)) {
			ret = -ETIMEDOUT;
		} else {
			if (ua_mkii_desktop())
				ua_mkii_monitor_baseline(s, &obs);
			s->direct_mask = target;
			s->changed = ua->mixer_rb_generation + 1;
			if (ua_strips_mkii_monitor(ua) != target)
				ret = -EIO;
		}
		ua_mkii_release_running(ua, flags);
	}
	if (ret) {
		s->direct_failed = s->invalid = true;
		if (ua->host->mkii_live_direct) {
			/* Both DSPs receive each side. A partial write can leave one
			 * side audible despite a zero cache. No subsequent insert
			 * retirement may send commands through these rings. */
			ua->host->mkii_failed = true;
			for (i = 0; i < 2; i++)
				ua_plugin_quarantine(ua, i, "unconfirmed physical monitor send", ret);
		}
		if (mkii_controls)
			ret = -EIO;
	}
done:
	s->transport = 0;
out:
	mutex_unlock(&ua->lock);
	mutex_unlock(&ua->host->mutex);
	return ret;
}

static int ua_mkii_direct_request(struct ua_device *ua, unsigned int input,
				  bool on, u64 expires)
{
	if (!mkii_monitor_test)
		return -EPERM;
	return ua_mkii_direct_change(ua, input, on, expires, 0);
}

/* Enter and leave with ua->lock held. Never sleep while holding it.
 * attempted > verified is a permanent interlock after any failure.
 * batch[0] always describes the one field observable on the panel.
 */
static int ua_mkii_monitor_change(struct ua_device *ua, const struct ua_mkii_setting *batch,
				   unsigned int count, u64 expires, enum ua_mkii_panel_scope scope)
{
	struct ua_mkii_monitor_state *s = &ua->mkii_monitor;
	struct ua_mkii_observation obs;
	unsigned int i, confirm = 0;
	unsigned long flags;
	u32 *target, transition;
	bool published;
	int ret;

	if (!s->verified || mkii_controls)
		ua_mkii_monitor_begin(ua);
	if (!s->transport || !ua_mkii_monitor_current(expires))
		return -ETIMEDOUT;
	ret = ua_mkii_monitor_sample(ua, &obs, scope);
	if (ret)
		return ret;
	if (!s->verified || mkii_controls)
		ua_mkii_monitor_baseline(s, &obs);
	if (!ua_mkii_matches(s, &obs, false) || obs.seq >= U32_MAX - 2 ||
	    obs.generation < s->generation)
		return -ESTALE;
	s->generation = obs.generation;
	s->target_flags = s->flags;
	s->target_monitor = s->monitor;
	s->target_gain = s->gain;
	switch (batch->index) {
	case 0: target = &s->target_flags; break;
	case 2: target = &s->target_monitor; break;
	case 3: target = &s->target_gain; break;
	default: return -EINVAL;
	}
	*target = (*target & ~batch->mask) | (batch->value & batch->mask);
	s->field_index = batch->index;
	s->field_mask = batch->mask;
	transition = ua_mkii_transition_bit(s);
	/* Don't adopt an in-progress physical switch as the baseline. */
	if (transition && (s->gain & (BIT(12) | BIT(13))))
		return -ESTALE;

	for (i = 0; i < 60; i++) {
		mutex_unlock(&ua->lock);
		msleep(20);
		mutex_lock(&ua->lock);
		if (signal_pending(current))
			return -EINTR;
		if (!ua_mkii_monitor_current(expires) || !ua_mkii_monitor_fresh(ua))
			return -ETIMEDOUT;
		/* Ownership can change without a new panel generation. The
		 * lock stays held from this check through publication.
		 */
		if (!ua_mkii_input_ready(ua))
			return -EIO;
		if (ua->mixer_rb_generation == s->generation)
			continue;
		ret = ua_mkii_monitor_sample(ua, &obs, scope);
		if (ret)
			return ret;
		if (obs.generation <= s->generation ||
		    !ua_mkii_matches(s, &obs, false))
			return -ESTALE;
		if (signal_pending(current))
			return -EINTR;
		if (!ua_mkii_monitor_current(expires) || !ua_mkii_monitor_fresh(ua))
			return -ETIMEDOUT;
		ret = ua_mkii_publish(ua, batch, count, expires, &published);
		if (published)
			s->published = s->attempted;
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
	 * then confirm the target. MIC/LINE and PAD readback can lag
	 * consumption. Allow an unchanged preamp status while waiting
	 * for the transition, without counting another confirmation.
	 */
	for (i = 0; i < 100; i++) {
		mutex_unlock(&ua->lock);
		msleep(20);
		mutex_lock(&ua->lock);
		if (!ua_mkii_monitor_current(expires))
			return -ETIMEDOUT;
		if (!ua_mkii_monitor_fresh(ua)) {
			ua_mkii_preamp_failed(ua, "stale", -ETIMEDOUT);
			return -ETIMEDOUT;
		}
		if (!ua_mkii_input_ready(ua)) {
			ua_mkii_preamp_failed(ua, "eligibility", -EIO);
			return -EIO;
		}
		if (ua->mixer_rb_generation == s->generation)
			continue;
		ret = ua_mkii_monitor_sample(ua, &obs, scope);
		if (ret == -EAGAIN && !confirm)
			continue;
		if (ret)
			return ret;
		if (obs.generation <= s->generation || obs.seq != s->seq)
			return -ESTALE;
		/* Do not count a target while the preamp is switching.
		 * Two newer, clear observations are still required.
		 */
		if (s->preamp_transition)
			confirm = 1;
		else if (ua_mkii_matches(s, &obs, true))
			confirm++;
		else if (!s->moved && ua_mkii_matches(s, &obs, false) &&
			 (!confirm || (transition && !((obs.gain ^ s->gain) & GENMASK(15, 12)))))
			confirm = 1;
		else
			return -EIO;
		s->generation = obs.generation;
		if (confirm == 3) {
			/* Commit verification in the same critical section as the
			 * final STOP check. A later STOP blocks the next step.
			 */
			if (!ua_mkii_hold_running(ua, &flags))
				return -EIO;
			ret = -ETIMEDOUT;
			if (s->moved && ua_mkii_monitor_current(expires)) {
				s->verified = s->attempted;
				ua_mkii_monitor_baseline(s, &obs);
				s->changed = obs.generation;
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
	const struct ua_mkii_monitor_change *change;
	struct ua_mkii_setting field;
	int ret;

	if (!mkii_monitor_test || !ua->mkii_test || !ua_mkii_duplex ||
	    ua_mkii_panel_test || mkii_capture_once || step >= ARRAY_SIZE(ua_mkii_steps))
		return -EPERM;
	mutex_lock(&ua->lock);
	if (s->busy || s->invalid || s->direct_mask ||
	    s->attempted != s->verified || step != s->verified) {
		mutex_unlock(&ua->lock);
		return -EALREADY;
	}
	s->busy = true;
	s->attempted = step + 1;
	change = &ua_mkii_steps[step];
	field.index = 2;
	field.mask = (change->before ^ change->after) & BIT(16) ? BIT(16) : 0xff;
	field.value = change->after & field.mask;
	if ((ua->mixer_rb_data[2] & UA_MKII_MON_FIELDS) != change->before)
		ret = -ESTALE;
	else
		ret = ua_mkii_monitor_change(ua, &field, 1, expires, UA_MKII_MONITOR);
	if (s->verified == ARRAY_SIZE(ua_mkii_steps))
		s->transport = 0;
	s->busy = false;
	mutex_unlock(&ua->lock);
	return ret;
}
