/* SPDX-License-Identifier: GPL-2.0-only */
/* Host stand-ins. Exercise the driver's own guard, mailbox and state machine. */
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <errno.h>
#include <string.h>
typedef uint32_t u32;
typedef uint64_t u64;
#define U32_MAX UINT32_MAX
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define NSEC_PER_SEC 1000000000ULL
#define NSEC_PER_MSEC 1000000ULL
#define signal_pending(task) cancelled
#define BIT(n) (1u << (n))
#define BIT_ULL(n) (1ULL << (n))
#define READ_ONCE(v) (v)
#define atomic_read(p) (*(p))
#define mutex_lock(p) assert(++*(p) == 1)
#define mutex_trylock(p) (!*(p) && ++*(p) == 1)
#define mutex_unlock(p) assert(--*(p) == 0)
#define lockdep_assert_held(p) assert(*(p))
#define spin_lock_irqsave(p, f) do { assert(++*(p) == 1); (f) = 42; } while (0)
#define spin_unlock_irqrestore(p, f) assert((f) == 42 && --*(p) == 0)
#define up_read(p) assert(--*(p) == 0)
#define dev_dbg(...) ((void)0)
#define dev_warn(...) ((void)0)
#define jiffies 0ul
#define msecs_to_jiffies(n) (n)
#define time_after_eq(a, b) ((a) >= (b))
#define UA_MIXER_BATCH_COUNT 38
#define UA_REG_MIXER_SEQ_WR 0
#define UA_REG_MIXER_SEQ_RD 1
#define UA_DIR_PLAY 1
#define UA_DIR_REC 0
#define SNDRV_PCM_STREAM_CAPTURE 1
#define SNDRV_PCM_STREAM_PLAYBACK 0
/* definitions */

struct ua_audio {
	bool transport_running, ax_fault_latch, dsp_service_running;
	bool mkii_staging, mkii_play_stopped, irq_dead, period_timer_running;
	unsigned int dsp_service_count, transport_gen, running_subs, irq_subs;
	unsigned int mkii_stops, clock_lock_changes;
	bool clock_locked, clock_lock_valid;
	int timer_lock, dma_sem;
};

struct ua_dsp_ring { bool live; u32 capacity, gen, pending; };
static struct { int mutex; u64 epoch; } host;
struct ua_device {
	typeof(host) *host;
	struct { struct ua_dsp_ring cmd; bool rings_allocated; } dsp[2];
	struct ua_mkii_monitor_state mkii_monitor;
	struct ua_audio audio;
	u32 mixer_rb_data[40], mixer_seq_wr, mixer_mask[38], mixer_val[38];
	u64 mixer_zero_pending, mixer_rb_generation;
	bool mkii_test, mkii_prepared, mkii_capture_used, mixer_ready;
	bool mixer_rb_seen, mixer_dirty, mkii_panel_used, mkii_panel_published;
	unsigned int mkii_pcm_open;
	int lock, shutdown;
};

static struct ua_device unit;
static bool mkii_monitor_test, ua_mkii_panel_test, mkii_capture_once, ua_mkii_duplex;
static bool mixer_mailbox, ready, collision, blocked, cancelled;
static u64 now;
static u32 posted[2], wr, rd;
static int ticks, writes;
static enum fault {
	OK, FROZEN, KNOB, HP, EARLY_STOP, REOPEN, EXPIRED_READ,
	XRUN, CANCEL, CANCEL_AT_FLUSH, STALE_AT_FLUSH, BLIP, SERVICE_STOP,
	CLOCK_RELOCK, TIMER_STOP, NO_ACK,
	DROP_WRITE, WRONG_GAIN, WRONG_MUTE, COLLATERAL, NO_ZERO, LATE_STOP,
	EXPIRED_ACK, FROZEN_ACK, UNEXPECTED_SEQ, STOP_AT_FINAL_READ, REENTRANT,
} fault;

static u64 ktime_get_boottime_ns(void) { return now; }
static bool down_read_trylock(int *lock)
{
	if (blocked)
		return false;
	assert(++*lock == 1);
	return true;
}

static bool ua_mkii_pcm_ready(struct ua_device *u) { return ready && u->host; }
static bool ua_strips_live(struct ua_device *u) { return ready && u->host; }
static bool ua_mkii_link_ready(struct ua_device *u) { return u->host; }
static bool ua_instances_analog_conflict(struct ua_device *u, unsigned int i, u32 mask)
{
	assert(u->lock && i == 2 && (mask == 0xff || mask == BIT(16)));
	return collision;
}

