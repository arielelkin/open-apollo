/* SPDX-License-Identifier: GPL-2.0-only */
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
typedef uint32_t u32;
typedef uint64_t u64;
typedef int64_t s64;
#define U32_MAX UINT32_MAX
#define S64_MAX INT64_MAX
#define NSEC_PER_MSEC 1000000ULL
#define NSEC_PER_SEC (1000 * NSEC_PER_MSEC)
#define UA_DIR_PLAY 1
#define UA_DIR_REC 0
#define SNDRV_PCM_STREAM_CAPTURE 1
#define SNDRV_PCM_STREAM_PLAYBACK 0
#define BIT(n) (1U << (n))
#define BIT_ULL(n) (1ULL << (n))
#define READ_ONCE(v) (v)
#define atomic_read(p) (*(p))
#define smp_load_acquire(p) (*(p))
#define dev_warn(...) ((void)0)
#define dev_dbg(...) ((void)0)
#define mutex_lock(p) assert(!(*(p))++)
#define mutex_unlock(p) assert((*(p))-- == 1)
#define spin_lock_irqsave(p, f) do { (f) = 0; mutex_lock(p); } while (0)
#define spin_unlock_irqrestore(p, f) do { assert(!(f)); mutex_unlock(p); } while (0)
#define down_read_trylock(p) (*(p) >= 0 && ++*(p))
#define up_read(p) assert((*(p))-- > 0)
#define lockdep_assert_held(p) assert(*(p))
#define ktime_get_boottime_ns() now
#define signal_pending(p) cancelled
#define ua_mkii_pcm_ready(u) link_ok
#define ua_instances_analog_conflict(u, i, m) stage(u)
#define SNDRV_CTL_ELEM_TYPE_INTEGER64 6
#define SNDRV_CTL_ELEM_IFACE_CARD 0
#define SNDRV_CTL_ELEM_ACCESS_WRITE 2
#define SNDRV_CTL_ELEM_ACCESS_VOLATILE 4
#define snd_kcontrol_chip(c) ((c)->chip)
#define snd_ctl_new1(c, u) (c)
#define snd_ctl_add(card, c) (added = (c), 0)

struct ua_audio {
	int timer_lock, dma_sem;
	bool transport_running, mkii_mute_stopped, dsp_service_running, irq_dead;
	bool mkii_play_ready, mkii_staging, mkii_play_stopped, period_timer_running;
	bool rb_synced_valid;
	u32 dsp_service_count, running_subs, irq_subs, transport_gen, ax_fault_latch;
	u32 rb_synced[40];
};
struct ua_device {
	struct ua_audio audio;
	int lock, ioctl_sem;
	bool shutdown, removed, mkii_duplex, mkii_pcm_failed, mkii_prepared, host;
	bool mkii_mute_busy, mkii_mute_failed, mixer_ready, mixer_dirty, mixer_rb_seen;
	u32 mkii_mute_rd;
	u32 mixer_val[38], mixer_mask[38], mixer_rb_data[40], mixer_seq_wr, mkii_pcm_open;
	u64 mixer_zero_pending, mixer_rb_generation, mkii_mute_generation;
	u64 mkii_panel_sample_ns, mkii_mute_since;
};
struct snd_kcontrol { struct ua_device *chip; struct { bool owner; } vd[1]; };
struct snd_ctl_elem_value { struct { struct { s64 value[4]; } integer64; } value; };
struct snd_ctl_elem_info {
	unsigned int type, count;
	struct { struct { s64 min, max, step; } integer64; } value;
};
struct snd_kcontrol_new {
	unsigned int iface, access;
	const char *name;
	int (*info)(struct snd_kcontrol *, struct snd_ctl_elem_info *);
	int (*put)(struct snd_kcontrol *, struct snd_ctl_elem_value *);
};

static bool mkii_mute_on, mixer_mailbox, cancelled, link_ok;
static const struct snd_kcontrol_new *added;
static struct ua_device u;
static struct snd_kcontrol ctl = { .chip = &u };
static struct snd_ctl_elem_value val;
#define request val.value.integer64.value
static u64 now;
static u32 wr, rd, registers[6], values[6];
static int writes, ticks;
static enum {
	NORMAL, NO_PAGES, NO_ACK, NO_ZERO_ACK, BAD_PAGE, STALL, STOP_BEFORE,
	STOP_AFTER, STOP_FINAL, REVERSE, KEEP_OLD, KNOB, REMOVE, DEVICE_LOST,
	DEADLINE, COMPETING, KILLED, NO_LINK, DAMAGED, LATE_STOP, STALE_SEQ, MAILBOX_TOGGLE, BAD_WR, LOST_WR,
	TRANSIENT_WR, RETREAT, TRANSIENT_ZERO, STOP_ZERO,
	CANCEL_STAGE, CANCEL_BEFORE_ZERO, CANCEL_AFTER_ZERO
} fault;

