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
typedef uint16_t u16;
typedef uint32_t u32;
#define min_t(t, a, b) ((t)(a) < (t)(b) ? (t)(a) : (t)(b))
#define ua_mixer_kind(ua) (assert((ua)->mkii_test), 8)
#define ua_kind_max_arm_ch(k) (assert((k) == 8), 1)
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
#define up_read(p) assert(--*(p) == 0)
#define UA_GCC_OPTIMIZE(x)
#define UA_MIXER_KIND_NONE (-1)
#define GENMASK(h, l) ((U32_MAX >> (31 - (h))) & (U32_MAX << (l)))
#define ua_device_mode_word(ua, value) ((value) & 0xff)
#define dev_dbg(dev, ...) ((void)sizeof(printf(__VA_ARGS__)))
#define dev_info_ratelimited(...) ((void)0)
#define dev_warn(...) ((void)0)
#define jiffies 0ul
#define msecs_to_jiffies(n) (n)
#define time_after_eq(a, b) ((a) >= (b))
#define UA_MIXER_BATCH_COUNT 38
#define UA_MIXER_RB_WORDS 40
#define UA_REG_MIXER_SEQ_WR 0
#define UA_REG_MIXER_SEQ_RD 1
#define UA_REG_NOTIF_RATE_INFO 2
#define UA_REG_FPGA_REV 3
#define UA_REG_AX_CONTROL 4
#define UA_REG_DMA_CTRL 5
#define UA_AX_CTRL_START 15
#define UA_AX_CTRL_EXT_MODE BIT(9)
#define UA_DSP_FAULT_MASK 0x0080007f
#define UA_DSP_WIN_BOOT 0x1a4
#define UA_DSP_WIN_SIZE 0x010
#define UA_DSP_WIN_BASE 0x184
#define ua_plugin_dsp_window(i) (0x800u * ((i) + 1))
#define ua_plugin_dsp_admitted(u, i) ((u)->dsp[i].rings_allocated)
#define UA_DIR_PLAY 1
#define UA_DIR_REC 0
#define SNDRV_PCM_STREAM_CAPTURE 1
#define SNDRV_PCM_STREAM_PLAYBACK 0
/* definitions */

/* Use the driver's strip and layout predicates for the desktop insert.
 * The older fault-injection fixtures model only their success or failure. */
#define UA_MKII_CENTER_GAIN 0x3f3504f3U
enum { UA_DEV_APOLLO_TWIN_MKII, UA_STRIPS_LIVE, UA_STRIP_LIVE, UA_STRIP_KIND_MIC, UA_STRIP_KIND_INPUT };
struct ua_strip { unsigned kind, input, synch, state; };
struct ua_strips { unsigned n, n_mic, state; u64 epoch; struct ua_strip strip[3]; };
struct ua_chan_map { unsigned channels; u8 slot[16]; unsigned short ch_id[16]; };
struct ua_audio {
	struct ua_chan_map chan_map[2];
	struct { bool valid; unsigned count; } io_desc[2];
	bool io_ready, io_layout_stale, io_map_active, io_desc_bad[2];
	unsigned io_map_rate, buf_frame_size, rec_channels, play_channels;
	struct { bool custom, unison_owned; } preamp[2];
	unsigned int model, num_hiz;
	bool connected;
	u32 sample_rate, rate_acked, clock_source, rate_index;
	bool transport_running, ax_fault_latch, dsp_service_running;
	bool mkii_staging, mkii_play_stopped, irq_dead, period_timer_running;
	unsigned int dsp_service_count, transport_gen, running_subs, irq_subs;
	unsigned int mkii_stops, clock_lock_changes;
	bool clock_locked, clock_lock_valid;
	int timer_lock, dma_sem;
};

struct ua_dsp_ring { bool live; u32 capacity, gen, pending; };
static struct ua_plugin_host {
	int mutex;
	u64 epoch;
	struct { u32 regs[11]; bool quarantined; } dsp[2];
	u8 mkii_virtual;
	bool mkii_desktop_insert, mkii_live_insert, mkii_live_direct, mkii_live_inputs;
	bool mkii_failed, xact_leaked, fence[2];
	struct ua_strips *strips;
} host;
struct ua_device {
	typeof(host) *host;
	int device_type;
	bool mkii_pcm_failed, aceface_done;
	struct { struct ua_dsp_ring cmd; bool rings_allocated; struct ua_dsp_ring resp; } dsp[2];
	bool dsps_connected;
	u32 fpga_rev;
	struct ua_mkii_monitor_state mkii_monitor;
	struct ua_audio audio;
	u32 mixer_rb_data[40], mixer_seq_wr, mixer_mask[38], mixer_val[38];
	u64 mixer_zero_pending, mixer_rb_generation;
	bool mkii_test, mkii_prepared, mkii_capture_used, mixer_ready;
	bool mixer_rb_seen, mixer_dirty, mkii_panel_used, mkii_panel_published;
	enum { UA_MKII_CLOCK_NEW, UA_MKII_CLOCK_PENDING,
	       UA_MKII_CLOCK_FAILED, UA_MKII_CLOCK_VERIFIED } mkii_clock;
	unsigned int mkii_pcm_open;
	int lock, shutdown;
};

static struct ua_device unit;
struct snd_info_entry { struct ua_device *private_data; };
struct snd_info_buffer { int unused; };
#define snd_iprintf(b, ...) ((void)(b), printf(__VA_ARGS__))
static unsigned int mkii_controls;
static bool mkii_desktop_insert;
static bool mkii_source_switch;
static bool mkii_mic_controls;
static bool mkii_mic_gain;
static bool mkii_preamp_edits;
static bool mkii_manual_phantom;
static bool mkii_monitor_test, ua_mkii_panel_test, mkii_capture_once, ua_mkii_duplex;
static bool mixer_mailbox, ready, collision, blocked, cancelled;
static u64 now;
static u32 posted[38][2], accepted[38], wr, rd;
static u32 last_mask, masks[38], flags_blip;
static u64 route_generation;
static bool route_fenced;
static int deny_index;
static int ticks, writes, flags_at;
static u32 transition;
static int transition_start, transition_end;
static enum fault {
	OK, FROZEN, KNOB, HP, EARLY_STOP, REOPEN, EXPIRED_READ,
	XRUN, CANCEL, CANCEL_AT_FLUSH, STALE_AT_FLUSH, BLIP, SERVICE_STOP,
	CLOCK_RELOCK, TIMER_STOP, BAD_BEFORE, NO_ACK, BAD_AFTER,
	DROP_WRITE, WRONG_GAIN, WRONG_MUTE, COLLATERAL, NO_ZERO, LATE_STOP,
	EXPIRED_ACK, FROZEN_ACK, UNEXPECTED_SEQ, STOP_AT_FINAL_READ, REENTRANT,
	DIRECT_BLIP, HP_AFTER, BUSY_AGAIN, REVERSE_FLAGS, LATE_GAIN,
	FOCUS_BLIP, SELECT_BLIP, SELECT_AFTER, SOURCE_AFTER, HP_BLIP,
	CLAIM_CUSTOM1, CLAIM_UNISON2, CLAIM_AFTER, CLAIM_BLIP,
	SOURCE_BEFORE, GAIN_BLIP, CLAIM_WAIT, CLAIM_ACK_WAIT, DIRECT_ACK_WAIT,
	BAD_STATUS, STALE_SAMPLE, PANEL_BLIP, CACHED_GEOMETRY,
	TRANSITION_BLIP, FREEZE_ON_CLEAR, TURN_AT_UNLINK, TURN_AFTER_UNLINK,
	TURN_BEFORE_LINK, TURN_LINKED,
} fault;

static u64 ktime_get_boottime_ns(void) { return now; }
static bool down_read_trylock(int *lock)
{
	if (blocked)
		return false;
	assert(++*lock == 1);
	return true;
}

static int insert_monitor(struct ua_device *);
static bool insert_layout(struct ua_device *, bool, struct ua_mkii_check *);
bool ua_mkii_virtual_panel_ready(struct ua_device *, struct ua_mkii_check *);
static u32 routed;
static u32 input_slots, input_pending;
static int binding[2];
static int ua_mkii_input_binding(const struct ua_plugin_host *h, unsigned int ch)
{
	assert(h->mkii_live_inputs && ch < 2);
	return binding[ch];
}
static int ua_mkii_input_source(struct ua_device *u, unsigned int ch, bool editing)
{
	assert(u->lock && u->host->mutex && !editing && !u->mkii_monitor.source_busy);
	return UA_RB_PREAMP_MICLINE(u->mixer_rb_data[0], ch) ? 2 : 1;
}
static int ua_mkii_rebind_input(struct ua_plugin_host *h, unsigned int ch, int before, int after)
{
	assert(!h->mutex && before == binding[ch] && (input_slots & BIT(ch)));
	assert(after == 3 - before);
	binding[ch] = after;
	return 0;
}
static const char *ua_mkii_input_mode(const struct ua_plugin_host *h, unsigned int ch)
{
	assert(h->mkii_live_inputs);
	return input_slots & BIT(ch) ? "rec" : "none";
}
static bool ua_mkii_input_busy(const struct ua_plugin_host *h, unsigned int ch, bool direct)
{
	return h && (BIT(ch) & (direct ? input_pending : input_slots));
}
static void ua_plugin_quarantine(struct ua_device *u, unsigned int dsp, const char *why, int ret)
{
	assert(u->lock && dsp < 2 && why && ret);
	u->host->dsp[dsp].quarantined = true;
}
static bool ua_mkii_insert_ready(struct ua_device *u, bool running, bool verify)
{
	assert(u->lock && u->host->mutex && running && verify);
	return u->host->mkii_live_insert && u->host->mkii_live_direct;
}
static bool ua_dsp_cr_matches(struct ua_device *u, u32 bus, u32 gain)
{
	assert(u->lock && (bus == 0 || bus == 1 || bus == 24));
	return gain == ((routed & BIT(bus)) ? UA_MKII_CENTER_GAIN : 0);
}
static bool ua_mkii_layout_ready(struct ua_device *u, bool bench_input, struct ua_mkii_check *check)
{
	assert(u->lock && !u->audio.timer_lock);
	if (u->host && u->host->mkii_desktop_insert)
		return insert_layout(u, bench_input, check);
	assert(!bench_input || (u->audio.transport_running && mkii_controls == 2));
	if (mkii_controls != 3 && !bench_input && (u->mixer_rb_data[0] & 65) != 65)
		return false;
	return ready && u->host;
}
static bool ua_strips_live(struct ua_device *u) { return ready && u->host; }
static bool ua_instances_analog_conflict(struct ua_device *u, unsigned int i, u32 mask)
{
	assert(u->lock && mask && i < 38);
	if (!mkii_controls)
		assert(i == 2 && (mask == 0xff || mask == BIT(16)));
	return collision || (int)i == deny_index;
}

/* One running readiness check. Keep both rate reads and both DSP windows
 * in order, even when the injected value stops the check partway through.
 */
static const struct {
	u32 reg, value;
	const char *reason;
} readiness[] = {
	{ UA_REG_NOTIF_RATE_INFO, 0x201, "rate_ready" },
	{ UA_REG_NOTIF_RATE_INFO, 0x201, "rate_info" },
	{ UA_REG_FPGA_REV, 1, "fpga_rev" },
#define DSP_READS(win, status, boot) \
	{ win, status, "dsp_fault" }, { win + 0x1a4, boot, "dsp_boot" }, \
	{ win + 0x010, 0x4000, "dsp_geometry" }, { win + 0x014, 0xa9b9, "dsp_geometry" }, \
	{ win + 0x018, 0x1fff, "dsp_geometry" }, { win + 0x01c, 0xff51b0, "dsp_geometry" }, \
	{ win + 0x184, 0xe0000, "dsp_geometry" }, { win + 0x188, 0x92800, "dsp_geometry" }, \
	{ win + 0x18c, 0xc5000, "dsp_geometry" }, { win + 0x190, 0x8008e50, "dsp_geometry" }, \
	{ win + 0x194, 0x80, "dsp_geometry" }, { win + 0x198, 0x80, "dsp_geometry" }, \
	{ win + 0x19c, 0x8000, "dsp_geometry" }
	DSP_READS(0x800, 0, 0x81c0b),
	DSP_READS(0x1000, 0x10000000, 0x8000b),
#undef DSP_READS
	{ UA_REG_AX_CONTROL, 15, "ax_unreadable" },
	{ UA_REG_DMA_CTRL, 7, "dma_ctrl" },
};
static unsigned int reads, fail_read;
static u32 fail_value;

