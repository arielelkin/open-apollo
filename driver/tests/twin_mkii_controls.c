/* SPDX-License-Identifier: GPL-2.0-only */
/* Host stand-ins. Exercise the driver's own guard, mailbox and state machine. */
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <stdbool.h>
#include <stdint.h>
#include <errno.h>
#include <string.h>
typedef int64_t s64;
typedef uint8_t u8;
typedef uint32_t u32;
#define ua_mixer_kind(ua) (assert((ua)->mkii_duplex), 8)
#define ua_kind_allows(k, v) false
typedef unsigned long long u64;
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
#define UA_GCC_OPTIMIZE(x)
#define UA_MIXER_KIND_NONE (-1)
#define GENMASK(h, l) ((U32_MAX >> (31 - (h))) & (U32_MAX << (l)))
#define ua_device_mode_word(ua, value) ((value) & 0xff)
#define dev_dbg(dev, ...) ((void)sizeof(printf(__VA_ARGS__)))
#define dev_warn(...) ((void)0)
#define UA_MIXER_BATCH_COUNT 38
#define UA_MIXER_RB_WORDS 40
#define UA_REG_MIXER_SEQ_WR 0
#define UA_REG_MIXER_SEQ_RD 1
#define UA_DIR_PLAY 1
#define UA_DIR_REC 0
#define SNDRV_PCM_STREAM_CAPTURE 1
#define SNDRV_PCM_STREAM_PLAYBACK 0
/* definitions */

#define smp_load_acquire(p) (*(p))
#define ua_instances_analog_conflict(ua, index, mask) false
#define ua_mixer_setting_reg(i) (100u + 8u * (i))
struct ua_audio {
	bool transport_running, ax_fault_latch, dsp_service_running;
	bool mkii_staging, mkii_play_stopped, irq_dead, period_timer_running;
	bool mkii_play_ready, mkii_stopped, clock_lock_valid, clock_locked;
	unsigned int dsp_service_count, transport_gen, running_subs, irq_subs, clock_lock_changes;
	int timer_lock;
};
struct ua_dsp_ring { bool live; u32 capacity, gen, pending; };
static struct { int mutex; u64 epoch; } host;
static struct ua_device {
	typeof(host) *host;
	struct { struct ua_dsp_ring cmd; bool rings_allocated; } dsp[2];
	struct ua_mkii_monitor_state mkii_monitor;
	struct ua_audio audio;
	u32 mixer_rb_data[40], mixer_seq_wr, mixer_mask[38], mixer_val[38];
	u64 mixer_zero_pending, mixer_rb_generation;
	bool mkii_duplex, mkii_prepared, mixer_ready, mixer_dirty, mixer_rb_seen;
	unsigned int mkii_pcm_open;
	int lock, shutdown;
} u;

static unsigned int mkii_controls = 3;
static bool mixer_mailbox, cancelled, ready;
static u64 now;
static u32 wr, rd, posted[2], mask, target, weights[2][2];
static int sends, writes, ticks;
static enum {
	OK, REVERSE, KNOB, NO_ACK, BAD_STATUS, WRONG, STOP, CLOCK, OTHER,
	LOST, RING_RESET, EPOCH, PARTIAL, TIMEOUT, EXPIRED, STALE, LOST_ROUTE,
	LATE_STOP, UNPLUG, BAD_SEQ, LOST_ACK, NO_PAGE, SWITCH, RESTART
} fault;

