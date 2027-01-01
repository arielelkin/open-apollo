/* SPDX-License-Identifier: GPL-2.0-only */
/* Included by ua_core.c. Private ALSA CARD element for the isolated
 * 48 kHz duplex session. The client can select a control and an absolute
 * target, never a setting index, channel mask, address or DSP command.
 */
enum ua_mkii_control {
	UA_MKII_LEVEL = 1, UA_MKII_MUTE,
	UA_MKII_DIRECT1, UA_MKII_DIRECT2,
	UA_MKII_HP, UA_MKII_DIM, UA_MKII_MONO,
	UA_MKII_GAIN1, UA_MKII_GAIN2,
	/* 10 and 11 are retired. PAD is unavailable on LINE. */
	UA_MKII_HPF1 = 12, UA_MKII_HPF2,
	UA_MKII_PHASE1, UA_MKII_PHASE2,
	UA_MKII_MICLINE1 = 16, UA_MKII_MICLINE2,
	UA_MKII_MICPAD1, UA_MKII_MICPAD2, UA_MKII_LINK,
	UA_MKII_PHANTOM1 = 21, UA_MKII_PHANTOM2,
};

static bool ua_mkii_phantom_command(unsigned int id)
{
	return id == UA_MKII_PHANTOM1 || id == UA_MKII_PHANTOM2;
}

static unsigned int ua_mkii_input_channel(unsigned int id)
{
	/* LINK occupies a single ID, reversing the earlier pair parity. */
	if (ua_mkii_phantom_command(id))
		return id - UA_MKII_PHANTOM1;
	return (id - UA_MKII_GAIN1) % 2;
}

static bool ua_mkii_desktop_relay(unsigned int id)
{
	if (id == UA_MKII_MICPAD1 || id == UA_MKII_MICPAD2)
		return ua_mkii_relay_profile();
	return ua_mkii_desktop() && mkii_source_switch &&
		(id == UA_MKII_MICLINE1 || id == UA_MKII_MICLINE2);
}

static int ua_mkii_preamp_field(struct ua_device *ua, struct ua_mkii_setting *field,
				unsigned int ch, u32 param, u32 value)
{
	return ua_preamp_setting(ua, ch, param, value, &field->index,
				 &field->mask, &field->value);
}

/* Reuse the normal preamp encoder, including GainA/B/C in a single
 * mailbox sequence. Only GainC is reported back by the device.
 */
static int ua_mkii_preamp_batch(struct ua_device *ua, unsigned int id, u32 value,
				struct ua_mkii_setting *batch)
{
	unsigned int ch = ua_mkii_input_channel(id);
	const u32 *rb = ua->mixer_rb_data;
	u32 param, ab, c;
	int gain;