static u32 ua_read(struct ua_device *u, u32 reg)
{
	assert(u->lock && !u->audio.timer_lock);
	if (reg > UA_REG_MIXER_SEQ_RD) {
		unsigned int step = reads++ % ARRAY_SIZE(readiness);

		assert(reg == readiness[step].reg);
		return reads == fail_read ? fail_value : readiness[step].value;
	}
	if (reg == UA_REG_MIXER_SEQ_WR)
		return wr;
	assert(reg == UA_REG_MIXER_SEQ_RD);
	if (fault == BUSY_AGAIN && ticks == 5)
		return rd - 1;
	if (fault == STOP_AT_FINAL_READ && writes == 6 && ticks == 5)
		u->audio.mkii_stops++;
	if (fault == EXPIRED_ACK && writes == 6 && ticks == 5)
		now += 15 * NSEC_PER_MSEC;
	if (u->mixer_mask[2] || u->mixer_mask[3] || u->mixer_mask[0]) {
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
	assert(i >= 0 && i < 38);
	return 100 + 8*i;
}

static void ua_write(struct ua_device *u, u32 reg, u32 value)
{
	assert(u->lock && !u->shutdown);
	assert(!!u->audio.timer_lock == (u->mixer_zero_pending == 0));
	assert(u->audio.timer_lock == u->audio.dma_sem);
	/* HP and input mailbox writes check the route in the current
	 * snapshot, before taking the timer lock to publish.
	 */
	if ((u->mixer_mask[2] & 0xff00) || (u->mixer_mask[0] & (7u | (7u << 6))) ||
	    (mkii_controls == 1 && (u->mixer_mask[3] || u->mixer_mask[0])) ||
	    (u->mixer_mask[3] && (u->mixer_rb_data[0] & 65) != 65))
		assert(route_generation == u->mixer_rb_generation);
	if (!mkii_controls)
		assert(reg == (writes % 3 == 0 ? 116u : writes % 3 == 1 ? 120u : UA_REG_MIXER_SEQ_WR));
	writes++;
	if (reg == UA_REG_MIXER_SEQ_WR) {
		assert(value == wr + 1);
		wr = value;
	} else {
		unsigned int index = (reg - 100) / 8;
		assert(index < 38);
		posted[index][((reg - 100) / 4) % 2] = value;
	}
}
static int send_waits;
static void msleep(int ms);
static int sends;
static int ua_dsp_ring_update_pos(struct ua_device *u, struct ua_dsp_ring *r)
{ assert(u->lock && !u->audio.timer_lock && r->live); return 0; }
static unsigned int ua_dsp_ring_pending(struct ua_dsp_ring *r) { return r->pending; }
static unsigned int ua_dsp_ring_free_slots(struct ua_dsp_ring *r) { return r->capacity - 1; }
static int ua_strips_mkii_monitor(struct ua_device *u)
{
	assert(u->lock);
	route_generation = u->mixer_rb_generation;
	route_fenced = u->audio.timer_lock && u->audio.dma_sem;
	if (u->mkii_monitor.transport && !u->mkii_monitor.busy)
		assert(route_fenced);
	if (u->host && u->host->mkii_desktop_insert)
		return insert_monitor(u);
	return u->mkii_monitor.direct_mask == routed ? (int)routed : -ENODATA;
}
static int ua_strips_mkii_set_direct(struct ua_device *u, unsigned int input, bool on)
{
	assert(input < 2 && on != !!(routed & BIT(input)) && u->mkii_monitor.direct_busy);
	routed ^= BIT(input);
	assert(u->lock && host.mutex && u->audio.timer_lock && u->audio.dma_sem);
	route_fenced = false; /* Require a new check on acknowledgement. */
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
	if (fault == SELECT_AFTER || fault == BAD_AFTER) {
		mutex_lock(&u->lock);
		u->mixer_rb_data[0] ^= BIT(26) | BIT(24);
		u->mixer_rb_data[2] |= fault == BAD_AFTER ? 193 : 118;
		u->mixer_rb_generation++;
		ua_mkii_monitor_readback(u, now);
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
	if (ms == 1) {
		assert(host.mutex && !u->lock && !s->busy && !u->audio.timer_lock);
		now += NSEC_PER_MSEC;
		if (++send_waits == 2)
			host.mutex = 0;
		return;
	}
	assert(ms == 20 && !u->lock && !u->audio.timer_lock && !u->audio.dma_sem);
	assert(s->busy && s->attempted > s->verified);
	now += 20000000;
	ticks++;
	if (fault == REENTRANT)
		assert(ua_mkii_monitor_request(u, 1, now + NSEC_PER_SEC) == -EALREADY);
	if (fault == FROZEN || (fault == FROZEN_ACK && writes))
		return;
	if (fault == FREEZE_ON_CLEAR && ticks > transition_end)
		return;
	if (fault == BAD_STATUS && writes) {
		/* A failed status read does not advance the cached generation. */
		mutex_lock(&u->lock);
		ua_mkii_monitor_readback(u, 0);
		mutex_unlock(&u->lock);
		return;
	}
	if (fault == STALE_SAMPLE && writes)
		now += 200 * NSEC_PER_MSEC;
	if (fault == CLAIM_WAIT || fault == CLAIM_ACK_WAIT) {
		/* A claim lasts just one wake, between two serviced samples. */
		u->audio.preamp[1].custom = ticks == (fault == CLAIM_WAIT ? 1 : 2);
		if (u->audio.preamp[1].custom)
			return;
	}
	if (fault == DIRECT_ACK_WAIT) {
		routed = ticks == 2 ? 1 : 0;
		if (routed)
			return;
	}
	u->mixer_rb_generation++;
	if (ticks == 1) {
		if (fault == SOURCE_BEFORE)
			u->mixer_rb_data[0] ^= BIT(0);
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
	if (fault == CACHED_GEOMETRY && writes)
		host.dsp[0].regs[0]++;
	if (ticks == flags_at)
		u->mixer_rb_data[0] = accepted[0];
	if (ticks == transition_start)
		u->mixer_rb_data[3] |= transition;
	if (ticks == transition_end)
		u->mixer_rb_data[3] &= ~transition;
	if (fault == TRANSITION_BLIP && ticks == transition_end + 1) {
		u->mixer_rb_data[3] |= transition;
		ua_mkii_monitor_readback(u, now);
		u->mixer_rb_data[3] &= ~transition;
		u->mixer_rb_generation++;
	}
	if (fault == REVERSE_FLAGS && ticks == flags_at + 1)
		u->mixer_rb_data[0] = s->flags;
	if (fault == LATE_GAIN && ticks == 5)
		u->mixer_rb_data[3]++;
	if (mkii_controls == 1) {
		u32 limits[2];

		assert(ua_mkii_line_ceilings(u, limits) && !limits[0] && !limits[1]);
	}
	if (fault == DIRECT_BLIP && ticks == 1) {
		routed = 1; /* A route mismatch between two command polls. */
		ua_mkii_monitor_readback(u, now);
		routed = 0;
		u->mixer_rb_generation++;
	}
	if ((fault == BAD_BEFORE && ticks == 1) || (fault == BAD_AFTER && writes)) {
		u32 good = u->mixer_rb_data[38];

		u->mixer_rb_data[38] = U32_MAX;
		ua_mkii_monitor_readback(u, now);
		u->mixer_rb_data[38] = good;
		u->mixer_rb_generation++;
		fault = OK;
	}
	if (fault == BLIP && ticks == 1) {
		u->mixer_rb_data[6] ^= BIT(4);
		ua_mkii_monitor_readback(u, now);
		u->mixer_rb_data[6] ^= BIT(4);
		u->mixer_rb_generation++;
	}
	if ((fault == FOCUS_BLIP || fault == SELECT_BLIP) && ticks == 1) {
		u32 *word = &u->mixer_rb_data[fault == FOCUS_BLIP ? 0 : 3];
		u32 bit = fault == FOCUS_BLIP ? BIT(26) : BIT(28);

		*word ^= bit;
		ua_mkii_monitor_readback(u, now);
		*word ^= bit;
		u->mixer_rb_generation++;
	}
	if (fault == HP_BLIP && writes) {
		*rb ^= BIT(8);
		ua_mkii_monitor_readback(u, now);
		*rb ^= BIT(8);
		u->mixer_rb_generation++;
		fault = OK;
	}
	if (fault == PANEL_BLIP && ticks == 4) {
		/* After an exact target, change unreported bits for one
		 * serviced sample. Restore them before the waiter wakes.
		 */
		u32 *page = u->mixer_rb_data;

		page[0] ^= BIT(20);
		page[2] ^= BIT(21);
		page[3] ^= BIT(22);
		page[6] ^= BIT(23);
		ua_mkii_monitor_readback(u, now);
		page[0] ^= BIT(20);
		page[2] ^= BIT(21);
		page[3] ^= BIT(22);
		page[6] ^= BIT(23);
		u->mixer_rb_generation++;
	}
	if (fault == CLAIM_BLIP && writes) {
		u->audio.preamp[1].unison_owned = true;
		ua_mkii_monitor_readback(u, now);
		u->audio.preamp[1].unison_owned = false;
		u->mixer_rb_generation++;
		fault = OK;
	}
	if (writes && !(u->mixer_rb_data[0] & 0x104) &&
	    (fault == TURN_AT_UNLINK || (fault == TURN_AFTER_UNLINK && s->moved))) {
		u->mixer_rb_data[3]++;
		fault = OK;
	}
	if (writes && fault == TURN_BEFORE_LINK && !(u->mixer_rb_data[0] & 0x104)) {
		u->mixer_rb_data[3]++;
		fault = OK;
	}
	if (writes && fault == TURN_LINKED && (u->mixer_rb_data[0] & 0x104) == 0x104) {
		u->mixer_rb_data[3] += 1 | (1 << 6);
		fault = OK;
	}
	if (writes && (flags_blip || fault == GAIN_BLIP)) {
		u32 gain = u->mixer_rb_data[3];

		u->mixer_rb_data[0] ^= flags_blip;
		if (fault == GAIN_BLIP)
			u->mixer_rb_data[3] |= 63;
		ua_mkii_monitor_readback(u, now);
		u->mixer_rb_data[0] ^= flags_blip;
		u->mixer_rb_data[3] = gain;
		u->mixer_rb_generation++;
		flags_blip = 0;
		fault = OK;
	}
	ua_mkii_monitor_readback(u, now);
	/* Ownership can change after the last serviced snapshot while
	 * the requesting thread sleeps. No physical input bits change.
	 */
	if (ticks == 1 && fault == CLAIM_CUSTOM1)
		u->audio.preamp[0].custom = true;
	if (ticks == 1 && fault == CLAIM_UNISON2)
		u->audio.preamp[1].unison_owned = true;
	if (writes && fault == CLAIM_AFTER)
		u->audio.preamp[1].custom = true;
	mutex_unlock(&u->lock);
	if (wr == rd || fault == NO_ACK)
		return;
	rd = wr;
	for (int i = 0; i < 38; i++) {
		mask = (posted[i][0] >> 16) | (posted[i][1] & 0xffff0000);
		value = (posted[i][0] & 0xffff) | (posted[i][1] << 16);
		if (!u->mixer_zero_pending || !(u->mixer_zero_pending & BIT_ULL(i))) {
			assert(!mask && !value);
			continue;
		}
		if (!mkii_controls) {
			const struct ua_mkii_monitor_change *c = &ua_mkii_steps[s->verified];
			assert(mask == ((s->verified == 0 || s->verified == 3) ? 0xff : BIT(16)));
			assert((*rb & UA_MKII_MON_FIELDS) == c->before);
		}
		if (i == 2 && (mask & (BIT(31) | BIT(17))))
			assert(mask == BIT(31) || mask == BIT(17));
		if (!i && (mask & (BIT(3) | BIT(9)))) {
			/* No other operation or profile may touch a power bit. */
			assert(mkii_manual_phantom && s->source_busy);
			assert((s->edit_input == 1 && mask == BIT(3)) ||
			       (s->edit_input == 2 && mask == BIT(9)));
		}
		last_mask = masks[i] = mask;
		if (fault != DROP_WRITE) {
			u32 *p = i == 16 || i == 17 ? &accepted[i] : &u->mixer_rb_data[i];

			if (!i && flags_at) {
				accepted[0] = *p;
				p = &accepted[0];
			}
			*p = (*p & ~mask) | (value & mask);
		}
	}
	if (u->mixer_zero_pending) {
		if (fault == SELECT_AFTER)
			u->mixer_rb_data[3] ^= BIT(28);
		if (fault == SOURCE_AFTER)
			u->mixer_rb_data[0] ^= BIT(0);
		if (fault == HP_AFTER)
			*rb |= BIT(8);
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
		if (fault == UNEXPECTED_SEQ)
			rd = wr = ++u->mixer_seq_wr;
	}
}

static void init(void)
{
	host = (struct ua_plugin_host){0};
	unit = (struct ua_device) {
		.mkii_test = true, .host = &host, .mixer_rb_seen = true, .mixer_ready = true,
		.dsps_connected = true, .fpga_rev = 1,
		.dsp = { { {true, 16, 5, 0}, true, { .live = true } },
			 { {true, 16, 6, 0}, true, { .live = true } } },
		.mkii_prepared = true, .mkii_pcm_open = 3,
		.audio = { .dsp_service_count = 6, .dsp_service_running = true,
			.connected = true, .sample_rate = 48000, .rate_acked = 48000,
			.clock_source = 0x0c, .rate_index = 2,
			.transport_running = true, .running_subs = 3, .transport_gen = 7,
			.period_timer_running = true, .clock_locked = true, .clock_lock_valid = true },
		.mixer_rb_generation = 1, .mixer_seq_wr = 10,
		.mkii_monitor = { .sample_ns = 1 },
		.mixer_rb_data = { 65 | BIT(27), 0, (118 << 8) | 148, 30 | (31 << 6) },
	};
	for (int i = 0; i < 2; i++)
		for (unsigned int j = 0; j < ARRAY_SIZE(host.dsp[i].regs); j++)
			host.dsp[i].regs[j] = readiness[5 + j].value;
	reads = fail_read = fail_value = 0;
	mkii_controls = 0;
	mkii_desktop_insert = false;
	mkii_source_switch = false;
	mkii_mic_controls = false;
	mkii_mic_gain = false;
	mkii_preamp_edits = false;
	mkii_manual_phantom = false;
	flags_blip = 0;
	memset(masks, 0, sizeof(masks));
	deny_index = -1;
	memset(posted, 0, sizeof(posted));
	memset(accepted, 0, sizeof(accepted));
	mkii_monitor_test = ua_mkii_duplex = ready = true;
	ua_mkii_panel_test = mkii_capture_once = collision = blocked = false;
	mixer_mailbox = false; /* Cannot turn the clearing pass off in QA. */
	ticks = writes = sends = flags_at = 0;
	transition = transition_start = transition_end = 0;
	routed = 0;
	route_generation = 0;
	route_fenced = false;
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

static void readback(void)
{
	unit.mixer_rb_generation++;
	mutex_lock(&unit.lock);
	ua_mkii_monitor_readback(&unit, now);
	mutex_unlock(&unit.lock);
}

static int change(s64 operation, s64 target)
{
	s64 req[] = { operation, target, unit.mixer_rb_generation, now + NSEC_PER_SEC };
	int ret = ua_mkii_control_request(&unit, req);

	if (!ret && (operation == UA_MKII_DIRECT1 || operation == UA_MKII_DIRECT2))
		assert(route_fenced);
	assert(!unit.mkii_monitor.busy && !unit.mkii_monitor.hp_busy &&
	       !unit.mkii_monitor.source_busy && !unit.mkii_monitor.edit_input &&
	       !unit.lock && !unit.audio.dma_sem && !unit.audio.timer_lock);
	return ret;
}

static void runtime(unsigned int mode)
{
	init();
	mkii_monitor_test = false;
	mkii_controls = mode;
	unit.audio.transport_gen = 1;
	unit.mixer_rb_data[2] = BIT(16) | (155 << 8);
	readback();
}

static void panel_monitor(u32 monitor)
{
	unit.mixer_rb_data[2] = (155 << 8) | monitor;
	readback();
}

static void bench_hp(u32 hp)
{
	unit.mixer_rb_data[2] = BIT(16) | (hp << 8);
	readback();
}

static void check_line(unsigned int first, unsigned int second)
{
	u32 limits[2] = { 99, 99 };

	mutex_lock(&unit.lock);
	assert(ua_mkii_line_ceilings(&unit, limits));
	assert(limits[0] == first && limits[1] == second);
	mutex_unlock(&unit.lock);
}

static void desktop_line_after_playback(void)
{
	u32 *rb = unit.mixer_rb_data;
	s64 stale[] = { UA_MKII_GAIN1, 11, 0, 0 };

	/* Lower an input in Console, play music, then return to the mixer.
	 * Output adjustments must not silently turn 10 dB into a fixed gain.
	 */
	runtime(1);
	rb[3] = 2 | (31 << 6);
	bench_hp(0);
	check_line(11, 40);
	assert(!change(UA_MKII_GAIN1, 10) && !change(UA_MKII_GAIN2, 39));
	stale[2] = unit.mixer_rb_generation;
	assert(!change(UA_MKII_MUTE, 0) && !change(UA_MKII_LEVEL, 12));
	check_line(0, 0);
	assert(change(UA_MKII_GAIN1, 11) && change(UA_MKII_HPF2, 1));
	assert(!change(UA_MKII_MUTE, 1) && !change(UA_MKII_LEVEL, 0));
	check_line(11, 40);
	bench_hp(24);
	check_line(0, 0);
	assert(change(UA_MKII_GAIN2, 40) && change(UA_MKII_PHASE1, 1));
	bench_hp(0);
	check_line(11, 40);
	stale[3] = now + NSEC_PER_SEC;
	assert(ua_mkii_control_request(&unit, stale) == -ESTALE);
	assert(!change(UA_MKII_GAIN1, 11) && change(UA_MKII_GAIN1, 12) == -ERANGE);

	/* A physical gain change during playback replaces just that limit.
	 * Freshness and input eligibility still take precedence over recall.
	 */
	assert(!change(UA_MKII_GAIN1, 10));
	bench_hp(24);
	rb[3] -= 1 << 6;
	readback();
	check_line(0, 0);
	assert(unit.mkii_monitor.line_ceiling[0] == 11 && !unit.mkii_monitor.line_ceiling[1]);
	bench_hp(0);
	check_line(11, 38);
	assert(change(UA_MKII_GAIN2, 39) == -ERANGE);
	bench_hp(24);
	now += 200 * NSEC_PER_MSEC;
	check_line(0, 0);
	bench_hp(0);
	check_line(10, 38);
	assert(change(UA_MKII_GAIN1, 11) == -ERANGE);

	/* A physical excursion back to the same value still expires the
	 * earlier restore limit. An effect or owner change revokes both.
	 */
	for (int i = 0; i < 3; i++) {
		runtime(1);
		bench_hp(0);
		assert(!change(UA_MKII_GAIN1, 38) && !change(UA_MKII_GAIN2, 39));
		bench_hp(24);
		if (!i)
			rb[3]--;
		else if (i == 1)
			rb[2] |= BIT(17);
		else
			unit.audio.preamp[1].custom = true;
		readback();
		if (!i)
			rb[3]++;
		rb[2] &= ~BIT(17);
		unit.audio.preamp[1].custom = false;
		readback();
		assert(!unit.mkii_monitor.line_ceiling[0]);
		bench_hp(0);
		check_line(38, i ? 39 : 40);
		assert(change(UA_MKII_GAIN1, 39) == -ERANGE);
	}
}

static void desktop_line(void)
{
	struct ua_mkii_monitor_state *s = &unit.mkii_monitor;
	u32 *rb = unit.mixer_rb_data;
	s64 stale[] = { UA_MKII_GAIN1, 39, 0, NSEC_PER_SEC };

	runtime(1);
	check_line(0, 0);
	bench_hp(0);
	check_line(39, 40);
	for (int op = UA_MKII_MICLINE1; op <= UA_MKII_LINK; op++)
		assert(change(op, 0) && change(op, 1));
	for (int ch = 0; ch < 2; ch++) {
		assert(change(10 + ch, 1) == -EINVAL && change(10 + ch, 0) == -EINVAL);
		assert(change(UA_MKII_GAIN1 + ch, 40 + ch) == -ERANGE);
		assert(change(UA_MKII_GAIN1 + ch, 37 + ch) == -ERANGE);
		assert(change(UA_MKII_HPF1 + ch, 2) && change(UA_MKII_PHASE1 + ch, 2));
	}
	assert(!writes && !s->attempted);
	assert(!change(UA_MKII_GAIN1, 38) && !change(UA_MKII_GAIN1, 37));
	assert(!change(UA_MKII_GAIN2, 39));
	assert(rb[3] == (28 | (30 << 6)) && accepted[16] == (27 | (29 << 8)));
	assert(accepted[16] == accepted[17]);
	for (int ch = 0; ch < 2; ch++) {
		u32 flags = rb[0];

		assert(!change(UA_MKII_HPF1 + ch, 1) && UA_RB_PREAMP_LOWCUT(rb[0], ch));
		assert(!change(UA_MKII_PHASE1 + ch, 1) && UA_RB_PREAMP_PHASE(rb[0], ch));
		assert(!change(UA_MKII_HPF1 + ch, 0));
		assert(!change(UA_MKII_PHASE1 + ch, 0) && rb[0] == flags);
	}
	readback();
	check_line(39, 40);
	assert(!change(UA_MKII_GAIN1, 38));
	stale[2] = unit.mixer_rb_generation;
	rb[3] -= 1 << 6; /* Lowering input 2 leaves input 1's limit alone. */
	readback();
	check_line(39, 38);
	assert(ua_mkii_control_request(&unit, stale) == -ESTALE);
	assert(!change(UA_MKII_GAIN1, 39) && change(UA_MKII_GAIN2, 39));
	rb[3] = 1 | (38 << 6);
	readback();
	check_line(10, 47);
	assert(change(UA_MKII_GAIN1, 9) && change(UA_MKII_GAIN1, 11));
	assert(change(UA_MKII_GAIN2, 48) && !change(UA_MKII_GAIN2, 46));
	assert(!change(UA_MKII_GAIN2, 47));
	assert(!sends && s->verified == s->attempted && s->verified == s->published);

#define REVOKE_LINE(expr) do { runtime(1); bench_hp(0); check_line(39, 40); \
	expr; readback(); check_line(0, 0); \
	assert(change(UA_MKII_GAIN1, 38) && change(UA_MKII_HPF1, 1) && \
	       change(UA_MKII_PHASE2, 1) && !writes && !sends); } while (0)
	REVOKE_LINE(rb[0] &= ~BIT(27); rb[3] |= BIT(29));
	REVOKE_LINE(rb[0] &= ~BIT(6));
	REVOKE_LINE(rb[0] |= BIT(2));
	REVOKE_LINE(rb[0] |= BIT(8));
	REVOKE_LINE(rb[0] |= BIT(9));
	REVOKE_LINE(rb[0] |= BIT(24));
	REVOKE_LINE(rb[2] |= BIT(8));
	REVOKE_LINE(rb[2] |= BIT(17));
	REVOKE_LINE(rb[2] |= BIT(31));
	REVOKE_LINE(rb[2] &= ~BIT(16));
	REVOKE_LINE(rb[2] |= 1);
	REVOKE_LINE(rb[3] = 30);
	REVOKE_LINE(rb[3] = 30 | (39 << 6));
	REVOKE_LINE(rb[6] |= BIT(28));
	REVOKE_LINE(rb[6] |= BIT(8));
	REVOKE_LINE(rb[38] = U32_MAX);
	REVOKE_LINE(unit.audio.preamp[1].custom = true);
	REVOKE_LINE(unit.audio.preamp[0].unison_owned = true);
	REVOKE_LINE(routed = s->direct_mask = 2);
	REVOKE_LINE(unit.audio.clock_lock_changes++);
	REVOKE_LINE(unit.audio.sample_rate = 44100);
	REVOKE_LINE(unit.audio.running_subs = 1);
	REVOKE_LINE(unit.audio.mkii_stops++);
	REVOKE_LINE(ready = false);
#undef REVOKE_LINE

	runtime(1);
	bench_hp(0);
	assert(!change(UA_MKII_GAIN1, 38));
	stale[2] = unit.mixer_rb_generation;
	now += 200 * NSEC_PER_MSEC;
	check_line(0, 0);
	readback();
	check_line(38, 40);
	stale[3] = now + NSEC_PER_SEC;
	assert(ua_mkii_control_request(&unit, stale) == -ESTALE && change(UA_MKII_GAIN1, 39));
	assert(!change(UA_MKII_GAIN1, 37));
	rb[0] |= BIT(26);
	readback();
	rb[0] &= ~BIT(26);
	readback();
	check_line(38, 40);
	assert(!change(UA_MKII_GAIN1, 36) && !change(UA_MKII_DIRECT1, 1));
	readback();
	check_line(0, 0);
	assert(!change(UA_MKII_DIRECT1, 0));
	readback();
	check_line(36, 40);
	assert(!change(UA_MKII_GAIN1, 35));
	mutex_lock(&unit.lock);
	ua_mkii_monitor_readback(&unit, 0);
	mutex_unlock(&unit.lock);
	check_line(0, 0);
	readback();
	check_line(35, 40);
	/* A request can see ownership change before the next serviced sample. */
	assert(!change(UA_MKII_GAIN1, 34));
	unit.audio.preamp[1].unison_owned = true;
	assert(change(UA_MKII_GAIN1, 35) == -ESTALE);
	unit.audio.preamp[1].unison_owned = false;
	check_line(0, 0);
	readback();
	check_line(34, 40);
	assert(change(UA_MKII_GAIN1, 35) == -ERANGE);

	runtime(1);
	bench_hp(0);
	fault = DIRECT_BLIP;
	assert(change(UA_MKII_GAIN1, 38) == -ESTALE && !writes && !s->invalid);
	check_line(0, 0);
	runtime(1);
	bench_hp(0);
	fault = XRUN;
	assert(change(UA_MKII_GAIN1, 38) == -EIO && !writes && s->invalid);
	check_line(0, 0);
	runtime(1);
	bench_hp(0);
	fault = HP_AFTER;
	assert(change(UA_MKII_PHASE2, 1) == -EIO && s->invalid && !s->verified && writes == 6);
	check_line(0, 0);
}

static void bench_inputs(void)
{
	u32 *rb = unit.mixer_rb_data;
	const u32 line = 65 | BIT(27), link = 0x104;
	const u32 mismatch[] = { BIT(1), BIT(4), BIT(5), BIT(2), BIT(8) };

	assert(UA_MKII_MICLINE1 == 16 && UA_MKII_MICLINE2 == 17);
	assert(UA_MKII_MICPAD1 == 18 && UA_MKII_MICPAD2 == 19 && UA_MKII_LINK == 20);
	for (int ch = 0; ch < 2; ch++) {
		int source = UA_MKII_MICLINE1 + ch, pad = UA_MKII_MICPAD1 + ch;
		u32 line_bit = BIT(ch * 6), pad_bit = line_bit << 1, gain;

		runtime(2);
		bench_hp(1);
		assert(change(source, 0) && !writes);
		bench_hp(0);
		assert(change(21, 0) && change(source, 2) && change(pad, 1) && !writes);
		gain = rb[3];
		assert(!change(source, 0) && rb[0] == (line ^ line_bit) && last_mask == line_bit);
		assert(change(source ^ 1, 0) && change(pad ^ 1, 1) && change(UA_MKII_LINK, 1));
		assert(change(UA_MKII_DIRECT1, 1) && !sends && change(UA_MKII_MUTE, 0));
		assert(change(UA_MKII_HP, 12) && change(UA_MKII_GAIN1 + (ch ^ 1), 39 - ch) &&
		       change(UA_MKII_HPF2, 1));
		assert(change(10 + ch, 1) && change(pad, 2) && writes == 6);
		bench_hp(1);
		assert(change(pad, 1) && change(source, 1) && writes == 6);
		bench_hp(0);
		assert(!change(pad, 1) && last_mask == pad_bit && rb[0] == (line ^ line_bit ^ pad_bit));
		assert(!change(pad, 0) && !change(source, 1));
		assert(rb[0] == line && rb[3] == gain && writes == 24 && !sends);
	}

	runtime(2);
	bench_hp(0);
	assert(change(UA_MKII_LINK, 1)); /* Different gains. */
	rb[3] = 1 | (1 << 6);
	for (unsigned int i = 0; i < ARRAY_SIZE(mismatch); i++) {
		rb[0] = line | mismatch[i];
		readback();
		assert(change(UA_MKII_LINK, 1));
	}
	rb[0] = line;
	bench_hp(1);
	assert(change(UA_MKII_LINK, 1) && !writes);
	bench_hp(0);
	assert(!writes && !change(UA_MKII_LINK, 1) && last_mask == link && rb[0] == (line | link));
	assert(change(UA_MKII_DIRECT2, 1) && !sends && change(UA_MKII_MONO, 1));
	assert(change(UA_MKII_MICLINE1, 0) && change(UA_MKII_MICPAD2, 1) && writes == 6);
	bench_hp(1);
	assert(change(UA_MKII_LINK, 0) && writes == 6);
	bench_hp(0);
	assert(!change(UA_MKII_LINK, 0) && last_mask == link && rb[0] == line && writes == 12);

#define REJECT_INPUT(expr) do { runtime(2); bench_hp(0); rb[3] = 30 | (30 << 6); expr; readback(); \
	assert(change(UA_MKII_MICLINE1, 0) && change(UA_MKII_LINK, 1) && !writes); } while (0)
	REJECT_INPUT(mkii_controls = 1);
	REJECT_INPUT(rb[0] |= BIT(3));
	REJECT_INPUT(rb[0] |= BIT(9));
	REJECT_INPUT(rb[0] |= BIT(24));
	REJECT_INPUT(rb[0] |= BIT(26));
	REJECT_INPUT(rb[0] &= ~BIT(27));
	REJECT_INPUT(rb[0] &= ~65u);
	REJECT_INPUT(rb[2] |= BIT(31));
	REJECT_INPUT(rb[2] |= BIT(17));
	REJECT_INPUT(rb[2] &= ~BIT(16));
	REJECT_INPUT(rb[2] |= 1);
	REJECT_INPUT(rb[3] = 0);
	REJECT_INPUT(rb[3] = 39 | (39 << 6));
	REJECT_INPUT(rb[6] |= BIT(8));
	REJECT_INPUT(rb[6] |= BIT(28));
	REJECT_INPUT(unit.audio.preamp[1].custom = true);
	REJECT_INPUT(unit.audio.preamp[0].unison_owned = true);
	REJECT_INPUT(routed = unit.mkii_monitor.direct_mask = 1);
#undef REJECT_INPUT
	runtime(2);
	bench_hp(0);
	fault = HP; /* A knob change before publication cancels the source request. */
	assert(change(UA_MKII_MICLINE1, 0) == -ESTALE && !writes);
	runtime(2);
	bench_hp(0);
	fault = HP_AFTER;
	assert(change(UA_MKII_MICLINE1, 0) == -EIO && unit.mkii_monitor.invalid);
	assert(unit.mkii_monitor.published == 1 && !unit.mkii_monitor.verified && writes == 6);
	runtime(2);
	bench_hp(0);
	fault = COLLATERAL; /* A MIC-specific gain recall is not an acknowledgement. */
	assert(change(UA_MKII_MICLINE1, 0) == -EIO && unit.mkii_monitor.invalid);
	assert(change(UA_MKII_MICLINE1, 1) && writes == 6);
}

static void bench_mic_gain(void)
{
	u32 *rb = unit.mixer_rb_data;

	for (int ch = 0; ch < 2; ch++) {
		int id = UA_MKII_GAIN1 + ch;
		u32 flags = BIT(27) | BIT(6 * (ch ^ 1));
		u32 gain, step = BIT(6 * ch);

		runtime(2);
		rb[0] = flags;
		bench_hp(0);
		gain = rb[3];
		assert(change(id, 37 + ch) == -ERANGE);
		assert(change(UA_MKII_GAIN1 + (ch ^ 1), 39 - ch));
		assert(change(UA_MKII_HPF1 + ch, 1) && change(UA_MKII_PHASE1 + ch, 1));
		assert(!writes && !sends);
		assert(!change(id, 38 + ch) && rb[3] == gain - step);
		assert(accepted[16] == ((28u + ch) << (8 * ch)) && accepted[16] == accepted[17]);
		assert(!change(id, 39 + ch) && rb[3] == gain && rb[0] == flags);
		assert(rb[2] == BIT(16) && writes == 28 && !sends);
		rb[3] = 1 | (38 << 6);
		readback();
		assert(change(id, ch ? 48 : 9) == -ERANGE);
		assert(!change(id, ch ? 46 : 11));
	}

#define REJECT_MIC(expr) do { runtime(2); rb[0] &= ~BIT(0); bench_hp(0); expr; readback(); \
	assert(change(UA_MKII_GAIN1, 38) && !writes && !sends); } while (0)
	REJECT_MIC(mkii_controls = 1);
	REJECT_MIC(rb[0] &= ~BIT(6));
	REJECT_MIC(rb[0] |= BIT(2));
	REJECT_MIC(rb[0] |= BIT(8));
	REJECT_MIC(rb[0] |= BIT(3));
	REJECT_MIC(rb[0] |= BIT(9));
	REJECT_MIC(rb[0] |= BIT(24));
	REJECT_MIC(rb[0] |= BIT(26));
	REJECT_MIC(rb[0] &= ~BIT(27));
	REJECT_MIC(rb[2] |= 1);
	REJECT_MIC(rb[2] |= BIT(8));
	REJECT_MIC(rb[2] &= ~BIT(16));
	REJECT_MIC(rb[2] |= BIT(17));
	REJECT_MIC(rb[2] |= BIT(31));
	REJECT_MIC(rb[3] = 30);
	REJECT_MIC(rb[3] = 30 | (39 << 6));
	REJECT_MIC(rb[6] |= BIT(8));
	REJECT_MIC(rb[6] |= BIT(28));
	REJECT_MIC(unit.audio.preamp[1].custom = true);
	REJECT_MIC(unit.audio.preamp[0].unison_owned = true);
	REJECT_MIC(routed = unit.mkii_monitor.direct_mask = 1);
#undef REJECT_MIC
	runtime(2);
	rb[0] &= ~BIT(0);
	bench_hp(0);
	fault = SOURCE_AFTER;
	assert(change(UA_MKII_GAIN1, 38) == -EIO && unit.mkii_monitor.invalid);
	assert(!unit.mkii_monitor.verified && writes == 14 && change(UA_MKII_GAIN1, 39));
}

static void source_runtime(unsigned int mode)
{
	runtime(mode);
	mkii_source_switch = mode == 3;
	bench_hp(0);
}

static void source_ack(unsigned int mode)
{
	struct ua_mkii_monitor_state *s = &unit.mkii_monitor;
	u32 *rb = unit.mixer_rb_data;
	const struct {
		enum fault fault;
		int visible, rejected;
	} failures[] = {
		{ BUSY_AGAIN, 6, 5 },
		{ REVERSE_FLAGS, 6, 7 },
		{ LATE_GAIN, 6, 5 },
		{ DROP_WRITE, 0, 50 },
		{ OK, 49, 50 }, /* Only one target before the one-second deadline. */
	};

	/* Tick 3 is the first idle snapshot. Even an immediate target needs
	 * two newer observations. A late target must appear twice.
	 */
	for (int ch = 0; ch < 2; ch++) {
		for (int line = 0; line < 2; line++) {
			source_runtime(mode);
			if (line)
				rb[0] &= ~BIT(6 * ch);
			rb[3] = 28 | (28 << 6);
			readback();
			flags_at = line ? 7 : 5;
			assert(!change(UA_MKII_MICLINE1 + ch, line));
			assert(ticks == flags_at + 1 && writes == 6 && !sends);
			assert(last_mask == BIT(6 * ch));
			assert(s->published == 1 && s->verified == 1 && !s->invalid);
			assert(!s->preamp_failure.reason);
			assert(UA_RB_PREAMP_MICLINE(rb[0], ch) == (u32)line);
		}
	}
	source_runtime(mode);
	assert(!change(UA_MKII_MICLINE1, 0) && ticks == 5);

	for (unsigned int i = 0; i < ARRAY_SIZE(failures); i++) {
		source_runtime(mode);
		flags_at = failures[i].visible;
		fault = failures[i].fault;
		assert(change(UA_MKII_MICLINE1, 0) == -EIO && s->invalid);
		assert(s->published == 1 && !s->verified && change(UA_MKII_MICLINE1, 0));
		assert(ticks == failures[i].rejected && writes == 6 && !sends);
		if (mode == 2)
			assert(!s->preamp_failure.reason);
		else if (fault == REVERSE_FLAGS)
			assert(!strcmp(s->preamp_failure.reason, "reversal") &&
			       s->preamp_failure.moved && !s->preamp_failure.xor0);
	}

	if (mode != 2)
		return;
	/* Non-transitioning setting-0 writes still fail on the second idle original. */
	runtime(2);
	rb[3] = 28 | (28 << 6);
	bench_hp(0);
	flags_at = 5;
	assert(change(UA_MKII_LINK, 1) == -EIO && ticks == 4 && s->invalid);
	runtime(2);
	bench_hp(0);
	flags_at = 5;
	assert(change(UA_MKII_HPF1, 1) == -EIO && ticks == 4 && s->invalid);
}

static void preamp_transition(unsigned int mode, int ch, bool pad, bool value)
{
	u32 *rb = unit.mixer_rb_data;

	source_runtime(mode);
	mkii_mic_controls = mode == 3;
	if (pad || value)
		rb[0] &= ~BIT(6 * ch);
	if (pad && !value)
		rb[0] |= BIT(6 * ch + 1);
	rb[3] = BIT(14) | 17 | (28 << 6);
	readback();
	/* Relative sample sequence seen on the panel. The requested bit
	 * changes while a separate channel-specific indication is high.
	 */
	transition = BIT(12 + ch);
	transition_start = 3;
	flags_at = 5;
	transition_end = flags_at + (pad ? 4 : 6);
}

static void preamp_ack(unsigned int mode)
{
	struct ua_mkii_monitor_state *s = &unit.mkii_monitor;
	const struct {
		u32 bits;
		int start, end, failed;
		enum fault fault;
	} reject[] = {
		{ BIT(13), 3, 11, 3, OK }, /* Wrong input. */
		{ BIT(12) | BIT(15), 3, 11, 3, OK },
		{ BIT(12), 3, 11, 5, LATE_GAIN },
		{ BIT(12), 3, 11, 6, REVERSE_FLAGS },
		{ BIT(12), 3, 11, 12, TRANSITION_BLIP },
		{ BIT(12), 3, 11, 21, FREEZE_ON_CLEAR },
		{ BIT(12), 3, 4, 4, OK }, /* Cleared before the change. */
		{ BIT(12), 6, 11, 6, OK }, /* New pulse after a clean target. */
		{ BIT(12), 3, 0, 50, OK }, /* Stuck, despite the target. */
		{ BIT(12), 3, 49, 50, OK }, /* Just one clear target. */
	};

	for (int ch = 0; ch < 2; ch++) {
		for (int op = 0; op < 4; op++) {
			bool pad = op >= 2, value = op & 1;
			int id = (pad ? UA_MKII_MICPAD1 : UA_MKII_MICLINE1) + ch;

			preamp_transition(mode, ch, pad, value);
			assert(!change(id, value));
			assert(ticks == transition_end + 1 && writes == 6 && !sends);
			assert(s->published == 1 && s->verified == 1 && !s->invalid);
			assert(!s->preamp_failure.reason && s->gain == (BIT(14) | 17 | (28 << 6)));
		}
	}
	for (unsigned int i = 0; i < ARRAY_SIZE(reject); i++) {
		preamp_transition(mode, 0, false, false);
		transition = reject[i].bits;
		transition_start = reject[i].start;
		transition_end = reject[i].end;
		fault = reject[i].fault;
		assert(change(UA_MKII_MICLINE1, 0) == -EIO && s->invalid);
		assert(ticks == reject[i].failed && s->published == 1 && !s->verified);
		if (mode == 3 && fault == TRANSITION_BLIP)
			assert(!strcmp(s->preamp_failure.reason, "transition") &&
			       s->preamp_failure.moved && s->preamp_failure.xor3 == BIT(12));
		assert(change(UA_MKII_MICLINE1, 0) && writes == 6 && !sends);
	}
	/* The panel can lag mailbox consumption even before the first
	 * transition indication. No fixed relationship to the idle fence.
	 */
	preamp_transition(mode, 0, true, true);
	transition_start = 8;
	flags_at = 10;
	transition_end = 14;
	assert(!change(UA_MKII_MICPAD1, 1) && ticks == 15 && writes == 6);
	preamp_transition(mode, 0, true, true);
	transition = 0;
	assert(!change(UA_MKII_MICPAD1, 1) && ticks == 6 && writes == 6);
	preamp_transition(mode, 0, true, true);
	transition = 0;
	flags_at = 0;
	fault = DROP_WRITE;
	assert(change(UA_MKII_MICPAD1, 1) == -EIO && s->invalid && ticks == 50);
	/* PAD on the desktop compares just the edit, but a pulse on the
	 * other input cannot buy more time. Nor can a second pulse pass.
	 */
	preamp_transition(mode, 1, true, false);
	transition = BIT(12);
	assert(change(UA_MKII_MICPAD2, 0) == -EIO && s->invalid && ticks < flags_at);
	preamp_transition(mode, 1, true, false);
	fault = TRANSITION_BLIP;
	assert(change(UA_MKII_MICPAD2, 0) == -EIO && s->invalid && !s->verified);
	preamp_transition(mode, 1, true, false);
	transition_end = 4;
	assert(change(UA_MKII_MICPAD2, 0) == -EIO && s->invalid && ticks == 4);

	/* A physical transition is never a starting point for a write. */
	preamp_transition(mode, 1, true, true);
	unit.mixer_rb_data[3] |= transition;
	readback();
	assert(change(UA_MKII_MICPAD2, 1) == -ESTALE && !writes && !s->published);
	preamp_transition(mode, 0, false, false);
	unit.mixer_rb_data[3] |= BIT(13);
	readback();
	assert(change(UA_MKII_MICLINE1, 0) == -ESTALE && !writes && !s->published);
	preamp_transition(mode, 0, false, false);
	transition_start = 1;
	assert(change(UA_MKII_MICLINE1, 0) && !writes && !s->published);
}

static void desktop_source(void)
{
	struct ua_mkii_monitor_state *s = &unit.mkii_monitor;
	u32 *rb = unit.mixer_rb_data;
	enum fault before[] = { HP, BLIP, DIRECT_BLIP, FOCUS_BLIP, CLAIM_CUSTOM1, CLAIM_UNISON2 };
	enum fault after[] = { HP_BLIP, WRONG_MUTE, COLLATERAL, SELECT_AFTER, CLAIM_AFTER, CLAIM_BLIP };

	for (int ch = 0; ch < 2; ch++) {
		int op = UA_MKII_MICLINE1 + ch;
		u32 line = 65 | BIT(27) | BIT(1) | BIT(10);

		/* Both directions are off by default, even with parked outputs. */
		runtime(3);
		bench_hp(0);
		assert(change(op, 0) == -EPERM);
		rb[0] &= ~BIT(6 * ch);
		readback();
		assert(change(op, 1) == -EPERM && !writes && !s->attempted);

		source_runtime(3);
		rb[0] = line;
		rb[3] = 1 | (38 << 6); /* Both endpoints, 10 and 47 dB. */
		readback();
		assert(change(op, 2) == -EINVAL && change(op, 1) == -EALREADY && !writes);
		assert(!change(op, 0) && rb[0] == (line ^ BIT(6 * ch)));
		assert(change(op ^ 1, 0) && change(UA_MKII_GAIN1 + ch, 25));
		assert(change(UA_MKII_PHASE1 + ch, 1) == -EPERM);
		assert(change(UA_MKII_HPF1 + ch, !ch) == -EPERM);
		assert(change(UA_MKII_MICPAD1 + ch, ch) && change(UA_MKII_LINK, 1));
		assert(writes == 6 && !change(op, 1) && rb[0] == line);
		assert(writes == 12 && !sends && s->verified == 2 && !s->invalid);
	}

	/* A matched pair qualifies for a bench LINK, never a desktop LINK.
	 * Normal desktop operations retain their wider ranges with opt-in.
	 */
	source_runtime(3);
	rb[3] = 30 | (30 << 6);
	readback();
	assert(change(UA_MKII_LINK, 1) == -EPERM && !writes);
	assert(!change(UA_MKII_HP, 192) && !change(UA_MKII_GAIN2, 65));

	/* The desktop flag does not change mode 2 source or LINK access. */
	source_runtime(2);
	mkii_source_switch = true;
	rb[3] = 30 | (30 << 6);
	readback();
	assert(!change(UA_MKII_MICLINE1, 0) && !change(UA_MKII_MICLINE1, 1));
	assert(!change(UA_MKII_LINK, 1) && !change(UA_MKII_LINK, 0));
	assert(s->verified == 4 && !s->invalid);

#define REJECT_SOURCE(expr) do { source_runtime(3); expr; readback(); \
	assert(change(UA_MKII_MICLINE1, 0) && !writes && !sends && !s->attempted); } while (0)
	REJECT_SOURCE(mkii_controls = 1);
	REJECT_SOURCE(rb[0] &= ~BIT(6));
	REJECT_SOURCE(rb[0] |= BIT(2));
	REJECT_SOURCE(rb[0] |= BIT(8));
	REJECT_SOURCE(rb[0] |= BIT(2) | BIT(8); rb[3] = 30 | (30 << 6));
	REJECT_SOURCE(rb[0] |= BIT(3));
	REJECT_SOURCE(rb[0] |= BIT(9));
	REJECT_SOURCE(rb[0] |= BIT(24));
	REJECT_SOURCE(rb[0] |= BIT(26));
	REJECT_SOURCE(rb[0] &= ~BIT(27));
	REJECT_SOURCE(rb[2] &= ~BIT(16));
	REJECT_SOURCE(rb[2] |= 1);
	REJECT_SOURCE(rb[2] |= BIT(8));
	REJECT_SOURCE(rb[2] |= BIT(17));
	REJECT_SOURCE(rb[2] |= BIT(31));
	REJECT_SOURCE(rb[3] = 30);
	REJECT_SOURCE(rb[3] = 39 | (30 << 6));
	REJECT_SOURCE(rb[6] |= BIT(8));
	REJECT_SOURCE(rb[6] |= BIT(28));
	REJECT_SOURCE(unit.audio.preamp[1].custom = true);
	REJECT_SOURCE(unit.audio.preamp[0].unison_owned = true);
	REJECT_SOURCE(routed = s->direct_mask = 1);
	REJECT_SOURCE(routed = s->direct_mask = 2);
#undef REJECT_SOURCE

	for (unsigned int i = 0; i < ARRAY_SIZE(before); i++) {
		source_runtime(3);
		fault = before[i];
		assert(change(UA_MKII_MICLINE1, 0) == -ESTALE);
		assert(!writes && !sends && !s->attempted && !s->invalid);
		assert(!s->preamp_failure.reason);
	}
	for (unsigned int i = 0; i < ARRAY_SIZE(after); i++) {
		source_runtime(3);
		fault = after[i];
		assert(change(UA_MKII_MICLINE1, 0) == -EIO && s->invalid);
		assert(s->published == 1 && !s->verified && change(UA_MKII_MICLINE1, 1) == -EIO);
		assert(writes == 6 && !sends);
	}
}