static u32 ua_read(struct ua_device *dev, u32 reg)
{
	assert(dev->lock && !dev->audio.timer_lock && !dev->shutdown);
	assert(reg == UA_REG_MIXER_SEQ_WR || reg == UA_REG_MIXER_SEQ_RD);
	if (reg == UA_REG_MIXER_SEQ_RD) {
		if (ticks == 1 && fault == STOP_BEFORE)
			dev->audio.mkii_mute_stopped = true;
		if (ticks == 1 && fault == DEADLINE)
			now = request[3];
		if (ticks == 2 && fault == STOP_ZERO)
			dev->audio.mkii_mute_stopped = true;
		if (ticks == 5 && fault == STOP_FINAL)
			dev->audio.mkii_mute_stopped = true;
		return rd;
	}
	return wr;
}

static void ua_write(struct ua_device *dev, u32 reg, u32 value)
{
	assert(dev->lock && writes < 6 && !dev->shutdown);
	if (dev->mkii_duplex && mkii_mute_on)
		assert(dev->audio.timer_lock && dev->audio.dma_sem && !dev->audio.mkii_mute_stopped);
	registers[writes] = reg;
	values[writes++] = value;
	if (reg == UA_REG_MIXER_SEQ_WR)
		wr = value;
}
static bool stage(struct ua_device *dev)
{
	if (fault == LATE_STOP)
		dev->audio.mkii_mute_stopped = true;
	if (fault == CANCEL_STAGE)
		cancelled = true;
	return false;
}
static void msleep(int ms);
/* functions */

static int send(void)
{
	return ua_mkii_mute_put(&ctl, &val);
}

static void sample(void)
{
	u.mixer_rb_generation++;
	u.mkii_panel_sample_ns = now - 20 * NSEC_PER_MSEC;
	u.mixer_rb_data[8]++; /* ambient meters do not invalidate a click */
	ua_mkii_mute_observe(&u);
	memcpy(u.audio.rb_synced, u.mixer_rb_data, sizeof(u.audio.rb_synced));
	u.audio.rb_synced_valid = true;
}

static void msleep(int ms)
{
	assert(!u.lock && !u.audio.timer_lock && u.ioctl_sem && ++ticks < 110);
	now += ms * NSEC_PER_MSEC;
	if (fault == COMPETING && ticks == 1)
		assert(send() == -EBUSY);
	mutex_lock(&u.lock);
	if (fault == NO_PAGES || (fault == STALL && ticks > 1))
		goto out;
	if (ticks == 1) {
		if (fault == KNOB) {
			u.mixer_rb_data[2]++;
			sample();
			u.mixer_rb_data[2]--;
		}
		if (fault == KILLED)
			cancelled = true;
		if (fault == NO_LINK)
			link_ok = false;
	}
	if ((ticks == 2 && fault == CANCEL_BEFORE_ZERO) ||
	    (ticks == 3 && fault == CANCEL_AFTER_ZERO))
		cancelled = true;
	if (ticks == 2) {
		if (fault == STOP_AFTER || fault == REMOVE)
			ua_mkii_mute_retire(&u);
		if (fault == DEVICE_LOST) {
			u.shutdown = true;
			goto out;
		}
		if (fault == BAD_PAGE) {
			u.mixer_rb_data[39] = U32_MAX;
			sample();
			u.mixer_rb_data[39] = 0;
		}
		if (fault != KEEP_OLD)
			u.mixer_rb_data[2] |= BIT(16);
	}
	if (fault == REVERSE && ticks == 4) {
		u.mixer_rb_data[2] &= ~BIT(16);
		sample();
		u.mixer_rb_data[2] |= BIT(16);
	}
	sample();
	if (fault != NO_ACK && !(fault == NO_ZERO_ACK && ticks >= 3))
		rd = wr;
	if ((fault == DAMAGED && ticks == 4) || (fault == BAD_WR && ticks == 2))
		wr++;
	if (fault == LOST_WR && ticks == 2)
		wr = U32_MAX;
	if (fault == STALE_SEQ && ticks == 2)
		rd = U32_MAX;
	if (fault == MAILBOX_TOGGLE && ticks == 2)
		mixer_mailbox = false;
	ua_mixer_flush_settings(&u);
	/* Catch a fault that recovers before the waiter reads either register. */
	if (fault == TRANSIENT_WR && ticks == 2)
		ua_mkii_mute_sequence(&u, U32_MAX, rd);
	if (fault == RETREAT && ticks == 2) {
		ua_mkii_mute_sequence(&u, wr, rd);
		ua_mkii_mute_sequence(&u, wr, rd - 1);
	}
	if (fault == TRANSIENT_ZERO && ticks == 3)
		ua_mkii_mute_sequence(&u, wr, U32_MAX);
	ua_mkii_mute_sequence(&u, wr, rd);
out:
	mutex_unlock(&u.lock);
}