static u32 ua_read(struct ua_device *u, u32 reg)
{
	assert(u->lock && !u->audio.timer_lock);
	if (reg == UA_REG_MIXER_SEQ_WR)
		return wr;
	assert(reg == UA_REG_MIXER_SEQ_RD);
	if (fault == STOP_AT_FINAL_READ && writes == 6 && ticks == 5)
		u->audio.mkii_stops++;
	if (fault == EXPIRED_ACK && writes == 6 && ticks == 5)
		now += 15 * NSEC_PER_MSEC;
	if (u->mixer_mask[2]) {
		if (fault == EXPIRED_READ)
			now += 15 * NSEC_PER_MSEC;
		if (fault == EARLY_STOP)
			u->audio.running_subs = 1;
		if (fault == XRUN)
			u->audio.mkii_stops++;
		if (fault == SERVICE_STOP)
			u->audio.dsp_service_running = false;
		if (fault == CLOCK_RELOCK)
			u->audio.clock_lock_changes += 2;
		if (fault == TIMER_STOP)
			u->audio.period_timer_running = false;
		if (fault == CANCEL_AT_FLUSH)
			cancelled = true;
		if (fault == STALE_AT_FLUSH)
			now += 201 * NSEC_PER_MSEC;
	}
	return rd;
}

static u32 ua_mixer_setting_reg(int i)
{
	assert(i == 2);
	return 116;
}

static void ua_write(struct ua_device *u, u32 reg, u32 value)
{
	assert(u->lock && !u->shutdown);
	assert(!!u->audio.timer_lock == (u->mixer_zero_pending == 0));
	assert(u->audio.timer_lock == u->audio.dma_sem);
	assert(reg == (writes % 3 == 0 ? 116u : writes % 3 == 1 ? 120u : UA_REG_MIXER_SEQ_WR));
	writes++;
	if (reg == UA_REG_MIXER_SEQ_WR) {
		assert(value == wr + 1);
		wr = value;
	} else {
		posted[(reg - 116) / 4] = value;
	}
}
static void msleep(int ms);
static int sends;
static int ua_dsp_ring_update_pos(struct ua_device *u, struct ua_dsp_ring *r)
{ assert(u->lock && !u->audio.timer_lock && r->live); return 0; }
static unsigned int ua_dsp_ring_pending(struct ua_dsp_ring *r) { return r->pending; }
static unsigned int ua_dsp_ring_free_slots(struct ua_dsp_ring *r) { return r->capacity - 1; }
static u32 routed;
static int ua_strips_mkii_monitor(struct ua_device *u)
{
	assert(u->lock);
	if (u->mkii_monitor.transport)
		assert(u->audio.timer_lock);
	return u->mkii_monitor.direct_mask == routed ? (int)routed : -ENODATA;
}
static int ua_strips_mkii_set_direct(struct ua_device *u, unsigned int input, bool on)
{
	assert(input < 2 && on != !!(routed & BIT(input)) && u->mkii_monitor.direct_busy);
	routed ^= BIT(input);
	assert(u->lock && host.mutex && u->audio.timer_lock && u->audio.dma_sem);
	sends++;
	return fault == DROP_WRITE ? -EIO : 0;
}
static int ua_xact_wait_commands(struct ua_device *u, u64 epoch, u32 gen[2]);
/* implementation */

static int ua_xact_wait_commands(struct ua_device *u, u64 epoch, u32 gen[2])
{
	assert(!u->lock && host.mutex && !u->audio.timer_lock && !u->audio.dma_sem);
	assert(u->mkii_monitor.direct_busy && host.epoch == epoch && gen[0] == 5 && gen[1] == 6);
	assert(ua_mkii_monitor_request(u, 0, now + NSEC_PER_SEC));
	if (fault == BLIP) {
		mutex_lock(&u->lock);
		u->mixer_rb_data[2]++;
		ua_mkii_monitor_readback(u, now);
		u->mixer_rb_data[2]--;
		mutex_unlock(&u->lock);
	}
	if (fault == XRUN)
		u->audio.mkii_stops++;
	if (fault == REOPEN)
		u->dsp[1].cmd.gen++;
	if (fault == EXPIRED_ACK)
		now += 2*NSEC_PER_SEC;
	return fault == NO_ACK ? -ETIMEDOUT : 0;
}