static void relay_runtime(void)
{
	u32 *rb = unit.mixer_rb_data;

	source_runtime(3);
	mkii_preamp_edits = mkii_mic_controls = true;
	/* Recorded matched 22 dB LINE pair, MON focus, muted and parked. */
	rb[0] = 0x08000041;
	rb[2] = 0x00010000;
	rb[3] = 0x1000434d;
	rb[6] = 0xc0000021;
	readback();
}

static void desktop_insert_controls(void)
{
	struct ua_strips live = {
		.n = 3, .n_mic = 2, .state = UA_STRIPS_LIVE, .epoch = 2,
		.strip = { { UA_STRIP_KIND_MIC, 0, 0, UA_STRIP_LIVE },
			   { UA_STRIP_KIND_MIC, 1, 1, UA_STRIP_LIVE },
			   { UA_STRIP_KIND_INPUT, 0, 24, UA_STRIP_LIVE } },
	};
	struct ua_audio *a = &unit.audio;
	struct ua_mkii_monitor_state *s = &unit.mkii_monitor;
	u32 *rb = unit.mixer_rb_data;

	relay_runtime();
	host.mkii_virtual = 1;
	mkii_desktop_insert = host.mkii_desktop_insert = true;
	host.strips = &live;
	host.epoch = live.epoch;
	unit.device_type = UA_DEV_APOLLO_TWIN_MKII;
	unit.aceface_done = a->io_ready = a->io_map_active = true;
	a->io_map_rate = 48000;
	a->buf_frame_size = 8192;
	a->io_desc[0].valid = a->io_desc[1].valid = true;
	a->rec_channels = a->io_desc[0].count = 34;
	a->play_channels = a->io_desc[1].count = 46;
	a->chan_map[0] = (struct ua_chan_map){16,{0,1,26,27,18},{1,2,0x901,0x902,0x701}};
	a->chan_map[1] = (struct ua_chan_map){10,{0,1,30,31,20},{0x901,0x902,0xa03,0xa04,0x701}};
	assert(ua_mkii_line_parked(rb[2]));
	/* Both handles open but only one START. Fail before publication
	 * even when a parked panel makes the layout eligible for joining. */
	for (unsigned mask = 1; mask <= 2; mask++) {
		a->running_subs = mask;
		readback();
		assert(change(UA_MKII_LEVEL, 12) < 0 && !writes && !s->published);
		assert(ua_mkii_line_parked(rb[2]) && !s->invalid);
	}
	a->running_subs = 3;
	readback();
	assert(change(UA_MKII_DIRECT1, 1) == -EPERM);
	assert(change(UA_MKII_DIRECT2, 1) == -EPERM);
	assert(!sends && !writes && !s->invalid && !s->direct_failed);
	host.mkii_live_insert = true;
	assert(change(UA_MKII_DIRECT1, 1) == -EPERM);
	host.mkii_live_direct = true;
	host.mutex = 1;
	assert(change(UA_MKII_DIRECT1, 1) == -ESTALE && !sends && !s->invalid);
	host.mutex = 0;
	input_pending = 1;
	assert(change(UA_MKII_DIRECT1, 1) == -ESTALE && !sends && !s->invalid);
	input_pending = 0;
	assert(!change(UA_MKII_DIRECT1, 1) && routed == 1 && s->direct_mask == 1);
	readback();
	assert(!change(UA_MKII_DIRECT2, 1) && routed == 3 && s->direct_mask == 3);
	readback();
	assert(change(UA_MKII_MICLINE1, 0) < 0 && !writes);
	host.mutex = 1;
	send_waits = 2;
	assert(change(UA_MKII_DIRECT1, 0) == -ESTALE && send_waits == 22 && sends == 2);
	send_waits = 0;
	assert(!change(UA_MKII_DIRECT1, 0) && routed == 2 && s->direct_mask == 2);
	assert(send_waits == 2 && !host.mutex);
	readback();
	assert(!change(UA_MKII_DIRECT2, 0) && !routed && !s->direct_mask && sends == 4);
	readback();
	assert(!change(UA_MKII_MICLINE1, 0) && !UA_RB_PREAMP_MICLINE(rb[0], 0));
	assert(!change(UA_MKII_GAIN1, 55) && UA_RB_PREAMP_GAIN_DB(rb[3], 0) == 55);
	assert(!change(UA_MKII_MUTE, 0) && !UA_RB_MON_MUTE(rb[2]));
	assert(!change(UA_MKII_LEVEL, 12) && UA_RB_MON_VOLUME(rb[2]) == 12);
	assert(!change(UA_MKII_HP, 12) && UA_RB_HP1_VOLUME(rb[2]) == 12);
	assert(s->verified == 5 && s->published == 5 && !s->invalid);
	int before = writes;
	a->mkii_stops++;
	a->running_subs = BIT(UA_DIR_REC);
	readback();
	assert(change(UA_MKII_LEVEL, 13) < 0 && writes == before && s->published == 5);
	host.strips = NULL;
}