static u64 ktime_get_boottime_ns(void) { return now; }
static bool ua_mkii_io_ready(struct ua_device *ua)
{
	assert(ua->lock && !ua->audio.timer_lock && !ua->shutdown);
	return ready;
}
static u32 ua_read(struct ua_device *ua, u32 reg)
{
	assert(ua->lock && !ua->audio.timer_lock && !ua->shutdown);
	assert(reg == UA_REG_MIXER_SEQ_WR || reg == UA_REG_MIXER_SEQ_RD);
	return reg == UA_REG_MIXER_SEQ_WR ? wr : rd;
}
static void ua_write(struct ua_device *ua, u32 reg, u32 value)
{
	assert(ua->lock && !ua->shutdown && host.mutex);
	assert(!!ua->audio.timer_lock == !ua->mixer_zero_pending);
	assert(reg == (writes % 3 == 0 ? 116u : writes % 3 == 1 ? 120u : UA_REG_MIXER_SEQ_WR));
	writes++;
	if (reg) {
		posted[(reg - 116) / 4] = value;
	} else {
		assert(value == wr + 1);
		wr = value;
		if (ua->mixer_zero_pending) {
			assert(!posted[0] && !posted[1]);
		} else {
			mask = (posted[0] >> 16) | (posted[1] & 0xffff0000);
			target = ((posted[0] & 0xffff) | (posted[1] << 16)) & mask;
		}
	}
}
static int ua_dsp_ring_update_pos(struct ua_device *ua, struct ua_dsp_ring *r)
{ assert(ua->lock && !ua->audio.timer_lock && r->live); return 0; }
static unsigned int ua_dsp_ring_pending(struct ua_dsp_ring *r) { return r->pending; }
static unsigned int ua_dsp_ring_free_slots(struct ua_dsp_ring *r) { return r->capacity - 1; }
static int ua_strips_mkii_monitor(struct ua_device *ua)
{
	assert(ua->lock);
	struct ua_mkii_monitor_state *s = &ua->mkii_monitor;
	if (s->direct_busy || s->direct_failed || !ready)
		return -ENODATA;
	for (unsigned i = 0; i < 2; i++)
		for (unsigned side = 0; side < 2; side++)
			if (weights[i][side] != ((s->direct_mask & BIT(i)) ? 0x3f3504f3u : 0))
				return -ENODATA;
	return s->direct_mask;
}
static int ua_dsp_set_bus_param(struct ua_device *ua, u32 input, u32 param, u32 side, u32 gain)
{
	assert(ua->lock && host.mutex && ua->audio.timer_lock && !ua->shutdown);
	assert(input < 2 && !param && side == (unsigned)sends % 2);
	assert(ua->mkii_monitor.direct_busy && (!gain || gain == 0x3f3504f3u));
	weights[input][side] = gain;
	sends++;
	return fault == PARTIAL ? -EIO : 0;
}
static void msleep(int ms);
static int ua_xact_wait_commands(struct ua_device *ua, u64 epoch, u32 gen[2]);
struct snd_info_entry { struct ua_device *private_data; };
struct snd_info_buffer { int unused; };
#define snd_iprintf(b, ...) ((void)(b), printf(__VA_ARGS__))
#define ua_preamp_gain_db_from_code(code) ((int)(code) + 9)
/* implementation */

static void snapshot(void)
{
	struct snd_info_entry entry = { &u };
	ua_mixer_state_proc_read(&entry, NULL);
}