static void msleep(int ms)
{
	struct ua_device *u = &unit;
	struct ua_mkii_monitor_state *s = &u->mkii_monitor;
	u32 *rb = &u->mixer_rb_data[2];
	u32 mask, value;
	assert(ms == 20 && !u->lock && !u->audio.timer_lock && !u->audio.dma_sem);
	assert(s->busy && s->attempted > s->verified);
	now += 20000000;
	ticks++;
	if (fault == REENTRANT)
		assert(ua_mkii_monitor_request(u, 1, now + NSEC_PER_SEC) == -EALREADY);
	if (fault == FROZEN || (fault == FROZEN_ACK && writes))
		return;
	u->mixer_rb_generation++;
	if (ticks == 1) {
		if (fault == KNOB)
			(*rb)--;
		if (fault == HP)
			*rb ^= BIT(9);
		if (fault == REOPEN)
			u->audio.transport_gen++;
		if (fault == CANCEL)
			cancelled = true;
	}
	mutex_lock(&u->lock);
	if (fault == BLIP && ticks == 1) {
		u->mixer_rb_data[6] ^= BIT(4);
		ua_mkii_monitor_readback(u, now);
		u->mixer_rb_data[6] ^= BIT(4);
		u->mixer_rb_generation++;
	}
	ua_mkii_monitor_readback(u, now);
	mutex_unlock(&u->lock);
	if (wr == rd || fault == NO_ACK)
		return;
	rd = wr;
	mask = (posted[0] >> 16) | (posted[1] & 0xffff0000);
	value = (posted[0] & 0xffff) | (posted[1] << 16);
	if (u->mixer_zero_pending) {
		const struct ua_mkii_monitor_change *c = &ua_mkii_steps[s->verified];
		assert(mask == ((s->verified == 0 || s->verified == 3) ? 0xff : BIT(16)));
		assert((*rb & UA_MKII_MON_FIELDS) == c->before);
		if (fault != DROP_WRITE)
			*rb = (*rb & ~mask) | (value & mask);
		if (fault == WRONG_GAIN)
			*rb ^= 1;
		if (fault == WRONG_MUTE)
			*rb ^= BIT(16);
		if (fault == COLLATERAL)
			u->mixer_rb_data[3]++;
		if (fault == LATE_STOP)
			u->audio.mkii_play_stopped = true;
		if (fault != NO_ZERO) {
			mutex_lock(&u->lock);
			ua_mixer_flush_settings(u);
			mutex_unlock(&u->lock);
		}
	} else {
		assert(!mask && !value);
		if (fault == UNEXPECTED_SEQ)
			rd = wr = ++u->mixer_seq_wr;
	}
}

static void init(void)
{
	unit = (struct ua_device) {
		.mkii_test = true, .host = &host, .mixer_rb_seen = true, .mixer_ready = true,
		.dsp = { { {true, 16, 5, 0}, true }, { {true, 16, 6, 0}, true } },
		.mkii_prepared = true, .mkii_pcm_open = 3,
		.audio = { .dsp_service_count = 6, .dsp_service_running = true,
			.transport_running = true, .running_subs = 3, .transport_gen = 7,
			.period_timer_running = true, .clock_locked = true, .clock_lock_valid = true },
		.mixer_rb_generation = 1, .mixer_seq_wr = 10,
		.mkii_monitor = { .sample_ns = 1 },
		.mixer_rb_data = { 65 | BIT(27), 0, (118 << 8) | 148, 30 | (31 << 6) },
	};
	mkii_monitor_test = ua_mkii_duplex = ready = true;
	ua_mkii_panel_test = mkii_capture_once = collision = blocked = false;
	mixer_mailbox = false; /* Cannot turn the clearing pass off in QA. */
	ticks = writes = sends = 0;
	routed = 0;
	now = 1;
	cancelled = false;
	wr = rd = 10;
	fault = OK;
}

static int request(unsigned int step)
{
	/* Tick 1 publishes at 20 ms, tick 5 verifies at 100 ms. Expire
	 * during either final read with a still-fresh 15 ms sample.
	 */
	u64 ttl = fault == EXPIRED_READ ? 30*NSEC_PER_MSEC :
		  fault == EXPIRED_ACK ? 110*NSEC_PER_MSEC : 4*NSEC_PER_SEC;
	int ret = ua_mkii_monitor_request(&unit, step, now + ttl);
	assert(!unit.mkii_monitor.busy && !unit.lock && !unit.audio.dma_sem && !unit.audio.timer_lock);
	return ret;
}