static void phantom_runtime(void)
{
	relay_runtime();
	mkii_manual_phantom = true;
	host.mkii_live_inputs = host.mkii_live_direct = host.mkii_live_insert = true;
	binding[0] = binding[1] = 0;
	input_slots = 0;
	/* Both MIC, different gains including 65 dB, HP focus at nonzero level. */
	unit.mixer_rb_data[0] = BIT(27) | BIT(26) | BIT(1);
	unit.mixer_rb_data[3] = 56 | (29 << 6);
	bench_hp(140);
	readback();
}

static void desktop_phantom(void)
{
	struct ua_mkii_monitor_state *s = &unit.mkii_monitor;
	u32 *rb = unit.mixer_rb_data;

	assert(UA_MKII_PHANTOM1 == 21 && UA_MKII_PHANTOM2 == 22);
	phantom_runtime();
	ua_mixer_state_proc_read(&(struct snd_info_entry){ &unit }, NULL);
	assert(!writes);
	for (int step = 0; step < 4; step++) {
		int ch = step % 2, id = UA_MKII_PHANTOM1 + ch;
		u32 before = rb[0], mask = ch ? BIT(9) : BIT(3);

		assert(!change(id, step < 2));
		assert(last_mask == mask && rb[0] == (before ^ mask));
		assert(s->verified == (unsigned int)step + 1 && !s->invalid);
		assert(change(id, step < 2) && writes == 6 * (step + 1));
		assert(!sends && !host.mutex && !s->edit_input && !s->source_busy);
	}
	/* Either input can be de-energized even if it was set physically.
	 * No other operation acquires permission to change these bits. */
	for (int ch = 0; ch < 2; ch++) {
		phantom_runtime();
		rb[0] |= BIT(ch * 6 + 3);
		rb[0] &= ~BIT(27);
		rb[3] |= (1 - ch) << 28;
		readback();
		assert(change(UA_MKII_MICLINE1 + ch, 1) && !writes);
		transition = BIT(12 + ch);
		transition_start = 3;
		flags_at = 5;
		transition_end = 10;
		assert(!change(UA_MKII_PHANTOM1 + ch, 0) && ticks == 11);
		assert(!UA_RB_PREAMP_48V(rb[0], ch) && writes == 6 && s->verified == 1);
	}

#define REFUSE_PHANTOM(expr, expected) do { phantom_runtime(); expr; readback(); \
	assert(change(UA_MKII_PHANTOM1, 1) == (expected) && !writes && !sends && !s->published); } while (0)
	REFUSE_PHANTOM(mkii_manual_phantom = false, -EPERM);
	REFUSE_PHANTOM(mkii_controls = 2, -EPERM);
	REFUSE_PHANTOM(mkii_mic_controls = false, -EPERM);
	REFUSE_PHANTOM(host.mkii_live_inputs = false, -EPERM);
	REFUSE_PHANTOM(unit.audio.running_subs = BIT(UA_DIR_PLAY), -ESTALE);
	REFUSE_PHANTOM(unit.audio.mkii_stops++, -EIO);
	REFUSE_PHANTOM(fault = XRUN, -EIO);
	REFUSE_PHANTOM(unit.mkii_clock = UA_MKII_CLOCK_VERIFIED, -ESTALE);
	REFUSE_PHANTOM(rb[0] |= BIT(0), -ESTALE);
	REFUSE_PHANTOM(rb[0] |= BIT(2), -ESTALE);
	REFUSE_PHANTOM(rb[0] |= BIT(8), -ESTALE);
	REFUSE_PHANTOM(rb[0] |= BIT(24), -ESTALE);
	REFUSE_PHANTOM(rb[2] &= ~BIT(16), -ESTALE);
	REFUSE_PHANTOM(rb[2] |= 1, -ESTALE);
	REFUSE_PHANTOM(rb[2] |= BIT(17), -ESTALE);
	REFUSE_PHANTOM(rb[2] |= BIT(31), -ESTALE);
	REFUSE_PHANTOM(rb[3] |= BIT(13), -ESTALE);
	REFUSE_PHANTOM(rb[3] = 0, -ESTALE);
	REFUSE_PHANTOM(rb[6] |= BIT(8), -ESTALE);
	REFUSE_PHANTOM(rb[6] |= BIT(28), -ESTALE);
	REFUSE_PHANTOM(routed = s->direct_mask = 1, -ESTALE);
	REFUSE_PHANTOM(routed = s->direct_mask = 2, -ESTALE);
	REFUSE_PHANTOM(unit.audio.preamp[0].custom = true, -EBUSY);
	REFUSE_PHANTOM(unit.audio.preamp[1].unison_owned = true, -ESTALE);
	REFUSE_PHANTOM(binding[0] = -EAGAIN, -ESTALE);
	REFUSE_PHANTOM(binding[1] = 1, -ESTALE);
	REFUSE_PHANTOM(fault = SOURCE_BEFORE, -ESTALE);
	REFUSE_PHANTOM(fault = CLAIM_WAIT, -ESTALE);
#undef REFUSE_PHANTOM
	phantom_runtime();
	assert(change(23, 1) == -EINVAL && change(UA_MKII_PHANTOM1, 2) == -EINVAL && !writes);
	const enum fault bad[] = { DROP_WRITE, NO_ZERO, SOURCE_AFTER, DIRECT_ACK_WAIT,
				   STOP_AT_FINAL_READ };
	for (unsigned int i = 0; i < ARRAY_SIZE(bad); i++) {
		phantom_runtime();
		fault = bad[i];
		assert(change(UA_MKII_PHANTOM1, 1) == -EIO && s->invalid);
		assert(s->preamp_failure.phantom && s->preamp_failure.input == 1);
		assert(s->published == 1 && !s->verified);
		int count = writes;
		assert(change(UA_MKII_PHANTOM1, 1) == -EIO && writes == count);
		assert(change(UA_MKII_PHANTOM1, 0) == -EIO && writes == count);
	}
	/* An ambiguous OFF is never reported as a successful shutdown. */
	phantom_runtime();
	rb[0] |= BIT(9);
	readback();
	fault = DROP_WRITE;
	assert(change(UA_MKII_PHANTOM2, 0) == -EIO && s->invalid);
	assert(s->preamp_failure.phantom && s->preamp_failure.input == 2);
	assert(!s->preamp_failure.target && UA_RB_PREAMP_48V(rb[0], 1));
	assert(s->published == 1 && !s->verified);
	ua_mixer_state_proc_read(&(struct snd_info_entry){ &unit }, NULL);
}