#define REQ(id, value) ua_mkii_control_request(&u, (s64[]){id, value, u.mixer_rb_generation, now + NSEC_PER_SEC})
static void sample(void)
{
	mutex_lock(&u.lock);
	u.mixer_rb_generation++;
	ua_mkii_monitor_readback(&u, now);
	mutex_unlock(&u.lock);
}
static int ua_xact_wait_commands(struct ua_device *ua, u64 epoch, u32 gen[2])
{
	assert(!ua->lock && host.mutex && !ua->audio.timer_lock);
	assert(ua->mkii_monitor.direct_busy && host.epoch == epoch && gen[0] == 5 && gen[1] == 6);
	assert(REQ(1, 42) == -EBUSY);
	if (fault == RING_RESET) ua->dsp[1].cmd.gen++;
	if (fault == EPOCH) host.epoch++;
	if (fault == LOST) ua->shutdown = 1;
	if (fault == LOST_ROUTE) weights[0][0] ^= 1;
	if (fault == LATE_STOP) ua->audio.mkii_stopped = true;
	if (fault == EXPIRED) now += NSEC_PER_SEC;
	return fault == TIMEOUT ? -ETIMEDOUT : 0;
}
static void msleep(int ms)
{
	assert(ms == 20 && !u.lock && host.mutex && !u.audio.timer_lock);
	assert(REQ(3, 1) == -EBUSY);
	now += 20 * NSEC_PER_MSEC;
	ticks++;
	if (fault == NO_PAGE)
		return;
	if (ticks == 1) {
		if (fault == STOP) u.audio.mkii_stopped = true;
		if (fault == CLOCK) u.audio.clock_lock_changes += 2;
		if (fault == SWITCH) u.mixer_rb_data[0] |= BIT(2);
		if (fault == KNOB) {
			u.mixer_rb_data[2] ^= 1;
			sample();
			u.mixer_rb_data[2] ^= 1;
		}
		if (fault == STALE) now += NSEC_PER_SEC;
	}
	if (wr != rd && fault != NO_ACK) {
		rd = wr;
		if (u.mixer_zero_pending) {
			u.mixer_rb_data[2] = (u.mixer_rb_data[2] & ~mask) | target;
			if (fault == WRONG) u.mixer_rb_data[2] ^= 1;
			if (fault == OTHER) u.mixer_rb_data[2] ^= BIT(17);
		}
	}
	if (ticks == 4 && fault == LATE_STOP) u.audio.mkii_stopped = true;
	if (ticks == 4 && fault == UNPLUG) u.shutdown = 1;
	if (ticks == 4 && fault == BAD_SEQ) wr++;
	if (ticks == 4 && fault == LOST_ACK) now += NSEC_PER_SEC;
	if (ticks == 3 && fault == REVERSE) u.mixer_rb_data[2] = 100;
	if (ticks == 3 && fault == BAD_STATUS) u.mixer_rb_data[39] = U32_MAX;
	sample();
	mutex_lock(&u.lock);
	ua_mixer_flush_settings(&u);
	mutex_unlock(&u.lock);
}
static void reset_device(void)
{
	assert(!u.lock && !host.mutex && !u.audio.timer_lock);
	u = (struct ua_device){
		.host = &host, .mkii_duplex = true, .mkii_pcm_open = 3, .mkii_prepared = true,
		.mixer_ready = true, .mixer_rb_seen = true, .mixer_rb_data = { [2] = BIT(17) | 100 },
		.audio = { .transport_running = true, .mkii_play_ready = true, .transport_gen = 1,
			   .dsp_service_count = 8, .running_subs = 3, .dsp_service_running = true,
			   .clock_lock_valid = true, .clock_locked = true, .period_timer_running = true },
	};
	for (unsigned i = 0; i < 2; i++) {
		u.dsp[i].rings_allocated = true;
		u.dsp[i].cmd = (struct ua_dsp_ring){true, 32, 5 + i, 0};
	}
	memset(weights, 0, sizeof(weights));
	now = NSEC_PER_SEC;
	wr = rd = ticks = sends = writes = 0;
	fault = OK;
	ready = true;
}
static void setup(void)
{
	reset_device();
	sample();
}
static void test_session(void)
{
	struct ua_mkii_monitor_state *s = &u.mkii_monitor;
	int lost[] = { STOP, CLOCK, RESTART };

	/* An idle clock change and staggered STARTs must not end the run. */
	reset_device();
	u.audio.transport_running = false;
	u.audio.transport_gen = 0;
	u.audio.running_subs = 0;
	u.audio.mkii_play_ready = false;
	u.audio.mkii_staging = true;
	sample();
	assert(!s->changed && !s->invalid);
	u.audio.clock_lock_changes = 2;
	u.audio.transport_running = true;
	u.audio.transport_gen = 1;
	u.audio.running_subs = BIT(UA_DIR_REC);
	sample();
	assert(!s->invalid && REQ(3, 1) == -ESTALE && !sends);
	u.audio.running_subs = 3;
	u.audio.mkii_play_ready = true;
	u.audio.mkii_staging = false;
	sample();
	assert(!REQ(3, 1));

	for (unsigned i = 0; i < ARRAY_SIZE(lost); i++) {
		setup();
		assert(!REQ(3, 1));
		if (lost[i] == STOP) {
			u.audio.running_subs = BIT(UA_DIR_PLAY);
			u.audio.mkii_stopped = true;
		} else if (lost[i] == CLOCK) {
			u.audio.clock_lock_changes += 2;
		} else {
			u.audio.transport_gen++;
		}
		sample();
		assert(s->invalid);
		u.audio.running_subs = 3;
		for (unsigned j = 0; j < 100; j++) {
			now += 20 * NSEC_PER_MSEC;
			sample();
		}
		snapshot();
		assert(REQ(3, 0) && REQ(1, 42) && sends == 2 && !writes);
	}
}
int main(void)
{
	struct ua_mkii_monitor_state *s = &u.mkii_monitor;
	setup();
	assert(!REQ(1, 192) && mask == 255 && ticks == 5);
	assert(!REQ(5, 144) && mask == 0xff00);
	assert(!REQ(2, 1) && mask == BIT(16));
	assert(!REQ(2, 0) && mask == BIT(16));
	assert(u.mixer_rb_data[2] == (BIT(17) | (144 << 8) | 192));
	assert(writes == 24 && !sends && s->verified == 4 && s->published == 4 && s->attempted == 4);
	snapshot();
	assert(REQ(1, 192) == -EALREADY);
	setup();
	fault = OTHER;
	assert(!REQ(1, 0) && u.mixer_rb_data[2] == 0);
	setup();
	assert(!REQ(4, 1) && s->direct_mask == 2 && REQ(3, 1) == -ESTALE);
	snapshot();
	sample();
	assert(!REQ(3, 1) && s->direct_mask == 3);
	snapshot();
	sample();
	assert(!REQ(4, 0) && s->direct_mask == 1);
	snapshot();
	sample();
	assert(!REQ(3, 0) && !s->direct_mask && sends == 8 && !writes && !s->attempted);
	snapshot();
	assert(ticks == 2); /* One new sample per enable, no wait to clear. */
	setup();
	now += 190 * NSEC_PER_MSEC;
	fault = NO_PAGE;
	assert(REQ(3, 1) == -ESTALE && !sends && !s->invalid);
	test_session();
	setup();
	assert(REQ(6, 1) == -EINVAL && REQ(0, 0) == -EINVAL && REQ(1LL << 32, 0) == -EINVAL);
	assert(REQ(2, 2) == -EINVAL && REQ(3, -1) == -EINVAL && REQ(4, 2) == -EINVAL);
	assert(REQ(5, 193) == -EINVAL && REQ(1, 1LL << 33) == -EINVAL);
	s64 invalid[][4] = {
		{3, 1, -1, now + 1}, {3, 1, 0, now + 1}, {3, 1, 1, -1},
		{3, 1, 2, now + 1}, {3, 1, 1, now}, {3, 1, 1, now + 4 * NSEC_PER_SEC + 1}
	};
	for (unsigned i = 0; i < ARRAY_SIZE(invalid); i++)
		assert(ua_mkii_control_request(&u, invalid[i]) == (i < 3 ? -EINVAL : -ESTALE));
	for (mkii_controls = 0; mkii_controls < 3; mkii_controls++)
		assert(REQ(3, 1) == -EPERM);
	cancelled = true;
	assert(REQ(3, 1) == -ESTALE);
	cancelled = false;
	u.audio.running_subs = BIT(UA_DIR_PLAY);
	assert(REQ(3, 1) == -ESTALE);
	u.audio.running_subs = 3;
	u.audio.mkii_play_ready = false;
	assert(REQ(3, 1) == -ESTALE);
	u.audio.mkii_play_ready = true;
	u.audio.transport_gen++;
	assert(REQ(3, 1) == -ESTALE);
	setup();
	u.mixer_mask[1] = 1;
	assert(REQ(3, 1) == -ESTALE);
	u.mixer_mask[1] = 0;
	u.dsp[0].cmd.pending = 1;
	assert(REQ(3, 1) == -EBUSY);
	u.dsp[0].cmd.pending = 0;
	u.dsp[1].cmd.capacity = 3;
	assert(REQ(3, 1) == -EBUSY);
	u.shutdown = 1;
	assert(REQ(3, 1) == -EPERM && !sends && !writes);
	u32 guards[] = { BIT(24), BIT(2), BIT(8), BIT(3), BIT(9) };
	for (unsigned i = 0; i < ARRAY_SIZE(guards); i++) {
		setup();
		assert(!REQ(3, 1));
		u.mixer_rb_data[0] = 65 | guards[i];
		sample();
		assert(REQ(4, 1) == -EPERM && sends == 2);
		assert(!REQ(2, 1) && !REQ(3, 0) && !s->direct_mask);
	}
	int rejected[] = { STOP, CLOCK, KNOB, STALE, SWITCH, NO_PAGE };
	for (unsigned i = 0; i < ARRAY_SIZE(rejected); i++) {
		setup();
		fault = rejected[i];
		assert(REQ(1, 40) == -ESTALE && !writes && !s->attempted);
		assert(!u.mixer_dirty && !u.mixer_mask[2] && !u.mixer_val[2]);
		setup();
		fault = rejected[i];
		assert(REQ(4, 1) == -ESTALE && !sends && !s->direct_busy && !s->direct_failed);
	}
	int mailbox_failures[] = { REVERSE, NO_ACK, BAD_STATUS, WRONG, LATE_STOP, UNPLUG,
				   BAD_SEQ, LOST_ACK };
	for (unsigned i = 0; i < ARRAY_SIZE(mailbox_failures); i++) {
		setup();
		fault = mailbox_failures[i];
		assert(REQ(1, 40) == -EIO && s->invalid && s->published && !s->verified);
		assert(REQ(3, 1) && !sends);
	}
	int ring_failures[] = { LOST, RING_RESET, EPOCH, PARTIAL, TIMEOUT, EXPIRED, LATE_STOP, LOST_ROUTE };
	for (unsigned i = 0; i < ARRAY_SIZE(ring_failures); i++) {
		setup();
		fault = ring_failures[i];
		assert(REQ(3, 1) == -EIO && s->invalid && s->direct_failed);
		assert(REQ(1, 40) && !writes);
	}
	snapshot();
}