	if (ua->audio.preamp[ch].custom || ua->audio.preamp[ch].unison_owned)
		return -EBUSY;
	/* No mailbox operation has been published. A newly claimed input
	 * invalidates these clicks, just like a physical relay transition. */
	if (id == UA_MKII_LINK && (ua_mkii_input_busy(ua->host, 0, false) ||
				   ua_mkii_input_busy(ua->host, 1, false)))
		return -ESTALE;
	/* A physical source or PAD operation can start before its switch
	 * changes. Do not stage an edit against the outgoing source.
	 */
	if (rb[3] & (BIT(12) | BIT(13)))
		return -ESTALE;
	if (ua_mkii_phantom_command(id)) {
		if (!ua_mkii_phantom_ready(ua, ch))
			return -ESTALE;
	} else if (ua_mkii_desktop() && id == UA_MKII_LINK) {
		if (!mkii_preamp_edits || !ua_mkii_link_editable(ua))
			return -EPERM;
	} else if (ua_mkii_desktop() && !ua_mkii_desktop_relay(id)) {
		if ((id > UA_MKII_PHASE2 && id != UA_MKII_MICPAD1 && id != UA_MKII_MICPAD2) ||
		    !ua_mkii_edit_ready(ua, ch))
			return -EPERM;
		/* Module permissions and the operation are fixed for this request.
		 * edit_ready rechecks the source and live guards through readback.
		 */
		if (!UA_RB_PREAMP_MICLINE(rb[0], ch) && !mkii_mic_controls &&
		    !(mkii_preamp_edits && id <= UA_MKII_PHASE2) &&
		    !(mkii_mic_gain && (id == UA_MKII_GAIN1 || id == UA_MKII_GAIN2)))
			return -EPERM;
	} else if (id >= UA_MKII_MICLINE1) {
		/* Older profiles require a LINE peer. The combined profile
		 * checks both unlinked preamps through acknowledgement.
		 */
		if (id == UA_MKII_LINK) {
			if (!ua_mkii_link_matched(rb))
				return -EPERM;
		} else if (UA_RB_PREAMP_LINK(rb[0], 0) ||
			   (!ua_mkii_relay_profile() && !UA_RB_PREAMP_MICLINE(rb[0], ch ^ 1))) {
			return -EPERM;
		}
	}
	switch (id) {
	case UA_MKII_GAIN1:
	case UA_MKII_GAIN2:
		gain = ua_preamp_gain_db_from_code(UA_RB_PREAMP_GAINC(rb[3], ch));
		if (value < UA_PREAMP_GAIN_MIN_DB || value > UA_PREAMP_GAIN_MAX_DB)
			return -ERANGE;
		if (!ua_mkii_desktop() &&
		    (gain < UA_PREAMP_GAIN_MIN_DB || gain > 47 || value > 47 ||
		     (mkii_controls == 1 && value > ua->mkii_monitor.line_ceiling[ch]) ||
		     abs((int)value - gain) != 1))
			return -ERANGE;
		ab = ua_preamp_gain_ab(value);
		c = ua_preamp_gain_c(value);
		if (ua_mkii_preamp_field(ua, batch, ch, UA_PREAMP_PARAM_GAIN_C, c) ||
		    ua_mkii_preamp_field(ua, batch + 1, ch, UA_PREAMP_PARAM_GAIN_A, ab) ||
		    ua_mkii_preamp_field(ua, batch + 2, ch, UA_PREAMP_PARAM_GAIN_B, ab))
			return -EINVAL;
		return 3;
	case UA_MKII_HPF1:
	case UA_MKII_HPF2:
		param = UA_PREAMP_PARAM_LOWCUT;
		break;
	case UA_MKII_PHASE1:
	case UA_MKII_PHASE2:
		param = UA_PREAMP_PARAM_PHASE;
		break;
	case UA_MKII_MICLINE1:
	case UA_MKII_MICLINE2:
		param = UA_PREAMP_PARAM_MIC_LINE;
		break;
	case UA_MKII_MICPAD1:
	case UA_MKII_MICPAD2:
		if (UA_RB_PREAMP_MICLINE(rb[0], ch))
			return -EPERM;
		param = UA_PREAMP_PARAM_PAD;
		break;
	case UA_MKII_LINK:
		param = UA_PREAMP_PARAM_LINK;
		break;
	case UA_MKII_PHANTOM1:
	case UA_MKII_PHANTOM2:
		param = UA_PREAMP_PARAM_48V;
		break;
	default:
		return -EINVAL;
	}
	if (value > 1 || ua_mkii_preamp_field(ua, batch, ch, param, value))
		return -EINVAL;
	return 1;
}

/* At muted minimum the bench can still exercise both bits together.
 * The desktop can clear either bit there to recover from panel changes.
 * Elsewhere, removing an effect can restore the full monitor level.
 */
static bool ua_mkii_effect_allowed(const struct ua_mkii_monitor_state *s,
				   u32 mon, unsigned int id, bool on)
{
	u32 raw = UA_RB_MON_VOLUME(mon);
	bool dim = UA_RB_MON_DIM(mon), mono = UA_RB_MON_MONO(mon);

	if (!raw)
		return UA_RB_MON_MUTE(mon) && (mkii_controls == 2 || !on);
	if (!s->unmuted_at_zero || raw > 136 || raw > s->resume_level)
		return false;
	if (on)
		return !UA_RB_MON_MUTE(mon) && !dim && !mono;
	return id == UA_MKII_DIM ? dim && !mono : mono && !dim;
}