static void reset(int scenario)
{
	u = (struct ua_device) {
		.audio = { .transport_running = true, .transport_gen = 1, .running_subs = 3,
			.dsp_service_running = true, .dsp_service_count = 30,
			.mkii_play_ready = true, .period_timer_running = true },
		.mkii_duplex = true, .mkii_prepared = true, .mkii_pcm_open = 3, .host = true,
		.mixer_ready = true, .mixer_rb_seen = true, .mixer_rb_generation = 9,
		.mixer_seq_wr = 8, .mixer_rb_data = { [2] = BIT(31) | BIT(17) | (54 << 8) | 131 }
	};
	wr = rd = 8;
	now = NSEC_PER_SEC;
	ticks = writes = 0;
	fault = scenario;
	cancelled = false;
	ctl.vd[0].owner = link_ok = mkii_mute_on = mixer_mailbox = true;
	mutex_lock(&u.lock);
	sample();
	mutex_unlock(&u.lock);
	request[0] = 2;
	request[1] = 1;
	request[2] = 10;
	request[3] = now + 700 * NSEC_PER_MSEC;
}

int main(void)
{
	struct snd_ctl_elem_info info = {0};
	u64 since;

	reset(NORMAL);
	mutex_lock(&u.lock);
	assert(ua_mkii_mute_offer(&u, &since) && since == (u64)request[2]);
	u.audio.running_subs = 1;
	assert(ua_mkii_mute_offer(&u, &since) && !since);
	u.audio.running_subs = 3;
	u.audio.mkii_mute_stopped = true;
	assert(ua_mkii_mute_offer(&u, &since) && !since);
	u.audio.mkii_mute_stopped = false;
	u.mkii_mute_failed = true;
	assert(ua_mkii_mute_offer(&u, &since) && !since);
	u.mkii_mute_failed = false;
	u.mixer_rb_data[2] |= BIT(16);
	assert(ua_mkii_mute_offer(&u, &since) && !since);
	u.mixer_rb_data[2] &= ~BIT(16);
	mkii_mute_on = false;
	assert(!ua_mkii_mute_offer(&u, &since) && !writes);
	mutex_unlock(&u.lock);
	assert(!ua_mkii_mute_init(&u) && !added && send() == -EPERM);
	mkii_mute_on = true;
	u.mkii_duplex = false;
	assert(!ua_mkii_mute_init(&u) && !added && send() == -EPERM);
	u.mkii_duplex = true;
	assert(!ua_mkii_mute_init(&u) && added && !writes);
	assert(!strcmp(added->name, "Twin MkII MON Mute ON") && !added->iface && added->access == 6);
	assert(!added->info(&ctl, &info) && info.type == 6 && info.count == 4);
	ctl.vd[0].owner = false;
	assert(added->put(&ctl, &val) == -EPERM && !writes);

#define REJECT(change, error) do { reset(NORMAL); change; assert(send() == -(error)); \
	assert(!writes && !u.mkii_mute_failed && !u.mkii_mute_busy && !u.lock); } while (0)
	REJECT(request[0] = 1, EINVAL);
	REJECT(request[1] = 0, EINVAL);
	REJECT(request[1] += BIT_ULL(32), EINVAL);
	REJECT(request[2] = 0, EINVAL);
	REJECT(request[2]++, ESTALE);
	REJECT(request[2]--, ESTALE);
	REJECT(request[3] = now, ESTALE);
	REJECT(request[3] += 2 * NSEC_PER_SEC, ESTALE);
	REJECT(u.shutdown = true, ENODEV);
	REJECT(u.removed = true, ENODEV);
	REJECT(u.ioctl_sem = -1, EBUSY);
	REJECT(u.audio.dma_sem = -1, ESTALE);
	REJECT(u.audio.transport_gen++, ESTALE);
	REJECT(u.audio.running_subs = 1, ESTALE);
	REJECT(u.audio.mkii_mute_stopped = true, ESTALE);
	REJECT(u.audio.mkii_play_ready = false, ESTALE);
	REJECT(u.audio.mkii_staging = true, ESTALE);
	REJECT(u.mkii_pcm_failed = true, ESTALE);
	REJECT(u.mkii_pcm_open = 1, ESTALE);
	REJECT(u.mixer_mask[35] = 1, ESTALE);
	REJECT(u.mixer_zero_pending = BIT(2), ESTALE);
	REJECT(rd--, ESTALE);
	REJECT(wr++, ESTALE);
	REJECT(u.mixer_seq_wr = U32_MAX - 2, ESTALE);
	REJECT(u.mixer_rb_data[2] |= BIT(16), EALREADY);
	REJECT(u.mkii_panel_sample_ns = 0, ESTALE);
	REJECT(now += 200 * NSEC_PER_MSEC, ESTALE);
	REJECT(fault = KNOB, ESTALE);
	REJECT(fault = NO_PAGES, ESTALE);
	REJECT(fault = NO_LINK, ESTALE);
	REJECT(fault = KILLED, ESTALE);
	REJECT(fault = STOP_BEFORE, ESTALE);
	REJECT(fault = DEADLINE, ESTALE);
	REJECT(fault = CANCEL_STAGE, ESTALE);
	assert(!u.mixer_dirty && !u.mixer_mask[2] && !u.mixer_val[2]);
	REJECT(fault = LATE_STOP, ESTALE);
	assert(!u.mixer_dirty && !u.mixer_mask[2] && !u.mixer_val[2]);

	int ambiguous[] = {NO_ACK, NO_ZERO_ACK, BAD_PAGE, STALL, STOP_AFTER, STOP_FINAL,
		REVERSE, KEEP_OLD, REMOVE, DEVICE_LOST, DAMAGED, STALE_SEQ, TRANSIENT_ZERO};
	for (unsigned int i = 0; i < sizeof(ambiguous) / sizeof(*ambiguous); i++) {
		reset(ambiguous[i]);
		assert(send() == -EIO && writes >= 3 && u.mkii_mute_failed);
		int count = writes;
		u.shutdown = false;
		assert(send() == -EIO && writes == count && !u.mkii_mute_busy);
	}
	int before_zero[] = {BAD_WR, LOST_WR, TRANSIENT_WR, RETREAT, STOP_ZERO, NO_ACK, STOP_AFTER};
	for (unsigned int i = 0; i < sizeof(before_zero) / sizeof(*before_zero); i++) {
		reset(before_zero[i]);
		assert(send() == -EIO && writes == 3 && u.mkii_mute_failed);
		/* A later healthy service pass must not replay even the zero. */
		wr = rd = 9;
		mutex_lock(&u.lock);
		ua_mixer_flush_settings(&u);
		mutex_unlock(&u.lock);
		assert(writes == 3);
	}
	for (int scenario = CANCEL_BEFORE_ZERO; scenario <= CANCEL_AFTER_ZERO; scenario++) {
		reset(scenario);
		assert(send() == 1 && writes == 6 && cancelled && !u.mkii_mute_failed);
	}
	reset(CANCEL_BEFORE_ZERO);
	request[3] = now + 55 * NSEC_PER_MSEC;
	assert(send() == -EIO && cancelled && u.mkii_mute_failed);
	reset(MAILBOX_TOGGLE);
	assert(send() == 1 && writes == 6 && !u.mixer_dirty);
	reset(COMPETING);
	assert(send() == 1 && ticks == 5 && !u.mkii_mute_failed);
	assert(writes == 6 && wr == 10 && rd == 10 && !u.mixer_dirty);
	assert(registers[0] == 0x38c4 && !values[0]);
	assert(registers[1] == 0x38c8 && values[1] == 0x10001);
	assert(registers[2] == UA_REG_MIXER_SEQ_WR && values[2] == 9);
	assert(registers[3] == registers[0] && !values[3]);
	assert(registers[4] == registers[1] && !values[4]);
	assert(registers[5] == registers[2] && values[5] == 10);
	assert(send() == -EALREADY && writes == 6);

	/* Normal cards retain both shared flush modes, even with the option set. */
	for (int mailbox = 0; mailbox <= 1; mailbox++) {
		reset(NORMAL);
		u.mkii_duplex = false;
		mixer_mailbox = mailbox;
		mutex_lock(&u.lock);
		assert(!ua_mixer_write_setting_locked(&u, 2, 0x10080, 0x300ff));
		ua_mixer_flush_settings(&u);
		assert(writes == 3 && values[0] == 0xff0080 && values[1] == 0x30001);
		assert(u.mixer_dirty == mailbox && u.mixer_mask[2] == (mailbox ? 0 : 0x300ff));
		mutex_unlock(&u.lock);
	}
}