static void desktop_relays(void)
{
	u32 *rb = unit.mixer_rb_data;
	struct ua_mkii_monitor_state *s = &unit.mkii_monitor;

	relay_runtime();
	for (int ch = 0; ch < 2; ch++) {
		int source = UA_MKII_MICLINE1 + ch, pad = UA_MKII_MICPAD1 + ch;
		u32 line = rb[0], bit = BIT(ch * 6);

		assert(change(pad, 1) == -EPERM);
		assert(!change(source, 0) && last_mask == bit && rb[0] == (line ^ bit));
		assert(!change(pad, 1) && last_mask == 2 * bit && rb[0] == (line ^ (3 * bit)));
		assert(!change(pad, 0) && last_mask == 2 * bit && rb[0] == (line ^ bit));
		assert(!change(source, 1) && last_mask == bit && rb[0] == line);
		assert(rb[2] == 0x10000 && rb[3] == 0x1000434d && rb[6] == 0xc0000021);
	}
	fault = SELECT_AFTER; /* LINK switches the selector to input 1. */
	assert(!change(UA_MKII_LINK, 1) && last_mask == 0x104);
	assert(rb[0] == 0x08000145 && rb[3] == 0x434d);
	fault = OK;
	assert(!change(UA_MKII_LINK, 0) && rb[0] == 0x08000041 && rb[3] == 0x434d);
	assert(s->verified == 10 && !s->invalid && writes == 60);

	/* In PREAMP mode the encoder may be on either strip. Only the
	 * operation ID may choose which relay changes.
	 */
	for (int selected = 0; selected < 2; selected++) {
		relay_runtime();
		rb[0] &= ~BIT(27);
		rb[3] = 0x434d | (selected ? BIT(28) : 0);
		readback();
		for (int ch = 0; ch < 2; ch++) {
			int source = UA_MKII_MICLINE1 + ch, pad = UA_MKII_MICPAD1 + ch;
			u32 bit = BIT(ch * 6);

			assert(!change(source, 0) && last_mask == bit && rb[0] == (0x41 ^ bit));
			/* No trusted binding is available in this older profile. */
			input_slots = BIT(ch);
			assert(change(source, 1) == -ESTALE);
			assert(!change(pad, 1) && last_mask == 2 * bit);
			assert(!change(pad, 0) && last_mask == 2 * bit);
			input_slots = 0;
			assert(!change(source, 1) && rb[0] == 0x41);
			assert(rb[2] == 0x10000 && UA_RB_SEL_INPUT(rb[3]) == (u32)selected);
		}
		assert(s->verified == 8 && !s->invalid && !sends);
	}

	ua_mixer_state_proc_read(&(struct snd_info_entry){ &unit }, NULL);

	/* A confirmed insert stays with its strip across both relay
	 * directions. A stale/pending owner cannot authorize the click. */
	for (int ch = 0; ch < 2; ch++) {
		int source = UA_MKII_MICLINE1 + ch;

		relay_runtime();
		host.mkii_live_inputs = host.mkii_live_direct = host.mkii_live_insert = true;
		input_slots = 3;
		binding[ch ^ 1] = 2;
		binding[ch] = -EAGAIN;
		assert(change(source, 0) == -ESTALE && !writes);
		binding[ch] = 1;
		assert(change(source, 0) == -ESTALE && !writes);
		binding[ch] = 2;
		host.mutex = 1;
		send_waits = 2;
		assert(change(source, 0) == -ESTALE && !writes && host.mutex);
		assert(send_waits == 22);
		host.mutex = 0;
		assert(change(UA_MKII_LINK, 1) == -ESTALE && !writes);
		/* Brief meter contention clears before a single publication. */
		host.mutex = 1;
		send_waits = 0;
		assert(!change(source, 0) && binding[ch] == 1 && binding[ch ^ 1] == 2);
		assert(send_waits == 2 && !host.mutex && s->published == 1 && writes == 6);
		assert(!change(source, 1) && binding[ch] == 2 && binding[ch ^ 1] == 2);
		assert(s->verified == 2 && !host.mutex && !s->invalid);
		fault = NO_ACK;
		assert(change(source, 0) < 0 && binding[ch] == 2 && !host.mutex && s->invalid);
		input_slots = 0;
	}

	/* Preserve the entire HP range, selector and peer MIC and PAD.
	 * Only the requested relay bit may reach the mailbox.
	 */
	for (int ch = 0; ch < 2; ch++) {
		u32 bit = BIT(6 * ch);
		int source = UA_MKII_MICLINE1 + ch, pad = UA_MKII_MICPAD1 + ch;

		for (u32 hp = 0; hp <= 192; hp++) {
			relay_runtime();
			rb[0] = BIT(27) | BIT(26) | bit | BIT(6 * (1 - ch) + 1);
			bench_hp(hp);
			u32 before = rb[0];
			assert(!change(source, 0) && last_mask == bit && rb[0] == (before ^ bit));
			input_slots = BIT(ch);
			assert(change(source, 1) == -ESTALE);
			assert(!change(pad, 1) && last_mask == 2 * bit && rb[0] == (before ^ (3 * bit)));
			assert(!change(pad, 0) && last_mask == 2 * bit && rb[0] == (before ^ bit));
			input_slots = 0;
			assert(!change(source, 1) && last_mask == bit && rb[0] == before);
			assert(s->verified == 4 && writes == 24 && !s->invalid && !sends);
			assert(rb[2] == (BIT(16) | (hp << 8)) && rb[3] == 0x1000434d && rb[6] == 0xc0000021);
		}
	}

	/* A selector change expires a stale click. After publication it
	 * cannot retarget the command or confirm the relay on its own. */
	relay_runtime();
	rb[0] &= ~BIT(27);
	readback();
	s64 stale[] = { UA_MKII_MICLINE1, 0, unit.mixer_rb_generation, now + NSEC_PER_SEC };
	rb[3] ^= BIT(28);
	readback();
	assert(ua_mkii_control_request(&unit, stale) == -ESTALE && !writes && !s->attempted);
	fault = SELECT_AFTER;
	assert(!change(UA_MKII_MICLINE2, 0) && !s->invalid && s->verified == 1);
	assert(rb[0] == 1 && UA_RB_SEL_INPUT(rb[3]) == 1);

	relay_runtime();
	rb[0] &= ~BIT(27);
	rb[3] &= ~BIT(28);
	readback();
	fault = SELECT_BLIP;
	assert(change(UA_MKII_MICLINE2, 0) == -ESTALE && !writes && !s->invalid);
	assert(ticks == 1 && !UA_RB_SEL_INPUT(rb[3]) && !s->published);

	for (int ch = 0; ch < 2; ch++) {
		int source = UA_MKII_MICLINE1 + ch, pad = UA_MKII_MICPAD1 + ch;

		for (int state = UA_MKII_CLOCK_PENDING; state <= UA_MKII_CLOCK_VERIFIED; state++) {
			relay_runtime();
			unit.mkii_clock = state;
			assert(change(source, 0) == -EPERM);
			rb[0] ^= BIT(ch * 6);
			readback();
			assert(change(source, 1) == -EPERM && change(pad, 1) == -EPERM);
			rb[0] ^= BIT(ch * 6 + 1);
			readback();
			assert(change(pad, 0) == -EPERM && !writes && !s->attempted && !sends);
		}
		assert(!change(UA_MKII_HP, 80));
		assert(!change(UA_MKII_GAIN1 + ch, 23));
		assert(!change(UA_MKII_HPF1 + ch, 1));
		assert(!change(UA_MKII_PHASE1 + ch, 1));

		relay_runtime();
		rb[0] ^= BIT(ch * 6);
		readback();
		fault = HP; /* A change before posting is a clean refusal. */
		assert(change(pad, 1) == -ESTALE && !s->attempted && !writes && !s->invalid);

		relay_runtime();
		bench_hp(140);
		fault = HP_AFTER;
		assert(!change(source, 0) && !s->invalid && s->verified == 1 && writes == 6);
		assert(UA_RB_HP1_VOLUME(rb[2]) == 141 && !UA_RB_PREAMP_MICLINE(rb[0], ch));

		relay_runtime();
		rb[0] ^= BIT(ch * 6);
		readback();
		fault = SELECT_AFTER;
		assert(!change(pad, 1) && !s->invalid && s->verified == 1);
		assert(!UA_RB_SEL_INPUT(rb[3]) && rb[0] & BIT(ch * 6 + 1));
	}
	relay_runtime();
	unit.mkii_clock = UA_MKII_CLOCK_VERIFIED;
	assert(!change(UA_MKII_LINK, 1) && !change(UA_MKII_LINK, 0));

	for (int ch = 0; ch < 2; ch++) {
#define REJECT_PAD(expr) do { relay_runtime(); rb[0] &= ~BIT(ch * 6); expr; readback(); \
	assert(change(UA_MKII_MICPAD1 + ch, 1) == -ESTALE && !writes && !s->attempted && !sends); } while (0)
		REJECT_PAD(rb[0] &= ~BIT((1 - ch) * 6); rb[2] |= 1);
		REJECT_PAD(rb[0] |= BIT(2) | BIT(8));
		REJECT_PAD(rb[0] |= BIT(3));
		REJECT_PAD(rb[0] |= BIT(9));
		REJECT_PAD(rb[0] |= BIT(24));
		REJECT_PAD(rb[0] |= BIT(26); rb[2] |= 1);
		REJECT_PAD(rb[0] &= ~BIT(27); rb[3] |= BIT(29));
		REJECT_PAD(rb[0] &= ~BIT(27); rb[2] |= 1);
		REJECT_PAD(rb[2] = 0);
		REJECT_PAD(rb[2] |= 1);
		REJECT_PAD(rb[2] |= 193 << 8);
		REJECT_PAD(rb[2] |= BIT(17));
		REJECT_PAD(rb[2] |= BIT(31));
		REJECT_PAD(rb[3] = 39 | (30 << 6)); /* 48 dB */
		REJECT_PAD(rb[3] = 30 | (39 << 6));
		REJECT_PAD(rb[6] |= BIT(8));
		REJECT_PAD(rb[6] |= BIT(28));
		REJECT_PAD(unit.audio.preamp[1].custom = true);
		REJECT_PAD(unit.audio.preamp[0].unison_owned = true);
		REJECT_PAD(routed = s->direct_mask = 2);
#undef REJECT_PAD
	}

	/* Legacy partial grants keep their existing independent PAD policy. */
	relay_runtime();
	mkii_preamp_edits = false;
	rb[0] &= ~BIT(0);
	bench_hp(80);
	assert(!change(UA_MKII_MICPAD1, 1));
}

/* The live insert uses these same gates. Every failure must describe the
 * original sample, including the two separate reads of RATE_INFO. */
static void receipt_samples(void)
{
	bool saw_dsp1 = false;

	for (unsigned int i = 0; i < ARRAY_SIZE(readiness); i++) {
		struct ua_mkii_check check = { .dsp = -1 };
		const char *reason;
		u32 reg = readiness[i].reg;

		source_runtime(3);
		fail_read = i + 1;
		fail_value = i == 1 ? 0x205 : U32_MAX;
		mutex_lock(&unit.lock);
		reason = ua_mkii_monitor_failure(&unit, false, &check);
		mutex_unlock(&unit.lock);
		assert(reason && !strcmp(reason, readiness[i].reason));
		assert(check.sampled && check.reg == reg && check.value == fail_value);
		assert(check.dsp == (reg >= 0x1000 ? 1 : reg >= 0x800 ? 0 : -1));
		saw_dsp1 |= reg == 0x1000;
		assert(check.dsp1_sampled == saw_dsp1);
		if (saw_dsp1)
			assert(check.dsp1_status == (reg == 0x1000 ? fail_value : 0x10000000));
		assert(reads == fail_read && !writes && !sends);
	}

	struct ua_mkii_check check = { .dsp = -1 };
	source_runtime(3);
	mutex_lock(&unit.lock);
	assert(!ua_mkii_monitor_failure(&unit, false, &check));
	mutex_unlock(&unit.lock);
	assert(!check.sampled && check.dsp1_sampled && check.dsp1_status == 0x10000000);
	assert(reads == ARRAY_SIZE(readiness) && !writes && !sends);
}

static void source_readiness(void)
{
	struct ua_mkii_monitor_state *s = &unit.mkii_monitor;
	const struct ua_mkii_preamp_failure *f = &s->preamp_failure;
	const unsigned int count = ARRAY_SIZE(readiness);
	const enum fault between[] = { CLAIM_ACK_WAIT, DIRECT_ACK_WAIT };

	/* A claim on input 2 or a route mismatch can be visible at a
	 * waiter wake without a new panel generation. Both preamps
	 * must stay free and both sends off for MIC 1.
	 */
	source_runtime(3);
	fault = CLAIM_WAIT;
	assert(change(UA_MKII_MICLINE1, 0) == -ESTALE && ticks == 1);
	assert(!writes && !s->attempted && !s->invalid && !f->reason && reads == count);
	for (unsigned int i = 0; i < ARRAY_SIZE(between); i++) {
		source_runtime(3);
		fault = between[i];
		assert(change(UA_MKII_MICLINE1, 0) == -EIO && ticks == 2);
		assert(s->invalid && s->published == 1 && !s->verified);
		assert(f->reason && !strcmp(f->reason, "eligibility") && f->error == -EIO);
		assert(f->generation == 4 && f->seq_wr == 11 && !f->moved);
		assert(change(UA_MKII_MICLINE1, 0) == -EIO);
		assert(writes == 3 && !sends && reads == 2 * count);
	}

	/* The first two checks precede publication. A preflight failure
	 * cannot leave a diagnostic for a command that was never posted.
	 */
	for (unsigned int i = 0; i < 2; i++) {
		source_runtime(3);
		fail_read = i * count + 2;
		fail_value = 0x205;
		assert(change(UA_MKII_MICLINE1, 0) == -ESTALE && !writes && !f->reason);
		assert(reads == fail_read && !s->attempted && !s->invalid);
	}
	for (unsigned int i = 0; i < count; i++) {
		source_runtime(3);
		flags_at = 5; /* Source still unchanged at first waiter sample. */
		fail_read = 2 * count + i + 1;
		fail_value = i == 1 ? 0x205 : U32_MAX;
		assert(change(UA_MKII_MICLINE1, 0) == -EIO && s->invalid);
		assert(s->published == 1 && !s->verified && ticks == 2);
		assert(f->generation == 5 && f->seq_wr == 12 && f->error == -EIO);
		assert(!(f->moved || f->xor0 || f->xor2 || f->xor3 || f->xor6));
		unit.mixer_rb_data[0] ^= BIT(0);
		readback();
		assert(change(UA_MKII_MICLINE1, 1) == -EIO);
		assert(f->reason && !strcmp(f->reason, readiness[i].reason));
		assert(reads == fail_read && writes == 6 && !sends);
	}
	/* A cached mismatch stops before reading the first geometry word. */
	source_runtime(3);
	fault = CACHED_GEOMETRY;
	assert(change(UA_MKII_MICLINE1, 0) == -EIO && reads == 2 * count + 5);
	assert(f->reason && !strcmp(f->reason, "dsp_cached_geometry"));
	/* A readable AX status still requires the existing DMA read. */
	source_runtime(3);
	fail_read = 3 * count - 1;
	fail_value = 15 | BIT(7);
	assert(change(UA_MKII_MICLINE1, 0) == -EIO && reads == 3 * count);
	assert(f->reason && !strcmp(f->reason, "ax_control"));
}

static void preamp_failure(void)
{
	const struct ua_mkii_preamp_failure *f = &unit.mkii_monitor.preamp_failure;
	struct snd_info_entry entry = { &unit };
	const struct {
		enum fault fault;
		const char *reason;
		int error;
	} cases[] = {
		{ BAD_STATUS, "status", 0 }, { BAD_AFTER, "words", 0 },
		{ HP_BLIP, "eligibility", 0 }, { STALE_SAMPLE, "stale", 0 },
		{ FROZEN_ACK, "stale", -ETIMEDOUT }, { DROP_WRITE, "waiter", -ETIMEDOUT },
		{ BUSY_AGAIN, "waiter", -EAGAIN }, { UNEXPECTED_SEQ, "waiter", -ESTALE },
		{ STOP_AT_FINAL_READ, "fence", -EIO },
	};

	for (unsigned int i = 0; i < ARRAY_SIZE(cases); i++) {
		source_runtime(3);
		fault = cases[i].fault;
		assert(change(UA_MKII_MICLINE1, 0) == -EIO && unit.mkii_monitor.invalid);
		assert(!strcmp(f->reason, cases[i].reason) && f->error == cases[i].error);
		assert(f->input == 1 && !f->pad && !f->target);
		if (cases[i].fault == BAD_STATUS)
			assert(f->generation == 4 && f->seq_wr == 11);
		if (cases[i].fault == HP_BLIP)
			assert(f->generation == 5 && f->xor2 == BIT(8));
		if (cases[i].fault == STOP_AT_FINAL_READ)
			assert(f->generation == 8 && f->moved && ticks == 5 && writes == 6);
	}

	source_runtime(3);
	unit.mixer_rb_data[0] &= ~BIT(6);
	readback();
	ua_mixer_state_proc_read(&entry, NULL);
	fault = PANEL_BLIP;
	assert(change(UA_MKII_MICLINE2, 1) == -EIO && writes == 6 && !sends);
	assert(unit.mkii_monitor.invalid && unit.mixer_rb_generation == 9);
	readback();
	ua_mixer_state_proc_read(&entry, NULL);
	unit.mixer_rb_data[38] = U32_MAX;
	readback();
	ua_mixer_state_proc_read(&entry, NULL);

	preamp_transition(3, 1, true, false);
	fault = TRANSITION_BLIP;
	assert(change(UA_MKII_MICPAD2, 0) == -EIO && writes == 6);
	assert(f->pad && f->input == 2 && !f->target && f->moved);
	assert(!strcmp(f->reason, "transition") && f->xor3 == BIT(13));
	readback();
	ua_mixer_state_proc_read(&entry, NULL);
}

static void panel_hp(u32 hp)
{
	unit.mixer_rb_data[0] |= BIT(26);
	unit.mixer_rb_data[2] = BIT(16) | (hp << 8);
	readback();
}

static void desktop_selection(void)
{
	struct ua_mkii_monitor_state *s = &unit.mkii_monitor;
	u32 *rb = unit.mixer_rb_data;
	const struct { u32 output, input; } choices[] = {
		{ BIT(27), 0 }, { BIT(27) | BIT(26), 1 },
		{ 0, 0 }, { 0, 1 }, { BIT(26), 0 }, { BIT(26), 1 },
	};

	for (unsigned int i = 0; i < ARRAY_SIZE(choices); i++) {
		s64 stale[] = { UA_MKII_GAIN1, 39, 0, 0 };
		u32 flags = 65 | choices[i].output, selection = choices[i].input << 28;

		runtime(1);
		panel_hp(0);
		panel_hp(24);
		assert(!change(UA_MKII_HP, 0));
		readback();
		assert(!change(UA_MKII_GAIN1, 38) && !change(UA_MKII_GAIN2, 39));
		stale[2] = unit.mixer_rb_generation;
		stale[3] = now + NSEC_PER_SEC;
		rb[0] = flags;
		rb[3] |= selection;
		readback();
		assert(ua_mkii_control_request(&unit, stale) == -ESTALE);
		check_line(39, 40);
		assert(s->hp_ceiling == 24);
		for (int ch = 0; ch < 2; ch++) {
			assert(!change(UA_MKII_GAIN1 + ch, 39 + ch));
			assert(!change(UA_MKII_HPF1 + ch, 1));
			assert(!change(UA_MKII_PHASE1 + ch, 1));
			assert(!change(UA_MKII_HPF1 + ch, 0));
			assert(!change(UA_MKII_PHASE1 + ch, 0));
		}
		assert(!change(UA_MKII_HP, 12) && !change(UA_MKII_HP, 24));
		assert(change(UA_MKII_HP, 25) == -ERANGE);
		assert(change(UA_MKII_DIRECT1, 1) == -ESTALE && !sends);
		assert(!change(UA_MKII_HP, 0));
		assert(!change(UA_MKII_DIRECT1, 1));
		assert(!s->hp_ceiling && !s->hp_zero);
		bench_hp(12);
		assert(!change(UA_MKII_DIRECT1, 0) && sends == 2);
		readback();
		assert(!change(UA_MKII_MUTE, 0) && !change(UA_MKII_LEVEL, 12));
		assert(!change(UA_MKII_DIM, 1) && !change(UA_MKII_DIM, 0));
		assert(!change(UA_MKII_MONO, 1) && !change(UA_MKII_MONO, 0));
		assert(!change(UA_MKII_MUTE, 1) && !change(UA_MKII_LEVEL, 0));
		assert(rb[0] == flags && rb[3] == (selection | 30 | (31 << 6)));
		assert(rb[2] == (BIT(16) | (12 << 8)));
	}

	/* An inactive HP bit cannot authorize an upward move. */
	runtime(1);
	bench_hp(0);
	rb[0] = 65 | BIT(26);
	bench_hp(20);
	assert(!s->hp_ceiling && change(UA_MKII_HP, 21));
	rb[0] |= BIT(27);
	readback();
	assert(!s->hp_ceiling);
	panel_hp(24);
	rb[0] &= ~BIT(26);
	bench_hp(12);
	assert(s->hp_ceiling == 12 && change(UA_MKII_HP, 13));
	fault = DIRECT_BLIP;
	assert(change(UA_MKII_HP, 0) == -ESTALE && !writes);

	for (u32 invalid = 2; invalid <= 7; invalid++) {
		runtime(1);
		rb[0] &= ~BIT(27);
		rb[3] |= invalid << 28;
		bench_hp(0);
		assert(change(UA_MKII_GAIN1, 38) && change(UA_MKII_MUTE, 0));
		assert(change(UA_MKII_DIRECT2, 1) && !sends);
		bench_hp(12);
		assert(change(UA_MKII_HP, 0) && !writes);
	}
	runtime(1);
	bench_hp(0);
	fault = FOCUS_BLIP;
	assert(change(UA_MKII_GAIN1, 38) == -ESTALE && !writes && !s->invalid);
	runtime(1);
	rb[0] &= ~BIT(27);
	bench_hp(0);
	fault = SELECT_AFTER;
	assert(change(UA_MKII_GAIN2, 39) == -EIO && writes == 14 && s->invalid);
	assert(!s->verified && change(UA_MKII_GAIN2, 40));
}