/* Retain the original qualification and limited client policies. */
static int ua_mkii_limited_control(struct ua_device *ua, unsigned int id, u32 value, int direct)
{
	u32 mon = ua->mixer_rb_data[2];
	u32 raw = UA_RB_MON_VOLUME(mon);
	bool attenuate = (id == UA_MKII_MUTE && value == 1) ||
			 (id == UA_MKII_LEVEL && value < raw);

	/* A physical turn past the software ceiling must never prevent
	 * attenuation to the permitted range or an explicit mute.
	 */
	if (raw > 148 && !attenuate)
		return -EPERM;
	if (id == UA_MKII_DIM || id == UA_MKII_MONO) {
		if (direct || !ua_mkii_effect_allowed(&ua->mkii_monitor, mon, id, value))
			return -EPERM;
	} else if (id >= UA_MKII_GAIN1) {
		if ((mkii_controls != 2 && id > UA_MKII_PHASE2) ||
		    direct || (mon & UA_MKII_MON_FIELDS) != BIT(16))
			return -EPERM;
	} else if (!attenuate && (UA_RB_MON_DIM(mon) || UA_RB_MON_MONO(mon))) {
		return -EPERM;
	}
	if (mkii_controls == 1 && UA_RB_MON_MUTE(mon) &&
	    ((id == UA_MKII_LEVEL && value > raw) ||
	     (id == UA_MKII_MUTE && !value && raw > ua->mkii_monitor.resume_level)))
		return -EPERM;

	if (id == UA_MKII_LEVEL && value > raw + 12)
		return -ERANGE;
	if (id == UA_MKII_HP) {
		u32 hp = UA_RB_HP1_VOLUME(mon);

		if (value > hp + 12 ||
		    (value > hp && (mkii_controls == 2 ? hp != 0 : value > ua_mkii_hp_ceiling(ua))))
			return -ERANGE;
	}
	return 0;
}

/* Return the number of fields to stage, or an error. The first is
 * always the readback field that confirms the request.
 */
static int ua_mkii_control_batch(struct ua_device *ua, unsigned int id, u32 value,
				 struct ua_mkii_setting *batch)
{
	int direct = ua_strips_mkii_monitor(ua);
	u32 param, raw = value;
	unsigned int ch = 0;
	int ret;

	if (direct < 0 || UA_RB_MON_VOLUME(ua->mixer_rb_data[2]) > 192)
		return -EPERM;
	if (!ua_mkii_desktop()) {
		ret = ua_mkii_limited_control(ua, id, value, direct);
		if (ret)
			return ret;
	}

	switch (id) {
	case UA_MKII_LEVEL:
	case UA_MKII_HP:
		param = id == UA_MKII_LEVEL ? UA_MON_PARAM_LEVEL : UA_MON_PARAM_HP1_VOL;
		ch = 1;
		break;
	case UA_MKII_DIM:
		if (value > 1)
			return -EINVAL;
		param = UA_MON_PARAM_DIM;
		break;
	case UA_MKII_MUTE:
	case UA_MKII_MONO:
		if (value > 1)
			return -EINVAL;
		param = UA_MON_PARAM_MUTE;
		raw = id == UA_MKII_MUTE ? UA_MON_MUTE_ON : UA_MON_MONO;
		break;
	default:
		return ua_mkii_preamp_batch(ua, id, value, batch);
	}

	ret = ua_monitor_setting(ua, ch, param, raw, &batch->index, &batch->mask, &batch->value);
	if (ret <= 0 || batch->index != 2)
		return ret < 0 ? ret : -EINVAL;
	if (param == UA_MON_PARAM_MUTE) {
		/* Encode the selected bit as on even for a clear, so its
		 * position supplies the mask without touching the other bit.
		 */
		batch->mask = batch->value;
		if (!value)
			batch->value = 0;
	}
	return 1;
}