int main(void)
{
	struct ua_mkii_monitor_state *s = &unit.mkii_monitor;
	unsigned int i;
	u64 deadline;
	assert(!ua_mkii_monitor_parse("level 136 0000000000abc123", 26, &i, &deadline));
	assert(i == 0 && deadline == 0xabc123);
	assert(!ua_mkii_monitor_parse("mute 1 0000000000abc123", 23, &i, &deadline) && i == 1);
	assert(!ua_mkii_monitor_parse("mute 0 0000000000abc123", 23, &i, &deadline) && i == 2);
	assert(!ua_mkii_monitor_parse("level 148 0000000000abc123", 26, &i, &deadline) && i == 3);
	assert(ua_mkii_monitor_parse("level 149 0000000000abc123", 26, &i, &deadline));
	assert(ua_mkii_monitor_parse("mute 1 0000000000abc123\n", 24, &i, &deadline));
	assert(ua_mkii_monitor_parse("mute 1 0000000000abc12A", 23, &i, &deadline));
	assert(ua_mkii_monitor_parse("mute 1", 6, &i, &deadline));

	bool on;
	unsigned int parsed;
	assert(!ua_mkii_direct_parse("direct 1 1 0000000000abc123", 27, &i, &on, &deadline));
	assert(i == 0 && on && deadline == 0xabc123);
	assert(!ua_mkii_direct_parse("direct 2 0 0000000000abc123", 27, &i, &on, &deadline));
	assert(i == 1 && !on && deadline == 0xabc123);
	const char *bad[] = {
		"direct 1 0000000000abc123", "direct 0 1 0000000000abc123",
		"direct 3 0 0000000000abc123", "direct 1 2 0000000000abc123",
		"direct 2 1 0000000000abc12A", "direct 2 1 0000000000abc123\n",
	};
	for (i = 0; i < ARRAY_SIZE(bad); i++)
		assert(ua_mkii_direct_parse(bad[i], strlen(bad[i]), &parsed, &on, &deadline));
	init();
	assert(ua_mkii_direct_request(&unit, 0, true, now + NSEC_PER_SEC));
	unit.mixer_rb_data[2] = BIT(16);
	assert(ua_mkii_direct_request(&unit, 2, true, now + NSEC_PER_SEC));
	assert(ua_mkii_direct_request(&unit, 0, true, now));
	unit.dsp[0].cmd.pending = 1;
	assert(ua_mkii_direct_request(&unit, 0, true, now + NSEC_PER_SEC));
	unit.dsp[0].cmd.pending = 0;
	unit.dsp[1].cmd.capacity = 4;
	assert(ua_mkii_direct_request(&unit, 0, true, now + NSEC_PER_SEC) && !sends);
	unit.dsp[1].cmd.capacity = 16;
	assert(!ua_mkii_direct_request(&unit, 0, true, now + NSEC_PER_SEC));
	assert(s->direct_mask == 1 && routed == 1 && sends == 1 && request(0));
	assert(ua_mkii_direct_request(&unit, 0, true, now + NSEC_PER_SEC));
	assert(!ua_mkii_direct_request(&unit, 1, true, now + NSEC_PER_SEC));
	assert(s->direct_mask == 3 && routed == 3 && sends == 2 && request(0));
	assert(!ua_mkii_direct_request(&unit, 0, false, now + NSEC_PER_SEC));
	assert(s->direct_mask == 2 && routed == 2 && sends == 3 && request(0));
	assert(!ua_mkii_direct_request(&unit, 1, false, now + NSEC_PER_SEC));
	assert(sends == 4 && !s->direct_mask && !routed && !s->direct_busy && !s->invalid && !writes);
	init();
	unit.mixer_rb_data[2] = BIT(16);
	assert(!ua_mkii_direct_request(&unit, 1, true, now + NSEC_PER_SEC));
	assert(routed == 2 && s->direct_mask == 2);
	fault = NO_ACK;
	assert(ua_mkii_direct_request(&unit, 1, false, now + NSEC_PER_SEC));
	assert(s->invalid && s->direct_failed && sends == 2);
	assert(ua_mkii_direct_request(&unit, 0, true, now + NSEC_PER_SEC) && sends == 2);
	const int failures[] = { DROP_WRITE, NO_ACK, BLIP, XRUN, REOPEN, EXPIRED_ACK };
	for (i = 0; i < ARRAY_SIZE(failures); i++) {
		init();
		unit.mixer_rb_data[2] = BIT(16);
		fault = failures[i];
		assert(ua_mkii_direct_request(&unit, 0, true, now + NSEC_PER_SEC));
		assert(s->direct_failed && s->invalid && !s->direct_busy);
		assert(ua_mkii_direct_request(&unit, 0, true, now + NSEC_PER_SEC));
		assert(sends == 1 && !writes && !host.mutex && !unit.lock);
	}

	init();
	fault = REENTRANT;
	assert(request(1) && request(4) && !s->attempted);
	for (i = 0; i < ARRAY_SIZE(ua_mkii_steps); i++) {
		assert(!request(i));
		assert(s->verified == i + 1 && s->attempted == i + 1 && s->published == i + 1);
		assert((unit.mixer_rb_data[2] & UA_MKII_MON_FIELDS) == ua_mkii_steps[i].after);
		assert((unit.mixer_rb_data[2] & ~UA_MKII_MON_FIELDS) == (118u << 8));
		assert(!unit.mixer_zero_pending && !unit.mixer_dirty && rd == wr);
		assert(request(i) && writes == 6 * (int)(i + 1));
	}
	assert(request(0) && writes == 24);
	for (int scenario = FROZEN; scenario < REENTRANT; scenario++) {
		init();
		fault = scenario;
		assert(request(0) < 0);
		assert(s->attempted == 1 && !s->verified);
		assert(s->published == (scenario >= NO_ACK));
		assert((writes > 0) == (scenario >= NO_ACK));
		if (!writes)
			assert(!unit.mixer_dirty && !unit.mixer_mask[2]);
		fault = OK;
		assert(request(0) && request(1));
	}
	init();
	assert(!request(0));
	unit.audio.transport_gen++;
	assert(request(1) && writes == 6);
	init();
	assert(!request(0));
	unit.audio.mkii_stops++;
	assert(request(1) && writes == 6);
	init();
	assert(!request(0));
	mutex_lock(&unit.lock);
	unit.mixer_rb_data[2]++;
	ua_mkii_monitor_readback(&unit, now);
	unit.mixer_rb_data[2]--;
	ua_mkii_monitor_readback(&unit, now);
	mutex_unlock(&unit.lock);
	assert(s->invalid && request(1) && writes == 6);
	init();
	assert(!request(0) && !request(1));
	unit.mixer_rb_data[2] ^= BIT(8);
	assert(request(2) && writes == 12);
	init();
	assert(!request(0) && !request(1) && !request(2));
	unit.mixer_rb_data[0] ^= BIT(3);
	assert(request(3) && writes == 18);
	init();
	assert(ua_mkii_monitor_request(&unit, 0, 0) == -ETIMEDOUT && !writes);
	init();
	assert(ua_mkii_monitor_request(&unit, 0, now + 4*NSEC_PER_SEC + 1) == -ETIMEDOUT && !writes);

#define DENY(expr) do { init(); expr; assert(request(0) < 0 && !writes); } while (0)
	DENY(mkii_monitor_test = false);
	DENY(unit.mkii_test = false);
	DENY(ua_mkii_duplex = false);
	DENY(ua_mkii_panel_test = true);
	DENY(mkii_capture_once = true);
	DENY(ready = false);
	DENY(collision = true);
	DENY(blocked = true);
	DENY(unit.shutdown = 1);
	DENY(unit.host = NULL);
	DENY(unit.mkii_pcm_open = 2);
	DENY(unit.mkii_prepared = false);
	DENY(unit.audio.clock_locked = false);
	DENY(unit.audio.clock_lock_valid = false);
	DENY(unit.audio.mkii_staging = true);
	DENY(unit.audio.mkii_play_stopped = true);
	DENY(unit.audio.transport_running = false);
	DENY(unit.audio.transport_gen = 0);
	DENY(unit.audio.irq_dead = true);
	DENY(unit.audio.running_subs = 1);
	DENY(unit.audio.dsp_service_running = false);
	DENY(unit.audio.ax_fault_latch = true);
	DENY(unit.mixer_rb_data[0] |= BIT(3));
	DENY(unit.mixer_rb_data[0] |= BIT(9));
	DENY(unit.mixer_rb_data[0] |= BIT(2));
	DENY(unit.mixer_rb_data[2] |= BIT(16));
	DENY(unit.mixer_rb_data[2] |= BIT(17));
	DENY(unit.mixer_rb_data[2] |= BIT(31));
	DENY(unit.mixer_rb_data[2]++);
	DENY(unit.mixer_rb_data[3] = 0);
	DENY(unit.mixer_rb_data[6] = U32_MAX);
	DENY(unit.mixer_rb_data[38] = U32_MAX);
	DENY(unit.mixer_mask[6] = 1);
	DENY(unit.mixer_zero_pending = 1);
	DENY(wr = rd = unit.mixer_seq_wr = U32_MAX - 2);
	return 0;
}