static void headphones(void)
{
	struct ua_mkii_monitor_state *s = &unit.mkii_monitor;
	u32 *rb = unit.mixer_rb_data;
	const u32 monitors[] = { BIT(16), 136 };

	for (unsigned int i = 0; i < ARRAY_SIZE(monitors); i++) {
		runtime(2);
		panel_monitor(monitors[i]);
		assert(!change(UA_MKII_HP, 0) && last_mask == 0xff00);
		assert(change(UA_MKII_HP, 13) && !change(UA_MKII_HP, 12));
		assert(change(UA_MKII_HP, 13) && !change(UA_MKII_HP, 0));
		assert(!change(UA_MKII_HP, 1) && change(UA_MKII_HP, 2));
		assert(rb[2] == (monitors[i] | BIT(8)) && writes == 24);
		panel_monitor(monitors[i] | BIT(17));
		assert(change(UA_MKII_HP, 0));
		panel_monitor(monitors[i] | BIT(31));
		assert(change(UA_MKII_HP, 0));
	}
	runtime(2);
	panel_monitor(135);
	assert(change(UA_MKII_HP, 0));
	panel_monitor(BIT(16) | 136);
	assert(change(UA_MKII_HP, 0));
	panel_hp(100);
	assert(change(UA_MKII_HP, 0) && !writes);

	runtime(1);
	panel_hp(155);
	assert(change(UA_MKII_HP, 149) && !change(UA_MKII_HP, 100));
	panel_hp(110); /* Physical movement before zero grants nothing. */
	assert(!s->hp_ceiling && change(UA_MKII_HP, 111));
	panel_hp(0);
	assert(change(UA_MKII_HP, 1));
	panel_hp(170);
	assert(s->hp_ceiling == 148 && !change(UA_MKII_HP, 136));
	readback();
	assert(s->hp_ceiling == 148 && !change(UA_MKII_HP, 148));
	assert(!change(UA_MKII_HP, 0));
	readback();
	assert(s->hp_ceiling == 148 && change(UA_MKII_HP, 13) && !change(UA_MKII_HP, 12));
	panel_hp(9); /* A physical reduction lowers the bound, including at zero. */
	assert(s->hp_ceiling == 9 && !change(UA_MKII_HP, 4));
	assert(change(UA_MKII_HP, 10) && !change(UA_MKII_HP, 9));
	panel_hp(0);
	assert(!s->hp_ceiling && change(UA_MKII_HP, 1));

#define REVOKE(expr) do { runtime(1); panel_hp(0); panel_hp(24); \
	assert(s->hp_ceiling == 24); expr; readback(); assert(!s->hp_ceiling); \
	panel_hp(12); assert(!s->hp_ceiling && change(UA_MKII_HP, 13) && !writes); } while (0)
	REVOKE(rb[0] &= ~BIT(27); rb[3] |= BIT(29));
	REVOKE(rb[2] |= BIT(17));
	REVOKE(rb[2] |= BIT(31));
	REVOKE(rb[2] |= 137);
	REVOKE(rb[2] = 135 | (20 << 8)); /* both moved on one sample */
	REVOKE(rb[38] = U32_MAX);
	REVOKE(rb[2] |= 255 << 8);
	REVOKE(routed = s->direct_mask = 2);
	REVOKE(unit.audio.transport_gen++);
	REVOKE(unit.audio.mkii_stops++);
	REVOKE(unit.audio.clock_lock_changes++);
	REVOKE(unit.audio.running_subs = 1);
	REVOKE(unit.mixer_ready = false);
	REVOKE(now += 200 * NSEC_PER_MSEC);
#undef REVOKE
	runtime(1);
	panel_hp(0);
	panel_hp(24);
	mutex_lock(&unit.lock);
	assert(ua_mkii_hp_ceiling(&unit) == 24);
	now += 200 * NSEC_PER_MSEC;
	assert(!ua_mkii_hp_ceiling(&unit));
	ua_mkii_monitor_readback(&unit, 0); /* Failed status read. */
	assert(!s->hp_ceiling && !s->hp_zero && !s->sample_ns);
	mutex_unlock(&unit.lock);
	runtime(1);
	panel_hp(0);
	panel_hp(24);
	assert(!change(UA_MKII_HP, 12));
	ticks = 0;
	fault = DIRECT_BLIP;
	assert(change(UA_MKII_HP, 24) == -ESTALE && !s->hp_ceiling && writes == 6);
	runtime(1);
	panel_hp(0);
	panel_hp(24);
	fault = BAD_BEFORE;
	assert(change(UA_MKII_HP, 12) == -ESTALE && !s->hp_ceiling && !writes);
	runtime(1);
	panel_hp(0);
	panel_hp(24);
	fault = WRONG_MUTE;
	assert(change(UA_MKII_HP, 12) == -EIO && !s->hp_ceiling && s->invalid);
}

static void live_headphones(void)
{
	struct ua_mkii_monitor_state *s = &unit.mkii_monitor;
	u32 *rb = unit.mixer_rb_data;
	s64 stale[] = { UA_MKII_HP, 24, 0, 0 };

	runtime(1);
	panel_monitor(136); /* No unmute at zero yet. */
	rb[0] |= BIT(26);
	readback();
	assert(change(UA_MKII_HP, 12) && !writes);

	for (u32 mon = 0; mon <= 148; mon++) {
		runtime(1);
		panel_monitor(0);
		panel_monitor(mon);
		rb[0] |= BIT(26);
		readback();
		if (!mon || mon > 136) {
			assert(change(UA_MKII_HP, 0) && !writes);
			continue;
		}
		/* Attenuation needs no calibration. Restore requires a new
		 * physical HP turn after zero, without moving MON.
		 */
		assert(!change(UA_MKII_HP, 0) && rb[2] == mon && last_mask == 0xff00);
		assert(change(UA_MKII_HP, 1));
		rb[2] |= 24 << 8;
		readback();
		assert(s->hp_ceiling == 24);
		assert(!change(UA_MKII_HP, 12) && rb[2] == (mon | (12 << 8)));
		assert(change(UA_MKII_HP, 25) && !change(UA_MKII_HP, 24));
		assert(rb[2] == (mon | (24 << 8)) && last_mask == 0xff00);
		assert(!change(UA_MKII_LEVEL, 0) && !change(UA_MKII_MUTE, 1));
		assert(s->hp_ceiling == 24 && UA_RB_HP1_VOLUME(rb[2]) == 24);
	}

	/* Calibrate once. Switching the hardware knob and changing MON do
	 * not touch HP. A stale offer cannot survive any of those moves.
	 */
	runtime(1);
	panel_hp(0);
	panel_hp(24);
	assert(!change(UA_MKII_HP, 12));
	rb[0] &= ~BIT(27); /* select input 2 */
	rb[3] |= BIT(28);
	readback();
	assert(!change(UA_MKII_MUTE, 0));
	assert(!change(UA_MKII_LEVEL, 12));
	stale[2] = unit.mixer_rb_generation;
	assert(!change(UA_MKII_LEVEL, 24));
	assert(!change(UA_MKII_MUTE, 1));
	assert(s->hp_ceiling == 24 && change(UA_MKII_HP, 24));
	mutex_lock(&unit.lock);
	assert(!ua_mkii_hp_ceiling(&unit)); /* hidden at muted nonzero MON */
	mutex_unlock(&unit.lock);
	assert(!change(UA_MKII_MUTE, 0));
	rb[2] = (12 << 8) | 12;
	readback();
	stale[3] = now + NSEC_PER_SEC;
	assert(ua_mkii_control_request(&unit, stale) == -ESTALE);
	assert(s->hp_ceiling == 24 && !change(UA_MKII_HP, 24));
	assert(rb[2] == ((24 << 8) | 12) && change(UA_MKII_HP, 25));
	assert(!change(UA_MKII_HP, 12));
	assert(!change(UA_MKII_LEVEL, 0) && change(UA_MKII_HP, 24));
	assert(!change(UA_MKII_MUTE, 1) && !change(UA_MKII_HP, 24));
	assert(rb[2] == (BIT(16) | (24 << 8)));

	/* A software reduction to zero preserves a learned maximum.
	 * A physical turn to zero removes it, even across a MON change.
	 */
	assert(!change(UA_MKII_HP, 0));
	assert(!change(UA_MKII_MUTE, 0) && !change(UA_MKII_LEVEL, 12));
	assert(!change(UA_MKII_HP, 12));
	rb[0] |= BIT(26) | BIT(27);
	rb[2] = 12;
	readback();
	assert(!change(UA_MKII_LEVEL, 24));
	assert(!s->hp_ceiling && change(UA_MKII_HP, 1));

	/* Both endpoints are valid for HP on their own. A simultaneous
	 * change cannot authorize a larger limit or keep the old one.
	 */
	rb[2] = 136;
	readback();
	rb[2] |= 24 << 8;
	readback();
	assert(s->hp_ceiling == 24 && s->resume_level == 136);
	rb[2] = 135 | (30 << 8);
	readback();
	assert(!s->hp_ceiling && !s->hp_zero && change(UA_MKII_HP, 31));

	/* A physical turn away and back between command polls still
	 * invalidates a MON transaction that's already been published.
	 */
	runtime(1);
	panel_hp(0);
	panel_hp(24);
	fault = HP_BLIP;
	assert(change(UA_MKII_MUTE, 0) == -EIO);
	assert(s->invalid && s->published == 1 && !s->verified);
	assert(!s->hp_ceiling && !s->hp_zero);

	/* Moving HP while hidden invalidates the previous user limit.
	 * A return to a legal MON position cannot resurrect it.
	 */
	runtime(1);
	panel_hp(0);
	panel_hp(24);
	rb[2] = 24 << 8;
	readback();
	assert(s->hp_ceiling == 24 && change(UA_MKII_HP, 12));
	rb[2] = 23 << 8;
	readback();
	rb[2] |= 135;
	readback();
	assert(!s->hp_ceiling && !s->hp_zero);
	assert(!change(UA_MKII_HP, 12) && change(UA_MKII_HP, 13));
	for (u32 bit = 16; bit <= 17; bit++) {
		rb[2] = BIT(bit) | (12 << 8) | 135;
		readback();
		assert(change(UA_MKII_HP, 0));
	}
	rb[2] = BIT(31) | (12 << 8) | 135;
	readback();
	assert(change(UA_MKII_HP, 0));
	rb[2] = (12 << 8) | 135;
	routed = s->direct_mask = 1;
	readback();
	assert(change(UA_MKII_HP, 0));
}

static void live_effect(unsigned int mode, int id)
{
	struct ua_mkii_monitor_state *s = &unit.mkii_monitor;
	int other = id == UA_MKII_DIM ? UA_MKII_MONO : UA_MKII_DIM;
	u32 bit = id == UA_MKII_DIM ? BIT(31) : BIT(17);
	const u32 mute = BIT(16), hp = 155 << 8;
	s64 stale[] = { id, 1, 0, NSEC_PER_SEC };

	runtime(mode);
	panel_monitor(bit);
	assert(!s->unmuted_at_zero && change(id, 0));
	panel_monitor(1);
	assert(!s->resume_level && change(id, 1));
	panel_monitor(0);
	assert(s->unmuted_at_zero && change(id, 1));
	panel_monitor(137);
	assert(s->resume_level == 137 && change(id, 1));
	panel_monitor(136);
	stale[2] = unit.mixer_rb_generation;
	panel_monitor(136 | mute);
	assert(change(id, 1));
	panel_monitor(136);
	assert(ua_mkii_control_request(&unit, stale) == -ESTALE);
	assert(change(id, 2) && !writes);
	assert(!change(id, 1) && unit.mixer_rb_data[2] == (hp | bit | 136));
	assert(change(other, 1) && change(other, 0) && change(UA_MKII_LEVEL, 137));
	assert(change(UA_MKII_HP, 12) && change(UA_MKII_HPF1, 1));
	assert(!change(id, 0) && unit.mixer_rb_data[2] == (hp | 136));
	assert(writes == 12 && !sends);

	assert(!change(UA_MKII_LEVEL, 1) && !change(id, 1));
	panel_monitor(bit | 12);
	assert(s->resume_level == 1 && change(id, 0));
	assert(!change(UA_MKII_MUTE, 1) && change(UA_MKII_MUTE, 0));
	assert(change(id, 0) && change(UA_MKII_LEVEL, 13));
	assert(!change(UA_MKII_LEVEL, 1) && !change(id, 0));
	assert(unit.mixer_rb_data[2] == (hp | mute | 1));
	assert(!change(UA_MKII_MUTE, 0));

	panel_monitor(136);
	assert(!change(id, 1) && !change(UA_MKII_LEVEL, 120));
	panel_monitor(bit | 121);
	assert(s->resume_level == 120 && change(id, 0));
	assert(!change(UA_MKII_LEVEL, 119) && !change(id, 0));
	panel_monitor(bit | 192);
	assert(!change(UA_MKII_MUTE, 1) && !change(UA_MKII_LEVEL, 148));
	assert(!s->resume_level && change(id, 0));

	/* A physical combination can be cleared one bit at a time at park. */
	panel_monitor(BIT(31) | BIT(17) | 1);
	assert(change(id, 0) && !change(UA_MKII_LEVEL, 0) && change(id, 0));
	assert(!change(UA_MKII_MUTE, 1) && change(UA_MKII_DIRECT1, 1));
	assert(!change(id, 0) && !change(other, 0));
	assert(unit.mixer_rb_data[2] == (hp | mute) && !sends);
	if (mode == 1)
		bench_hp(0);
	assert(!change(UA_MKII_DIRECT1, 1));
	panel_monitor(1);
	assert(change(id, 1));
	panel_monitor(1 | bit);
	assert(change(id, 0));
	panel_monitor(mute | bit);
	assert(change(id, 0));
}

static void effect_faults(unsigned int mode)
{
	const enum fault failures[] = { KNOB, CLOCK_RELOCK, XRUN, DROP_WRITE,
		WRONG_MUTE, COLLATERAL, STOP_AT_FINAL_READ };

	for (unsigned int i = 0; i < ARRAY_SIZE(failures); i++) {
		runtime(mode);
		panel_monitor(0);
		panel_monitor(136);
		fault = failures[i];
		assert(change(UA_MKII_DIM, 1) == (fault == KNOB ? -ESTALE : -EIO));
		assert(!!writes == (fault >= NO_ACK));
		assert(unit.mkii_monitor.invalid == (fault != KNOB));
		assert(!unit.mkii_monitor.verified && !unit.mixer_mask[2]);
	}
}

static void invalid_readback(void)
{
	static const unsigned int fields[] = { 0, 2, 3, 6, 38, 39 };
	struct ua_mkii_monitor_state *s = &unit.mkii_monitor;
	u32 *rb = unit.mixer_rb_data;

	/* A bad sample can disappear between two command polls. */
	runtime(1);
	fault = BAD_BEFORE;
	assert(change(UA_MKII_MUTE, 0) == -ESTALE && !s->invalid && !writes);
	readback();
	assert(!change(UA_MKII_MUTE, 0));
	runtime(1);
	fault = BAD_AFTER;
	assert(change(UA_MKII_MUTE, 0) == -EIO && s->invalid && writes);
	assert(change(UA_MKII_MUTE, 0) && !s->verified && s->invalid);

	for (unsigned int i = 0; i < ARRAY_SIZE(fields); i++) {
		s64 stale[] = { UA_MKII_MUTE, 0, 0, NSEC_PER_SEC };
		u32 field = fields[i], good;

		runtime(1);
		stale[2] = unit.mixer_rb_generation;
		good = rb[field];
		rb[2] &= ~BIT(16);
		rb[field] = field == 2 ? 193 << 8 : U32_MAX;
		readback();
		assert(!s->unmuted_at_zero && !s->resume_level && !s->sample_ns);
		assert(change(UA_MKII_MUTE, 0) == -ESTALE && !writes);
		rb[field] = good;
		panel_monitor(BIT(16));
		assert(ua_mkii_control_request(&unit, stale) == -ESTALE && !writes);
		assert(!change(UA_MKII_MUTE, 0) && s->unmuted_at_zero);

		panel_monitor(24);
		assert(s->resume_level == 24);
		rb[field] = U32_MAX;
		if (field != 2)
			rb[2] = 128;
		readback();
		assert(s->resume_level == 24);
		rb[field] = good;
		panel_monitor(BIT(16) | 128);
		assert(change(UA_MKII_MUTE, 0) == -EPERM);
	}
}