/* ALSA integer64 tuple: operation, target, observed generation, absolute
 * CLOCK_BOOTTIME deadline (ns). Reject before narrowing any field.
 */
static int ua_mkii_control_request(struct ua_device *ua, const s64 *request)
{
	struct ua_mkii_monitor_state *s = &ua->mkii_monitor;
	struct ua_mkii_setting batch[3];
	enum ua_mkii_panel_scope scope = UA_MKII_MONITOR;
	unsigned int id, value;
	u64 generation, expires;
	bool source, phantom, locked;
	int ret, binding = 0;

	if (!mkii_controls || mkii_controls > 3 || mkii_monitor_test || ua_mkii_panel_test ||
	    !ua->mkii_test || !ua_mkii_duplex || mkii_capture_once || atomic_read(&ua->shutdown))
		return -EPERM;
	if (request[0] < UA_MKII_LEVEL || request[0] > UA_MKII_PHANTOM2 ||
	    (request[0] > UA_MKII_GAIN2 && request[0] < UA_MKII_HPF1) ||
	    request[1] < 0 || request[1] > (ua_mkii_desktop() ? 192 : 148) ||
	    request[2] <= 0 || request[3] <= 0)
		return -EINVAL;
	id = request[0];
	value = request[1];
	generation = request[2];
	expires = request[3];
	if (id == UA_MKII_DIRECT1 || id == UA_MKII_DIRECT2) {
		if (mkii_desktop_insert && (!ua->host || !ua->host->mkii_live_direct))
			return -EPERM;
		if (value > 1)
			return -EINVAL;
		return ua_mkii_direct_change(ua, id - UA_MKII_DIRECT1, value, expires, generation);
	}
	source = id == UA_MKII_MICLINE1 || id == UA_MKII_MICLINE2;
	phantom = ua_mkii_phantom_command(id);
	if (phantom && (!ua_mkii_phantom_profile() || !ua->host || !ua->host->mkii_live_inputs))
		return -EPERM;
	locked = ua_mkii_relay_profile() && (ua_mkii_desktop_relay(id) || phantom) &&
		 ua->host && ua->host->mkii_live_inputs;
	if (locked && !ua_mkii_lock_before_write(ua, expires, true))
		return -ESTALE;
	mutex_lock(&ua->lock);
	ret = -ESTALE;
	if (s->busy || s->invalid || s->attempted != s->verified || s->attempted == U32_MAX) {
		ret = -EIO;
		goto out;
	}
	if (!ua_mkii_current_panel(ua, generation) || !ua_mkii_monitor_current(expires))
		goto out;
	/* The combined profile qualifies relays only on native startup.
	 * After idle conversion, independent strip and output edits remain usable.
	 */
	if (ua_mkii_relay_profile() && id >= UA_MKII_MICLINE1 && id <= UA_MKII_MICPAD2 &&
	    ua->mkii_clock != UA_MKII_CLOCK_NEW) {
		ret = -EPERM;
		goto out;
	}
	if (ua_mkii_desktop())
		scope = ua_mkii_desktop_relay(id) ? UA_MKII_BENCH_INPUT : UA_MKII_MONITOR;
	else if (id == UA_MKII_HP)
		scope = UA_MKII_HEADPHONES;
	else if (id >= UA_MKII_MICLINE1)
		scope = UA_MKII_BENCH_INPUT;
	else if (id >= UA_MKII_GAIN1 && mkii_controls == 1)
		scope = UA_MKII_LINE;
	else if (mkii_controls == 2 && (id == UA_MKII_GAIN1 || id == UA_MKII_GAIN2) &&
		 !UA_RB_PREAMP_MICLINE(ua->mixer_rb_data[0], id - UA_MKII_GAIN1))
		/* Gain on an existing MIC needs the bench snapshot, which
		 * requires an unlinked LINE on the other channel. The exact
		 * source bits are verified throughout the transaction.
		 */
		scope = UA_MKII_BENCH_INPUT;
	if (scope == UA_MKII_LINE ? !ua_mkii_line_ready(ua) : !ua_mkii_panel_allowed(ua, scope))
		goto out;
	if (phantom && !ua_mkii_insert_ready(ua, true, true))
		goto out;
	if (source && ua_mkii_input_busy(ua->host, ua_mkii_input_channel(id), false)) {
		unsigned int ch = ua_mkii_input_channel(id);

		/* Preserve only a confirmed route on this exact preamp. No
		 * START, edit or replacement can run through the relay wait. */
		if (!locked)
			goto out;
		binding = ua_mkii_input_binding(ua->host, ch);
		if (binding <= 0 || binding != ua_mkii_input_source(ua, ch, false) ||
		    !ua_mkii_insert_ready(ua, true, true))
			goto out;
	}
	ret = ua_mkii_control_batch(ua, id, value, batch);
	if (ret < 0)
		goto out;
	if ((ua->mixer_rb_data[batch->index] & batch->mask) == batch->value) {
		ret = -EALREADY;
		goto out;
	}
	s->busy = true;
	s->hp_busy = scope == UA_MKII_HEADPHONES;
	s->source_busy = phantom || (ua_mkii_desktop() && scope == UA_MKII_BENCH_INPUT);
	/* Hold both routes against structural edits, but only the addressed
	 * MIC can change state. OFF must also verify from an ON baseline. */
	if (phantom)
		s->edit_input = BIT(ua_mkii_input_channel(id));
	if (locked) {
		/* No input command was in flight at admission. source_busy
		 * now keeps the physical route stable under ua->lock. Leave
		 * unrelated Virtual SERVICE calls free to meet their deadlines
		 * while waiting for the preamp to settle. */
		mutex_unlock(&ua->host->mutex);
		locked = false;
	}
	if (ua_mkii_desktop() && !s->source_busy && id >= UA_MKII_GAIN1)
		s->edit_input = id == UA_MKII_LINK ? (BIT(0) | BIT(1)) :
				BIT(ua_mkii_input_channel(id));
	s->attempted++;
	ret = ua_mkii_monitor_change(ua, batch, ret, expires, scope);
	if (!ret && binding) {
		unsigned int ch = ua_mkii_input_channel(id);
		int after = UA_RB_PREAMP_MICLINE(ua->mixer_rb_data[0], ch) ? 2 : 1;

		ret = ua_mkii_rebind_input(ua->host, ch, binding, after);
	}
	if (ret)
		ua_mkii_preamp_failed(ua, "waiter", ret);
	s->edit_input = 0;
	s->busy = s->hp_busy = s->source_busy = false;
	s->transport = 0;
	if (ret) {
		ua_mkii_hp_reset(s);
		ua_mkii_line_reset(s);
	}
	if (ret && s->published == s->attempted) {
		s->invalid = true;
		ret = -EIO;
	} else if (ret) {
		/* No publication. ua_mkii_publish undoes any private staging.
		 * Only the in-flight comparison may have invalidated this
		 * request. Require a later observation before another click.
		 * Do not re-arm across a stop, clock change or shutdown.
		 */
		unsigned long flags;

		spin_lock_irqsave(&ua->audio.timer_lock, flags);
		s->invalid = atomic_read(&ua->shutdown) || !ua->audio.transport_running ||
			ua->audio.transport_gen != 1 || ua->audio.mkii_stops ||
			ua->audio.clock_lock_changes != s->clock_changes;
		spin_unlock_irqrestore(&ua->audio.timer_lock, flags);
		s->attempted = s->verified;
		s->moved = false;
		s->changed = ua->mixer_rb_generation + 1;
		ret = s->invalid ? -EIO : -ESTALE;
	}
out:
	mutex_unlock(&ua->lock);
	if (locked)
		mutex_unlock(&ua->host->mutex);
	return ret;
}