static void controls(void)
{
	struct ua_mkii_monitor_state *s = &unit.mkii_monitor;
	u32 *rb = unit.mixer_rb_data;
	s64 stale[] = { UA_MKII_MUTE, 0, 2, NSEC_PER_SEC };

	invalid_readback();
	runtime(0);
	assert(change(UA_MKII_LEVEL, 12));
	runtime(1);
	unit.audio.transport_gen++;
	assert(change(UA_MKII_MUTE, 0) && !writes);
	runtime(1);
	unit.audio.clock_lock_changes += 2;
	assert(change(UA_MKII_MUTE, 0) && !writes);
	runtime(1);
	unit.audio.mkii_stops++;
	assert(change(UA_MKII_DIRECT1, 1) && !sends);
	runtime(1);
	assert(request(0) && ua_mkii_direct_request(&unit, 0, true, now + NSEC_PER_SEC));
	assert(change(0, 0) && change(-1, 0) && change(UA_MKII_PHASE2 + 1, 0));
	assert(change(UA_MKII_MUTE, 2) && change(UA_MKII_MUTE, -(1LL<<32)));
	assert(change(UA_MKII_LEVEL, (1LL<<32) + 10) && change(UA_MKII_LEVEL, -1));
	assert(change(UA_MKII_LEVEL, 13) && change(UA_MKII_LEVEL, 149));
	assert(change(UA_MKII_LEVEL, 0) && change(UA_MKII_MUTE, 1));
	assert(change(UA_MKII_DIRECT1, 2) && change(UA_MKII_DIRECT2, 0));
	for (int op = UA_MKII_DIM; op <= UA_MKII_PHASE2; op++)
		assert(change(op, 1));
	assert(!s->attempted && !writes && !sends);
	rb[2] ^= 1;
	readback();
	rb[2] ^= 1;
	readback();
	assert(ua_mkii_control_request(&unit, stale) && !writes);
	stale[2] = unit.mixer_rb_generation + 1;
	assert(ua_mkii_control_request(&unit, stale) && !writes);
	stale[2]--;
	stale[3] = now;
	assert(ua_mkii_control_request(&unit, stale) && !writes);
	assert(change(UA_MKII_LEVEL, 1));
	rb[2] |= 8;
	readback();
	assert(change(UA_MKII_MUTE, 0));
	assert(!change(UA_MKII_LEVEL, 0));
	assert(!change(UA_MKII_MUTE, 0));
	rb[3] = 0; /* A low LINE gain is valid for desktop monitor changes. */
	readback();
	assert(!change(UA_MKII_LEVEL, 12) && UA_RB_MON_VOLUME(rb[2]) == 12);
	assert(change(UA_MKII_DIRECT2, 1) && !sends);
	for (int i = 24; i <= 144; i += 12)
		assert(!change(UA_MKII_LEVEL, i));
	assert(!change(UA_MKII_LEVEL, 148));
	assert(!change(UA_MKII_MUTE, 1));
	assert(!change(UA_MKII_MUTE, 0) && !UA_RB_MON_MUTE(rb[2]));
	assert(!change(UA_MKII_MUTE, 1));
	assert(!change(UA_MKII_LEVEL, 136));
	assert(change(UA_MKII_LEVEL, 137));
	assert(!change(UA_MKII_MUTE, 0));
	assert(!change(UA_MKII_LEVEL, 0) && !UA_RB_MON_MUTE(rb[2]));
	assert(change(UA_MKII_DIRECT1, 1));
	assert(!change(UA_MKII_MUTE, 1));
	assert(change(UA_MKII_DIRECT1, 1) == -ESTALE && !sends);
	bench_hp(0);
	assert(!change(UA_MKII_DIRECT1, 1) && routed == 1);
	/* Pre-submission refusal permits another fresh user request. */
	assert(change(UA_MKII_DIRECT2, 1) == -ESTALE && sends == 1 && !s->invalid);
	rb[0] |= BIT(26);
	bench_hp(1);
	assert(change(UA_MKII_DIRECT2, 1) == -ESTALE && sends == 1 && !s->invalid);
	bench_hp(0);
	assert(!change(UA_MKII_DIRECT2, 1) && routed == 3);
	bench_hp(155);
	assert(!change(UA_MKII_MUTE, 0));
	assert(!change(UA_MKII_LEVEL, 12) && routed == 3);
	assert(!change(UA_MKII_LEVEL, 0));
	assert(!change(UA_MKII_MUTE, 1));
	assert(!change(UA_MKII_DIRECT1, 0) && routed == 2);
	readback();
	assert(!change(UA_MKII_DIRECT2, 0) && !routed);
	assert(s->verified > 4 && s->verified == s->attempted && s->published == s->verified);
	assert(UA_RB_HP1_VOLUME(rb[2]) == 155 && writes == (int)s->verified * 6);

	runtime(2);
	assert(!change(UA_MKII_DIRECT1, 1));
	readback();
	assert(change(UA_MKII_HP, 22) && change(UA_MKII_HPF2, 1));
	assert(!change(UA_MKII_DIRECT1, 0));
	readback();
	assert(!change(UA_MKII_MUTE, 0));
	assert(change(UA_MKII_HP, 22) && change(UA_MKII_DIM, 1));
	assert(!change(UA_MKII_MUTE, 1));
	assert(!change(UA_MKII_LEVEL, 1));
	assert(change(UA_MKII_MONO, 1) && change(UA_MKII_GAIN1, 38));
	assert(!change(UA_MKII_LEVEL, 0));
	assert(!change(UA_MKII_HP, 148) && UA_RB_HP1_VOLUME(rb[2]) == 148);
	assert(!change(UA_MKII_HP, 12) && change(UA_MKII_HP, 13));
	assert(!change(UA_MKII_DIM, 1) && UA_RB_MON_DIM(rb[2]));
	assert(!change(UA_MKII_MONO, 1) && UA_RB_MON_MONO(rb[2]));
	assert(change(UA_MKII_MUTE, 0) && change(UA_MKII_DIRECT2, 1));
	assert(!change(UA_MKII_DIM, 0) && !change(UA_MKII_MONO, 0));
	assert(rb[2] == (BIT(16) | (12 << 8)));
	assert(change(UA_MKII_GAIN1, 37) && change(UA_MKII_GAIN2, 48));
	assert(!change(UA_MKII_GAIN1, 38) && !change(UA_MKII_GAIN2, 41));
	assert(rb[3] == (29 | (32 << 6)) && accepted[16] == (28 | (31 << 8)));
	assert(accepted[16] == accepted[17]);
	for (int i = 0; i < 2; i++) {
		u32 old = rb[0];
		int before = writes;

		/* Old clients must not turn a PAD command into a different write. */
		assert(change(10 + i, 1) == -EINVAL && change(10 + i, 0) == -EINVAL);
		assert(writes == before && rb[0] == old);
		assert(UA_MKII_HPF1 == 12 && UA_MKII_PHASE1 == 14);
		assert(!change(UA_MKII_HPF1 + i, 1) && UA_RB_PREAMP_LOWCUT(rb[0], i));
		assert(!change(UA_MKII_PHASE1 + i, 1) && UA_RB_PREAMP_PHASE(rb[0], i));
		assert(!change(UA_MKII_PHASE1 + i, 0));
		assert(!change(UA_MKII_HPF1 + i, 0) && rb[0] == old);
	}
	runtime(2);
	deny_index = 16; /* GainB conflict after staging GainC and GainA. */
	assert(change(UA_MKII_GAIN2, 41) && !writes && !unit.mixer_dirty);
	for (int i = 0; i < 38; i++)
		assert(!unit.mixer_mask[i] && !unit.mixer_val[i]);
	assert(!s->invalid && change(UA_MKII_MUTE, 0));
	deny_index = -1;
	readback();
	assert(!change(UA_MKII_GAIN2, 41));
	runtime(1);
	stale[2] = unit.mixer_rb_generation;
	stale[3] = now + NSEC_PER_SEC;
	rb[0] |= BIT(26);
	readback();
	assert(ua_mkii_control_request(&unit, stale) == -ESTALE && !s->invalid && !writes);
	rb[0] &= ~BIT(26);
	readback();
	assert(!change(UA_MKII_MUTE, 0));
	runtime(1);
	fault = KNOB;
	assert(change(UA_MKII_MUTE, 0) == -ESTALE && !s->invalid && !writes);
	fault = OK;
	rb[2] = BIT(16);
	readback();
	assert(!change(UA_MKII_MUTE, 0));
	rb[2] = 192;
	readback();
	assert(!change(UA_MKII_MUTE, 1));
	assert(change(UA_MKII_MUTE, 0));
	assert(!change(UA_MKII_LEVEL, 148));
	runtime(2);
	fault = COLLATERAL;
	assert(change(UA_MKII_HPF2, 1) == -EIO && s->invalid && !s->verified);
	assert(change(UA_MKII_HPF2, 0));
	runtime(1);
	fault = DROP_WRITE;
	assert(change(UA_MKII_MUTE, 0) && s->invalid && !s->verified);
	runtime(1);
	bench_hp(0);
	fault = NO_ACK;
	assert(change(UA_MKII_DIRECT1, 1) == -EIO && sends == 1 && s->invalid);
	runtime(2);
	rb[0] |= BIT(3);
	readback();
	assert(change(UA_MKII_HP, 120) && !writes);
}

static void monitor_encoding(void)
{
	struct ua_mkii_setting field;

	runtime(3);
	mutex_lock(&unit.lock);
	/* Cache-only, unknown, rejected, kind-gated and out-of-range. */
	assert(!ua_monitor_set_param(&unit, 0, UA_MON_PARAM_DSP_SPANNING, 1));
	assert(!ua_monitor_set_param(&unit, 0, 0, 1));
	assert(ua_monitor_set_param(&unit, 0, 0x09, 1) == -EINVAL);
	assert(ua_monitor_set_param(&unit, 0, UA_MON_PARAM_MONO, 1) == -EINVAL);
	assert(ua_monitor_set_param(&unit, 0, 0x8b, 1) == -EINVAL);
	assert(!unit.mixer_dirty);

	assert(!ua_monitor_set_param(&unit, 1, UA_MON_PARAM_LEVEL, 0x1c0));
	assert(!ua_monitor_set_param(&unit, 1, UA_MON_PARAM_HP1_VOL, 0x17f));
	assert(!ua_monitor_set_param(&unit, 0, UA_MON_PARAM_DIM, 2));
	assert(unit.mixer_mask[2] == (BIT(31) | 0xffff));
	assert(unit.mixer_val[2] == (BIT(31) | 0x7fc0));
	mutex_unlock(&unit.lock);

	runtime(3);
	mutex_lock(&unit.lock);
	for (u32 v = 0; v <= 3; v++) {
		u32 bits = ((v & 2) ? BIT(16) : 0) | ((v & 1) ? BIT(17) : 0);

		assert(!ua_monitor_set_param(&unit, 0, UA_MON_PARAM_MUTE, v));
		assert(unit.mixer_mask[2] == (BIT(16) | BIT(17)) && unit.mixer_val[2] == bits);
		assert(ua_mkii_control_batch(&unit, UA_MKII_MUTE, v >> 1, &field) == 1);
		assert(field.index == 2 && field.mask == BIT(16) && field.value == (bits & BIT(16)));
		assert(ua_mkii_control_batch(&unit, UA_MKII_MONO, v & 1, &field) == 1);
		assert(field.index == 2 && field.mask == BIT(17) && field.value == (bits & BIT(17)));
	}
	collision = true;
	assert(ua_monitor_set_param(&unit, 1, UA_MON_PARAM_LEVEL, 192) == -EBUSY);
	mutex_unlock(&unit.lock);
}

static void desktop_mixer(void)
{
	struct ua_mkii_monitor_state *s = &unit.mkii_monitor;
	u32 *rb = unit.mixer_rb_data;
	u32 selections[] = { BIT(27), BIT(27) | BIT(26), 0, 0 };
	u32 sources[] = { 65, BIT(3) | BIT(9) | 0x104, BIT(24) | 65, BIT(0) };
	s64 stale[] = { UA_MKII_LEVEL, 192, 0, NSEC_PER_SEC };

	/* A physical turn above the old limit and a second one during
	 * mute must never force an app level, unmute or effect change.
	 */
	runtime(3);
	panel_monitor(156);
	panel_monitor(BIT(16) | 118);
	assert(!change(UA_MKII_LEVEL, 192));
	assert(rb[2] == (BIT(16) | (155 << 8) | 192));
	assert(!change(UA_MKII_LEVEL, 0) && !change(UA_MKII_LEVEL, 118));
	assert(!change(UA_MKII_MUTE, 0) && rb[2] == ((155 << 8) | 118));

	for (unsigned i = 0; i < 4; i++) {
		runtime(3);
		rb[0] = selections[i] | sources[i];
		rb[3] = 56 | (56 << 6) | (i == 3 ? BIT(28) : 0);
		rb[6] = (i << 28) | BIT(8);
		rb[2] = 156 | (170 << 8) | BIT(16) | BIT(17);
		readback();
		for (unsigned mask = 0; mask <= 3; mask++) {
			/* Exercise every send combination with real DSP commands. */
			for (int ch = 0; ch < 2; ch++) {
				if ((mask ^ routed) & BIT(ch)) {
					u32 old = rb[2];

					assert(!change(UA_MKII_DIRECT1 + ch, !!(mask & BIT(ch))));
					assert(rb[2] == old);
					readback();
				}
			}
			assert(!change(UA_MKII_DIM, 1) && last_mask == BIT(31));
			assert(!change(UA_MKII_HP, 158) && last_mask == 0xff00);
			assert(rb[2] == (156 | (158 << 8) | BIT(16) | BIT(17) | BIT(31)));
			assert(!change(UA_MKII_HP, 0) && !change(UA_MKII_HP, 192));
			assert(!change(UA_MKII_LEVEL, 192) && last_mask == 0xff);
			assert(!change(UA_MKII_MUTE, 0) && last_mask == BIT(16));
			assert(!change(UA_MKII_MONO, 0) && last_mask == BIT(17));
			assert(!change(UA_MKII_MONO, 1) && !change(UA_MKII_DIM, 0));
			assert(rb[2] == (192 | (192 << 8) | BIT(17)));
			assert(!change(UA_MKII_LEVEL, 156) && !change(UA_MKII_HP, 170));
			assert(!change(UA_MKII_MUTE, 1));
			assert(routed == mask && s->verified == s->attempted && !s->invalid);
		}
		assert(!change(UA_MKII_MUTE, 0) && !change(UA_MKII_DIM, 1));
		assert(!change(UA_MKII_DIRECT1, 0) && routed == 2);
		assert(rb[0] == (selections[i] | sources[i]));
	}

	runtime(3);
	assert(change(UA_MKII_LEVEL, 193) && change(UA_MKII_HP, -1));
	assert(change(UA_MKII_HP, (1LL << 32) + 10) && change(UA_MKII_MUTE, 2));
	assert(change(UA_MKII_DIRECT1, 2) && change(UA_MKII_MONO, 2));
	assert(change(UA_MKII_DIM, 2) && change(10, 0) && change(11, 0));
	for (int op = UA_MKII_MICLINE1; op <= UA_MKII_LINK; op++)
		assert(change(op, 0) && change(op, 1));
	assert(!s->attempted && !writes && !sends);
	stale[2] = unit.mixer_rb_generation;
	rb[0] ^= BIT(26);
	readback();
	rb[0] ^= BIT(26);
	readback();
	assert(ua_mkii_control_request(&unit, stale) == -ESTALE && !writes);
	stale[2] = unit.mixer_rb_generation;
	routed = 1;
	readback();
	routed = 0;
	readback();
	assert(ua_mkii_control_request(&unit, stale) == -ESTALE && !writes);
	fault = DIRECT_BLIP;
	assert(change(UA_MKII_HP, 192) == -ESTALE && !writes && !s->invalid);
}

static void desktop_races(void)
{
	struct ua_mkii_monitor_state *s = &unit.mkii_monitor;
	u32 *rb = unit.mixer_rb_data;
	int ops[] = { UA_MKII_GAIN1, UA_MKII_HPF1, UA_MKII_PHASE1 };
	int targets[] = { 65, 1, 1 };
	enum fault lost[] = { BAD_AFTER, NO_ACK, XRUN, REOPEN, EXPIRED_ACK };

	for (unsigned i = 0; i < ARRAY_SIZE(ops); i++) {
		for (int ch = 0; ch < 2; ch++) {
			runtime(3);
			fault = ch ? CLAIM_UNISON2 : CLAIM_CUSTOM1;
			assert(change(ops[i] + ch, targets[i]) == -ESTALE);
			assert(!writes && !s->attempted && !s->invalid && !s->edit_input);
			readback();
			assert(!change(ops[i] + 1 - ch, targets[i]));
		}
	}
	runtime(3);
	fault = CLAIM_AFTER;
	assert(change(UA_MKII_GAIN2, 65) == -EIO && s->invalid && s->published);
	runtime(3);
	fault = SOURCE_AFTER;
	assert(change(UA_MKII_GAIN1, 65) == -EIO && s->invalid && s->published);
	runtime(3);
	fault = FOCUS_BLIP;
	assert(change(UA_MKII_MUTE, 0) == -ESTALE && !writes && !s->invalid);

	/* After publication keep independent physical edits in the new
	 * baseline, including ones in the same word as the requested field.
	 */
	runtime(3);
	fault = SOURCE_AFTER;
	assert(!change(UA_MKII_LEVEL, 192) && s->flags == rb[0] && s->verified == 1);
	fault = SELECT_AFTER;
	assert(!change(UA_MKII_GAIN2, 65) && s->gain == rb[3] && s->verified == 2);
	fault = WRONG_MUTE;
	assert(!change(UA_MKII_HP, 170) && s->monitor == rb[2] && !UA_RB_MON_MUTE(rb[2]));
	fault = OK;
	assert(!change(UA_MKII_MUTE, 1) && s->verified == 4 && !s->invalid);

	/* An unexpected bit in the addressed field, even one common to
	 * both old and target levels, can never count as confirmation.
	 */
	runtime(3);
	fault = WRONG_GAIN;
	assert(change(UA_MKII_LEVEL, 128) == -EIO && s->invalid && !s->verified);
	assert(change(UA_MKII_MUTE, 0) == -EIO);
	runtime(3);
	fault = HP_BLIP;
	assert(change(UA_MKII_HP, 170) == -EIO && s->invalid && !s->verified);
	runtime(3);
	mkii_source_switch = true;
	fault = DROP_WRITE;
	assert(change(UA_MKII_LEVEL, 192) == -EIO && s->invalid && !s->verified);
	assert(s->published == 1 && !s->preamp_failure.reason);
	runtime(3);
	flags_at = 3;
	fault = REVERSE_FLAGS;
	assert(change(UA_MKII_HPF2, 1) == -EIO && s->invalid && !s->verified);

	runtime(3);
	fault = BLIP;
	assert(!change(UA_MKII_DIRECT2, 1) && !s->invalid && sends == 1);
	readback();
	fault = SELECT_AFTER;
	assert(!change(UA_MKII_DIRECT2, 0) && !s->invalid && sends == 2);
	assert(s->flags == rb[0] && s->monitor == rb[2] && !routed);
	assert(change(UA_MKII_LEVEL, 12) == -ESTALE);
	readback();
	assert(!change(UA_MKII_LEVEL, 12));
	for (unsigned i = 0; i < ARRAY_SIZE(lost); i++) {
		runtime(3);
		fault = lost[i];
		assert(change(UA_MKII_DIRECT2, 1) == -EIO && s->invalid && sends == 1);
	}
}

static void desktop_input_edits(void)
{
	u32 *rb = unit.mixer_rb_data;

	for (int ch = 0; ch < 2; ch++) {
		runtime(3);
		rb[0] = BIT(6 * ch) | BIT(3) | BIT(9) | (ch ? BIT(24) : 0);
		rb[2] = 192 | (192 << 8) | BIT(31) | BIT(17);
		rb[3] = 0;
		readback();
		assert(!change(UA_MKII_DIRECT1 + ch, 1));
		readback();
		assert(change(UA_MKII_GAIN1 + ch, 9) && change(UA_MKII_GAIN1 + ch, 66));
		assert(change(UA_MKII_GAIN1 + (1 - ch), 65));
		assert(change(UA_MKII_HPF1 + (1 - ch), 1));
		assert(!writes);
		for (int gain = 65; gain >= 10; gain--) {
			assert(!change(UA_MKII_GAIN1 + ch, gain));
			assert(rb[3] == (u32)(gain - 9) << (6 * ch));
			assert(accepted[16] == (u32)(gain - 10) << (8 * ch));
			assert(accepted[17] == accepted[16]);
		}
		assert(!change(UA_MKII_HPF1 + ch, 1));
		assert(!change(UA_MKII_PHASE1 + ch, 1));
		assert(UA_RB_PREAMP_LOWCUT(rb[0], ch) && UA_RB_PREAMP_PHASE(rb[0], ch));
		assert(rb[2] == (192 | (192 << 8) | BIT(31) | BIT(17)) && routed == BIT(ch));
		if (!ch) {
			rb[0] |= BIT(24);
			readback();
			assert(change(UA_MKII_GAIN1, 65) && change(UA_MKII_PHASE1, 0));
			rb[0] &= ~BIT(24);
		}
		rb[0] |= 0x104;
		readback();
		assert(change(UA_MKII_HPF1 + ch, 0) && change(UA_MKII_GAIN1 + ch, 65));
		rb[0] &= ~0x104;
		readback();
		unit.audio.preamp[ch].custom = true;
		assert(change(UA_MKII_GAIN1 + ch, 65) == -EBUSY);
		unit.audio.preamp[ch].custom = false;
		unit.audio.preamp[ch].unison_owned = true;
		assert(change(UA_MKII_PHASE1 + ch, 0) == -EBUSY);
	}
}

static void desktop_mic_edits(bool gain_only)
{
	struct ua_mkii_monitor_state *s = &unit.mkii_monitor;
	u32 *rb = unit.mixer_rb_data;
	const u32 focus[] = { BIT(27), BIT(27) | BIT(26), 0, 0 };
	const int ops[] = { UA_MKII_HPF1, UA_MKII_PHASE1, UA_MKII_MICPAD1 };
	const u32 bits[] = { BIT(4), BIT(5), BIT(1) };
	const u32 live = 192 | (170 << 8) | BIT(17) | BIT(31);

	for (int ch = 0; ch < 2; ch++) {
		int gain = UA_MKII_GAIN1 + ch;
		unsigned int shift = 6 * ch, other = 6 * (1 - ch);

		for (unsigned int i = 0; i < ARRAY_SIZE(focus); i++) {
			for (u32 line = 0; line <= 1; line++) {
				u32 flags = focus[i] | ((line | BIT(3) | BIT(5)) << other);
				u32 rest = (i == 3 ? BIT(28) : 0) | (32u << other);

				runtime(3);
				mkii_mic_controls = !gain_only;
				mkii_mic_gain = gain_only;
				mkii_source_switch = !gain_only && i == 1;
				routed = s->direct_mask = 3;
				unit.audio.preamp[1 - ch].custom = true;
				rb[0] = flags;
				rb[2] = live;
				rb[3] = rest | (1u << shift);
				readback();
				assert(change(gain, 9) == -ERANGE && change(gain, 66) == -ERANGE);
				assert(change(gain, 10) == -EALREADY && !writes);
				for (int db = 65; db >= 10; db--) {
					assert(!change(gain, db));
					assert(masks[3] == (63u << shift));
					assert(masks[16] == (255u << (8 * ch)) && masks[16] == masks[17]);
					assert(accepted[16] == (u32)(db - 10) << (8 * ch));
					assert(accepted[17] == accepted[16]);
					assert(rb[3] == (rest | (u32)(db - 9) << shift) && rb[0] == flags);
				}
				for (unsigned int j = 0; j < ARRAY_SIZE(ops); j++) {
					int op = ops[j] + ch;
					u32 bit = bits[j] << shift;

					if (gain_only) {
						assert(change(op, 1) == -EPERM);
						continue;
					}
					assert(change(op, 2) == -EINVAL);
					assert(!change(op, 1) && rb[0] == (flags | bit) && last_mask == bit);
					assert(!change(op, 0) && rb[0] == flags && last_mask == bit);
				}
				assert(writes == 56 * 14 + (gain_only ? 0 : 6 * 6) && !sends && routed == 3);
				assert(rb[2] == live && rb[3] == (rest | (1u << shift)));
				assert(s->verified == (gain_only ? 56 : 62) &&
				       s->verified == s->published && !s->invalid);
			}
		}

		/* Even a parked, eligible pair needs its own relay opt-in. */
		runtime(3);
		mkii_mic_controls = !gain_only;
		mkii_mic_gain = gain_only;
		rb[3] = 30 | (30 << 6);
		bench_hp(0);
		assert(change(UA_MKII_LINK, 1) == -EPERM && change(UA_MKII_MICLINE1 + ch, 0));
		assert(change(UA_MKII_MICPAD1 + ch, 1) == -EPERM && change(10 + ch, 1));
		rb[0] &= ~BIT(shift);
		readback();
		assert(change(UA_MKII_MICLINE1 + ch, 1) == -EPERM && !writes);
		for (u32 code = 0; code <= 63; code++) {
			if (code >= 1 && code <= 56)
				continue;
			rb[3] = (code << shift) | (30u << other);
			readback();
			assert(change(gain, 24) == -EPERM);
			for (unsigned int j = 0; j < ARRAY_SIZE(ops); j++)
				assert(change(ops[j] + ch, 1) == -EPERM);
		}
		assert(!writes && !s->attempted);

		/* Switching a source does not bypass either strip policy. */
		source_runtime(3);
		mkii_mic_controls = !gain_only;
		mkii_mic_gain = gain_only;
		input_slots = BIT(ch);
		assert(change(UA_MKII_MICLINE1 + ch, 0) == -ESTALE && !writes && !s->invalid);
		input_slots = BIT(ch ^ 1);
		assert(!change(UA_MKII_MICLINE1 + ch, 0));
		input_slots = 0;
		if (gain_only) {
			assert(change(UA_MKII_MICPAD1 + ch, 1) == -EPERM);
			assert(!change(gain, 25));
		} else {
			assert(!change(UA_MKII_MICPAD1 + ch, 1));
		}
		assert(!change(UA_MKII_MICLINE1 + ch, 1));
		assert(change(UA_MKII_MICPAD1 + ch, 0) == -EPERM);
		assert(!change(gain, 65) && s->verified == 4);
	}
}

static void mic_runtime(void)
{
	runtime(3);
	mkii_mic_controls = true;
	unit.mixer_rb_data[0] = BIT(27);
	readback();
}

static void desktop_preamp_edits(void)
{
	u32 *rb = unit.mixer_rb_data;
	const u32 pair = 65 | BIT(27) | BIT(26); /* LINE, HP focus */
	const u32 disagree[] = { 65, BIT(24), BIT(0), BIT(6), BIT(2), BIT(3), BIT(9),
				 BIT(1), BIT(5), BIT(10) };

	for (int ch = 0; ch < 2; ch++) {
		runtime(3);
		mkii_preamp_edits = true;
		rb[0] = pair & ~BIT(6 * ch);
		rb[2] = 192 | (144 << 8);
		rb[3] = 15 | (15 << 6) | BIT(12 + ch);
		readback();
		assert(change(UA_MKII_GAIN1 + ch, 32) == -ESTALE);
		assert(change(UA_MKII_HPF1 + ch, 1) == -ESTALE);
		assert(change(UA_MKII_PHASE1 + ch, 1) == -ESTALE);
		assert(change(UA_MKII_GAIN2 - ch, 32) == -ESTALE);
		assert(change(UA_MKII_HPF2 - ch, 1) == -ESTALE);
		assert(!writes);
		rb[3] &= ~BIT(12 + ch);
		readback();
		assert(!change(UA_MKII_GAIN1 + ch, 32));
		assert(!change(UA_MKII_HPF1 + ch, 1));
		assert(!change(UA_MKII_PHASE1 + ch, 1));
		assert(change(UA_MKII_MICPAD1 + ch, 1) == -EPERM);
		assert(change(UA_MKII_MICLINE1 + ch, 1) == -EPERM);
		assert(change(UA_MKII_LINK, 1) == -EPERM);
	}

	runtime(3);
	rb[2] = 180 | (95 << 8);
	rb[3] = 56 | (56 << 6);
	rb[0] = pair;
	readback();
	assert(change(UA_MKII_LINK, 1) == -EPERM);
	mkii_preamp_edits = true;
	for (unsigned int i = 0; i < ARRAY_SIZE(disagree); i++) {
		rb[0] = pair ^ disagree[i];
		readback();
		assert(change(UA_MKII_LINK, 1) && !writes);
	}
	rb[0] = pair;
	for (unsigned int code = 0; code <= 63; code++) {
		rb[3] = code | (56 << 6);
		readback();
		if (code != 56)
			assert(change(UA_MKII_LINK, 1) && !writes);
		if (code && code <= 56)
			continue;
		rb[3] = code | (code << 6);
		readback();
		assert(change(UA_MKII_LINK, 1) && !writes);
	}
	for (int ch = 0; ch < 2; ch++) {
		rb[3] = 56 | (56 << 6) | BIT(12 + ch);
		readback();
		assert(change(UA_MKII_LINK, 1) == -ESTALE && !writes);
	}
	rb[3] = 56 | (56 << 6);
	readback();
	input_slots = BIT(1);
	assert(change(UA_MKII_LINK, 1) == -ESTALE && !writes);
	input_slots = 0;
	assert(!change(UA_MKII_LINK, 1) && last_mask == 0x104 && rb[0] == (pair | 0x104));
	assert(change(UA_MKII_HPF1, 1) && change(UA_MKII_GAIN2, 45));
	assert(!change(UA_MKII_LINK, 0) && last_mask == 0x104 && rb[0] == pair);
	assert(writes == 12); /* six mailbox writes per LINK transaction */

	for (int i = 0; i < 2; i++) {
		runtime(3);
		mkii_preamp_edits = true;
		rb[0] = pair | 0x104;
		rb[3] = 28 | (28 << 6);
		readback();
		fault = i ? TURN_AFTER_UNLINK : TURN_AT_UNLINK;
		assert(!change(UA_MKII_LINK, 0) && !unit.mkii_monitor.invalid);
		assert(writes == 6 && rb[0] == pair && rb[3] == (29 | (28 << 6)));
		assert(change(UA_MKII_LINK, 1) == -EPERM);

		runtime(3);
		mkii_preamp_edits = true;
		rb[0] = pair;
		rb[3] = 28 | (28 << 6);
		readback();
		flags_at = i ? 6 : 0;
		fault = i ? TURN_BEFORE_LINK : TURN_LINKED;
		if (i) {
			assert(change(UA_MKII_LINK, 1) == -EIO && unit.mkii_monitor.invalid);
			assert(rb[0] == pair && rb[3] == (29 | (28 << 6)));
		} else {
			assert(!change(UA_MKII_LINK, 1) && !unit.mkii_monitor.invalid);
			assert(rb[0] == (pair | 0x104) && rb[3] == (29 | (29 << 6)));
		}
		assert(writes == 6);
	}

	for (int i = 0; i < 3; i++) {
		runtime(3);
		mkii_preamp_edits = true;
		rb[0] = pair;
		rb[3] = 28 | (28 << 6);
		readback();
		fault = i == 0 ? CLAIM_CUSTOM1 : i == 1 ? CLAIM_UNISON2 : CLAIM_AFTER;
		assert(change(UA_MKII_LINK, 1));
		assert(i == 2 ? writes == 6 && unit.mkii_monitor.invalid : !writes);
	}
}

static void desktop_mic_gain_guards(void)
{
	struct ua_mkii_monitor_state *s = &unit.mkii_monitor;
	u32 *rb = unit.mixer_rb_data;

	for (int ch = 0; ch < 2; ch++) {
		int gain = UA_MKII_GAIN1 + ch;
		const u32 unsafe[] = { BIT(3 + 6 * ch), BIT(2), BIT(8) };
		s64 stale[] = { gain, 25, 0, NSEC_PER_SEC };

		runtime(3);
		rb[0] = BIT(27); /* MON selected, both inputs on MIC. */
		readback();
		assert(change(gain, 25) == -EPERM && !writes);
		mkii_mic_gain = true;
		/* Even if both sources accept gain, a request issued for one
		 * source must not reach the other after a physical switch.
		 */
		for (int i = 0; i < 2; i++) {
			stale[2] = unit.mixer_rb_generation;
			rb[0] ^= BIT(6 * ch);
			readback();
			assert(ua_mkii_control_request(&unit, stale) == -ESTALE);
			assert(!writes && !s->attempted && !s->invalid);
		}
		for (unsigned int i = 0; i < ARRAY_SIZE(unsafe); i++) {
			rb[0] = BIT(27) | unsafe[i];
			readback();
			assert(change(gain, 25) == -EPERM && !writes);
		}
		if (!ch) {
			rb[0] = BIT(27) | BIT(24);
			readback();
			assert(change(gain, 25) == -EPERM && !writes);
		}
		fault = ch ? CLAIM_UNISON2 : CLAIM_CUSTOM1;
		rb[0] = BIT(27);
		readback();
		assert(change(gain, 25) == -ESTALE && !writes && !s->attempted);

		runtime(3);
		mkii_mic_gain = true;
		rb[0] = BIT(27) | (ch ? BIT(24) : 0);
		readback();
		deny_index = 17;
		assert(change(gain, 25) == -ESTALE && !writes && !s->attempted);
		assert(!unit.mixer_dirty && !unit.mixer_mask[3] && !unit.mixer_mask[16]);
		deny_index = -1;
		readback();
		flags_blip = BIT(3 + 6 * ch);
		assert(change(gain, 25) == -EIO && s->invalid && s->published == 1);
		assert(!s->verified && change(gain, 24) == -EIO && !sends);

		runtime(3);
		mkii_mic_gain = true;
		rb[0] = BIT(27);
		readback();
		fault = DROP_WRITE;
		assert(change(gain, 25) == -EIO && s->invalid && !s->verified);
		assert(s->published == 1 && writes == 14 && !sends);
	}
}

static void desktop_mic_guards(void)
{
	struct ua_mkii_monitor_state *s = &unit.mkii_monitor;
	u32 *rb = unit.mixer_rb_data;
	const u32 unsafe[] = { BIT(0), BIT(2), BIT(3), BIT(8), BIT(24) };
	const enum fault after[] = { SOURCE_AFTER, GAIN_BLIP, DROP_WRITE, NO_ACK,
		NO_ZERO, STOP_AT_FINAL_READ, BAD_AFTER };
	s64 stale[] = { UA_MKII_GAIN1, 25, 0, NSEC_PER_SEC };

	for (unsigned int mode = 0; mode <= 3; mode++) {
		runtime(mode);
		mkii_mic_controls = mode != 3;
		mkii_mic_gain = mode != 3;
		rb[0] &= ~BIT(0);
		readback();
		assert(change(UA_MKII_GAIN1, 38) && change(UA_MKII_HPF1, 1));
		assert(change(UA_MKII_PHASE1, 1) && change(UA_MKII_MICPAD1, 1) && !writes);
	}
	for (unsigned int i = 0; i < ARRAY_SIZE(unsafe); i++) {
		mic_runtime();
		rb[0] |= unsafe[i];
		readback();
		assert(change(UA_MKII_MICPAD1, 1) == -EPERM && !writes);
		mic_runtime();
		flags_blip = unsafe[i];
		assert(change(UA_MKII_HPF1, 1) == -EIO && s->invalid && !s->verified);
	}
	mic_runtime();
	rb[0] |= BIT(24);
	readback();
	assert(!change(UA_MKII_MICPAD2, 1));
	mic_runtime();
	stale[2] = unit.mixer_rb_generation;
	rb[0] |= BIT(0);
	readback();
	assert(ua_mkii_control_request(&unit, stale) == -ESTALE && !writes);
	/* Both sources are editable, but neither can replace the other. */
	fault = SOURCE_AFTER;
	assert(change(UA_MKII_GAIN1, 25) == -EIO && s->invalid && !s->verified);
	mic_runtime();
	fault = SOURCE_BEFORE;
	assert(change(UA_MKII_GAIN1, 25) == -ESTALE && !writes && !s->attempted);
	mic_runtime();
	fault = CLAIM_UNISON2;
	assert(change(UA_MKII_GAIN2, 25) == -ESTALE && !writes && !s->invalid);
	mic_runtime();
	fault = CLAIM_WAIT;
	assert(change(UA_MKII_GAIN2, 25) == -ESTALE && !writes && !s->invalid);
	mic_runtime();
	fault = CLAIM_ACK_WAIT;
	assert(change(UA_MKII_PHASE2, 1) == -EIO && s->invalid && !s->verified);
	mic_runtime();
	fault = CLAIM_BLIP;
	assert(change(UA_MKII_MICPAD2, 1) == -EIO && s->invalid && !s->verified);
	mic_runtime();
	fault = CLAIM_AFTER;
	assert(change(UA_MKII_PHASE2, 1) == -EIO && s->invalid && !s->verified);
	mic_runtime();
	deny_index = 16;
	assert(change(UA_MKII_GAIN1, 25) == -ESTALE && !writes && !s->attempted);
	assert(!unit.mixer_dirty && !unit.mixer_mask[3] && !unit.mixer_mask[17]);
	for (unsigned int i = 0; i < ARRAY_SIZE(after); i++) {
		mic_runtime();
		fault = after[i];
		assert(change(UA_MKII_PHASE1, 1) == -EIO && s->invalid);
		assert(s->published == 1 && !s->verified && change(UA_MKII_GAIN1, 25) == -EIO);
	}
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
	assert(route_fenced && s->direct_mask == 1 && routed == 1 && sends == 1 && request(0));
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
	controls();
	desktop_insert_controls();
	monitor_encoding();
	desktop_mixer();
	desktop_races();
	desktop_input_edits();
	desktop_mic_edits(false);
	desktop_mic_edits(true);
	desktop_mic_gain_guards();
	desktop_preamp_edits();
	desktop_mic_guards();
	desktop_line();
	desktop_line_after_playback();
	desktop_selection();
	bench_inputs();
	bench_mic_gain();
	source_ack(2);
	source_ack(3);
	preamp_ack(2);
	preamp_ack(3);
	desktop_source();
	desktop_relays();
	desktop_phantom();
	receipt_samples();
	source_readiness();
	preamp_failure();
	headphones();
	live_headphones();
	for (i = 1; i <= 2; i++) {
		live_effect(i, UA_MKII_DIM);
		live_effect(i, UA_MKII_MONO);
		effect_faults(i);
	}
	return 0;
}
