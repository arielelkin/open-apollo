/* SPDX-License-Identifier: GPL-2.0-only */
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include <stdio.h>
typedef uint8_t u8;
typedef uint32_t u32;
typedef unsigned long long u64;
typedef int64_t s64;
#define U32_MAX UINT32_MAX
#define S64_MAX INT64_MAX
#define NSEC_PER_MSEC 1000000ULL
#define NSEC_PER_SEC (1000 * NSEC_PER_MSEC)
#define UA_DIR_PLAY 1
#define UA_DIR_REC 0
#define SNDRV_PCM_STREAM_CAPTURE 1
#define SNDRV_PCM_STREAM_PLAYBACK 0
#define UA_GCC_OPTIMIZE(x)
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define GENMASK(h, l) ((U32_MAX >> (31 - (h))) & (U32_MAX << (l)))
#define ua_device_mode_word(ua, value) ((value) & 0xff)
#define BIT(n) (1U << (n))
#define BIT_ULL(n) (1ULL << (n))
#define READ_ONCE(v) (v)
#define WRITE_ONCE(v, x) ((v) = (x))
#define ktime_get_ns() now
#define dev_warn_ratelimited(...) ((void)0)
#define dev_err_ratelimited(...) ((void)0)
#define ua_err_count(...) ((void)0)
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
#define ua_mkii_admission_ready(u, parked) admission_ok
#define ua_strips_mkii_monitor(u) mock_direct
#define ua_mkii_pcm_ready(u) (link_ok && admission_ok && !mock_direct)
#define ua_instances_analog_conflict(u, i, m) stage(u)
#define SNDRV_CTL_ELEM_TYPE_INTEGER64 6
#define SNDRV_CTL_ELEM_IFACE_CARD 0
#define SNDRV_CTL_ELEM_ACCESS_WRITE 2
#define SNDRV_CTL_ELEM_ACCESS_VOLATILE 4
#define snd_kcontrol_chip(c) ((c)->chip)
#define snd_ctl_new1(c, u) (c)
#define snd_ctl_add(card, c) (copy = *(c), added = &copy, 0)

struct snd_info_entry { struct ua_device *private_data; };
struct snd_info_buffer { char text[1024]; };
#define snd_iprintf(b, ...) snprintf((b)->text + strlen((b)->text), \
				    sizeof((b)->text) - strlen((b)->text), __VA_ARGS__)

/* definitions */

struct ua_audio {
	int timer_lock, dma_sem;
	bool transport_running, mkii_mute_stopped, dsp_service_running, irq_dead;
	bool mkii_play_ready, mkii_staging, mkii_play_stopped, period_timer_running;
	bool rb_synced_valid;
	u32 dsp_service_count, running_subs, irq_subs, transport_gen, ax_fault_latch;
	u32 ax_fault_count[2], ax_fault_status, ax_fault_last_ctrl;
	u64 stall_samples, stall_max_ns, stall_hist[5];
	u32 rb_synced[40];
};
struct ua_device {
	struct ua_audio audio;
	int lock, ioctl_sem;
	bool shutdown, removed, mkii_duplex, mkii_pcm_failed, mkii_prepared, host;
	bool mixer_ready, mixer_dirty, mixer_rb_seen;
	struct ua_mkii_output mkii_output;
	u32 public_type;
	u32 mixer_val[38], mixer_mask[38], mixer_rb_data[40], mixer_seq_wr, mkii_pcm_open;
	u64 mixer_zero_pending, mixer_rb_generation, mkii_panel_sample_ns;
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

static bool mkii_mute_on, mkii_outputs, mixer_mailbox, cancelled, link_ok, admission_ok;
static int mock_direct;
static struct snd_kcontrol_new copy;
static const struct snd_kcontrol_new *added;
static struct ua_device u;
static struct snd_kcontrol ctl = { .chip = &u };
static struct snd_ctl_elem_value val;
#define request val.value.integer64.value
static u64 now;
static u32 wr, rd, registers[6], values[6];
static int writes, ticks, interrupt_tick;
static enum { CLOCK_LOSS, EXPIRE, SHUTDOWN, SIGNAL } interrupt_kind;
static u32 initial_word, ax_ctrl, transient_ctrl;
static int poll_tick;
static enum {
	NORMAL, NO_PAGES, NO_ACK, NO_ZERO_ACK, BAD_PAGE, STALL, STOP_BEFORE,
	STOP_AFTER, STOP_FINAL, REVERSE, KEEP_OLD, KNOB, REMOVE, DEVICE_LOST,
	DEADLINE, COMPETING, KILLED, NO_LINK, DAMAGED, LATE_STOP, STALE_SEQ, MAILBOX_TOGGLE, BAD_WR, LOST_WR,
	TRANSIENT_WR, RETREAT, TRANSIENT_ZERO, STOP_ZERO,
	CANCEL_STAGE, CANCEL_BEFORE_ZERO, CANCEL_AFTER_ZERO,
	THIRD, INDEPENDENT, OTHER_RETURN, MUTE_RETURN, BAD_ROUTE, BAD_FOCUS, BAD_ADMISSION
} fault;

static u32 ua_read(struct ua_device *dev, u32 reg)
{
	assert(dev->lock && !dev->audio.timer_lock && !dev->shutdown);
	if (reg == UA_REG_AX_CONTROL)
		return ax_ctrl;
	assert(reg == UA_REG_MIXER_SEQ_WR || reg == UA_REG_MIXER_SEQ_RD);
	if (reg == UA_REG_MIXER_SEQ_RD) {
		/* Fail the very last PCI read before a post or final proof. */
		if (interrupt_tick && ticks == interrupt_tick) {
			switch (interrupt_kind) {
			case CLOCK_LOSS: dev->mkii_pcm_failed = true; break;
			case EXPIRE: now = request[3]; break;
			case SHUTDOWN: dev->shutdown = true; break;
			case SIGNAL: cancelled = true; break;
			}
		}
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
	if (dev->mkii_duplex && (mkii_mute_on || mkii_outputs))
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

/* Apply the actual two posted words to the simulated panel. */
static void consume(void)
{
	u32 mask = (values[0] >> 16) | (values[1] & 0xffff0000);
	u32 value = (values[0] & 0xffff) | (values[1] << 16);

	assert(writes == 3 && u.mkii_output.published);
	u.mixer_rb_data[2] = (u.mixer_rb_data[2] & ~mask) | (value & mask);
}

static void check_row(const char *row)
{
	struct snd_info_buffer buf = {0};
	struct snd_info_entry entry = { .private_data = &u };

	ua_mixer_state_proc_read(&entry, &buf);
	assert(!row || strstr(buf.text, row));
	assert(!!strstr(buf.text, "mute since ") == !!(row && strstr(row, "mute since ")));
	assert(!!strstr(buf.text, "outputs since ") == !!(row && strstr(row, "outputs since ")));
}

static void msleep(int ms)
{
	assert(!u.lock && !u.audio.timer_lock && u.ioctl_sem && ++ticks < 110);
	now += ms * NSEC_PER_MSEC;
	if (fault == COMPETING && ticks == 1) {
		assert(send() == -EBUSY);
		if (mkii_outputs)
			check_row("outputs since 0 manual 10\n");
	}
	mutex_lock(&u.lock);
	if (poll_tick == ticks) {
		/* Two service passes before the waiter wakes. The first has
		 * no new panel page. AX_CONTROL recovers before the second.
		 */
		ax_ctrl = transient_ctrl;
		ua_audio_poll_transport(&u);
		ax_ctrl = UA_AX_CTRL_START;
		ua_audio_poll_transport(&u);
	}
	if (fault == NO_PAGES || (fault == STALL && ticks > 1))
		goto out;
	if (ticks == 1) {
		if (fault == KNOB) {
			u.mixer_rb_data[2]++;
			sample();
			u.mixer_rb_data[2]--;
		}
		if (fault == MUTE_RETURN) {
			u.mixer_rb_data[2] ^= BIT(16);
			sample();
			u.mixer_rb_data[2] ^= BIT(16);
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
		if (fault == THIRD) {
			u.mixer_rb_data[2] ^= 1;
			sample();
		}
		if (fault != KEEP_OLD)
			consume();
		if (fault == INDEPENDENT)
			u.mixer_rb_data[2] ^= BIT(8);
		if (fault == BAD_ADMISSION || fault == BAD_ROUTE || fault == BAD_FOCUS) {
			admission_ok = fault != BAD_ADMISSION;
			mock_direct = fault == BAD_ROUTE;
			u.mixer_rb_data[3] = fault == BAD_FOCUS ? (2u << 28) : 0;
			sample();
			admission_ok = true;
			mock_direct = 0;
			u.mixer_rb_data[3] = 0;
		}
	}
	if (ticks == 4 && fault == REVERSE) {
		u32 target = u.mixer_rb_data[2];
		u.mixer_rb_data[2] = initial_word;
		sample();
		u.mixer_rb_data[2] = target;
	}
	if (ticks == 4 && fault == OTHER_RETURN) {
		u.mixer_rb_data[0] ^= BIT(27);
		sample();
		u.mixer_rb_data[0] ^= BIT(27);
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

static void setup(int scenario, bool outputs, u32 word)
{
	u = (struct ua_device) {
		.audio = { .transport_running = true, .transport_gen = 1, .running_subs = 3,
			.dsp_service_running = true, .dsp_service_count = 30,
			.mkii_play_ready = true, .period_timer_running = true },
		.public_type = 0x12, .mkii_duplex = true, .mkii_prepared = true, .mkii_pcm_open = 3, .host = true,
		.mixer_ready = true, .mixer_rb_seen = true, .mixer_rb_generation = 9,
		.mixer_seq_wr = 8, .mixer_rb_data = { [2] = word }
	};
	initial_word = word;
	interrupt_tick = poll_tick = 0;
	wr = rd = 8;
	now = NSEC_PER_SEC;
	ticks = writes = 0;
	fault = scenario;
	cancelled = false;
	mkii_outputs = outputs;
	mkii_mute_on = !outputs;
	admission_ok = true;
	mock_direct = 0;
	ctl.vd[0].owner = link_ok = mixer_mailbox = true;
	mutex_lock(&u.lock);
	sample();
	mutex_unlock(&u.lock);
	request[0] = 2;
	request[1] = 1;
	request[2] = 10;
	request[3] = now + 700 * NSEC_PER_MSEC;
}

#define BASE (BIT(31) | BIT(17) | (54 << 8) | 131)
static void reset(int scenario)
{
	setup(scenario, false, BASE);
}

static void check_output(int op, u32 target, u32 mask, int shift)
{
	u32 encoded = target << shift;
	u32 initial = ((BASE | BIT(16)) & ~mask) | ((!target ? 1u : 0u) << shift);

	setup(NORMAL, true, initial);
	request[0] = op;
	request[1] = target;
	assert(send() == 1 && ticks == 5 && writes == 6);
	assert(registers[0] == 0x38c4 && values[0] == ((mask << 16) | (encoded & 0xffff)));
	assert(registers[1] == 0x38c8 && values[1] == ((mask & 0xffff0000) | (encoded >> 16)));
	assert(registers[2] == UA_REG_MIXER_SEQ_WR && values[2] == 9);
	assert(registers[3] == registers[0] && !values[3]);
	assert(registers[4] == registers[1] && !values[4]);
	assert(registers[5] == registers[2] && values[5] == 10 && rd == wr && wr == 10);
	assert(u.mixer_rb_data[2] == ((initial & ~mask) | encoded));
	assert(!u.mixer_dirty && !u.mkii_output.failed && !u.mkii_output.busy);
	assert(u.mkii_output.since == 12 && u.mkii_output.manual == 10);
	assert(send() == -ESTALE && writes == 6);
	request[2] = u.mixer_rb_generation;
	assert(send() == -EALREADY && writes == 6);
}

static void test_outputs(void)
{
	struct snd_ctl_elem_info info = {0};

	setup(NORMAL, true, BASE);
	added = NULL;
	assert(!ua_mkii_mute_init(&u) && added && !writes);
	assert(!strcmp(added->name, "Twin MkII Outputs") && !added->iface && added->access == 6);
	assert(!added->info(&ctl, &info) && info.type == 6 && info.count == 4);
	ctl.vd[0].owner = false;
	assert(added->put(&ctl, &val) == -EPERM && !writes);
	ctl.vd[0].owner = true;
	check_row("outputs since 10 manual 10\n");
	mock_direct = 1;
	check_row("outputs since 0 manual 10\n");
	assert(send() == -ESTALE && !writes);
	mock_direct = 0;
	u.mkii_pcm_open = 1;
	check_row("outputs since 0 manual 10\n");
	u.mkii_pcm_open = 3;
	admission_ok = false;
	check_row("outputs since 0 manual 10\n");
	mutex_lock(&u.lock);
	u.mixer_rb_data[2] ^= BIT(16);
	sample();
	mutex_unlock(&u.lock);
	check_row("outputs since 0 manual 11\n");
	admission_ok = true;
	added = NULL;
	u.mkii_duplex = false;
	assert(!ua_mkii_mute_init(&u) && !added && send() == -EPERM);
	check_row(NULL);
	u.mkii_duplex = true;
	mkii_mute_on = true;
	assert(!ua_mkii_mute_init(&u) && !added && send() == -EPERM);
	check_row(NULL);

	for (u32 level = 0; level <= 192; level++) {
		check_output(1, level, 0xff, 0);
		check_output(5, level, 0xff00, 8);
	}
	for (u32 on = 0; on <= 1; on++) {
		check_output(2, on, BIT(16), 16);
		check_output(6, on, BIT(31), 31);
		check_output(7, on, BIT(17), 17);
	}
	check_row("outputs since 12 manual 10\n");
	const s64 invalid[][2] = {
		{0, 0}, {3, 0}, {4, 1}, {8, 1}, {21, 1}, {S64_MAX, 1},
		{BIT_ULL(32) + 2, 1}, {INT64_MIN + 2, 1}, {1, -1}, {1, 193}, {5, 193},
		{2, -1}, {2, 2}, {6, 2}, {7, 2}, {5, BIT_ULL(32)}, {7, INT64_MIN + 1}
	};
	for (unsigned int i = 0; i < ARRAY_SIZE(invalid); i++) {
		setup(NORMAL, true, BASE);
		request[0] = invalid[i][0];
		request[1] = invalid[i][1];
		assert(send() == -EINVAL && !writes && !ticks);
	}
	for (int i = 2; i < 4; i++) {
		setup(NORMAL, true, BASE);
		request[i] = -1;
		assert(send() == -EINVAL && !writes);
	}

	/* Every panel word, including a rising mute, invalidates a gesture.
	 * Changing back before the next request must not revive it.
	 */
	const unsigned int words[] = {0, 2, 3, 6};
	for (unsigned int i = 0; i < ARRAY_SIZE(words); i++) {
		setup(NORMAL, true, BASE);
		u32 *word = &u.mixer_rb_data[words[i]];
		u32 bit = words[i] == 2 ? BIT(16) : BIT(0);
		mutex_lock(&u.lock);
		*word ^= bit;
		sample();
		mutex_unlock(&u.lock);
		check_row("outputs since 11 manual 11\n");
		mutex_lock(&u.lock);
		*word ^= bit;
		sample();
		mutex_unlock(&u.lock);
		check_row("outputs since 12 manual 12\n");
		assert(send() == -ESTALE && !writes);
	}

	setup(COMPETING, true, BASE);
	assert(send() == 1 && writes == 6);
	check_row("outputs since 12 manual 10\n");
	/* A physical reversal after verification supersedes the result.
	 * A new HP request must leave the panel's unmute intact even though
	 * the driver's intended-value cache still contains a mute bit.
	 */
	mutex_lock(&u.lock);
	u.mixer_rb_data[2] &= ~BIT(16);
	sample();
	mutex_unlock(&u.lock);
	check_row("outputs since 16 manual 16\n");
	ticks = writes = 0;
	fault = NORMAL;
	request[0] = 5;
	request[1] = 192;
	request[2] = 16;
	assert(send() == 1 && writes == 6 && wr == 12 && rd == 12);
	assert(!UA_RB_MON_MUTE(u.mixer_rb_data[2]) && UA_RB_HP1_VOLUME(u.mixer_rb_data[2]) == 192);
	check_row("outputs since 18 manual 16\n");
	setup(MUTE_RETURN, true, BASE);
	assert(send() == -ESTALE && !writes);
	setup(INDEPENDENT, true, BASE);
	assert(send() == 1 && writes == 6);
	check_row("outputs since 12 manual 12\n");
	setup(OTHER_RETURN, true, BASE);
	assert(send() == 1 && writes == 6);
	check_row("outputs since 15 manual 15\n");
	reset(OTHER_RETURN);
	assert(send() == -EIO && u.mkii_output.failed);

	int failures[] = {THIRD, REVERSE, KEEP_OLD, BAD_PAGE, BAD_FOCUS, BAD_ADMISSION, BAD_ROUTE,
			  RETREAT, TRANSIENT_ZERO, STOP_ZERO, STOP_FINAL, REMOVE, DEVICE_LOST};
	for (unsigned int i = 0; i < ARRAY_SIZE(failures); i++) {
		setup(failures[i], true, BASE);
		request[0] = 1;
		request[1] = 192;
		assert(send() == -EIO && writes >= 3 && u.mkii_output.failed);
		int count = writes;
		u.shutdown = false;
		assert(send() == -EIO && writes == count);
		mutex_lock(&u.lock);
		ua_mixer_flush_settings(&u);
		mutex_unlock(&u.lock);
		assert(writes == count && !u.mkii_output.busy);
	}

	/* The late fence covers both posts and final confirmation. Signals
	 * cancel only before publication, faults always retire a posted edit.
	 */
	const int phases[] = {1, 2, 5};
	const u32 polls[] = {0x0e, 0x20f, 0x2f};
	for (unsigned int i = 0; i < ARRAY_SIZE(phases); i++) {
		for (unsigned int j = 0; j < ARRAY_SIZE(polls); j++) {
			setup(NORMAL, true, BASE);
			poll_tick = phases[i];
			transient_ctrl = polls[j];
			if (transient_ctrl == 0x2f)
				assert(send() == 1 && writes == 6 && !u.mkii_pcm_failed);
			else if (!i)
				assert(send() == -ESTALE && !writes && u.mkii_pcm_failed);
			else
				assert(send() == -EIO && writes == (i == 1 ? 3 : 6) &&
				       u.mkii_pcm_failed && u.mkii_output.failed);
			assert(u.audio.stall_samples == 2);
		}
		for (int kind = CLOCK_LOSS; kind <= SIGNAL; kind++) {
			setup(NORMAL, true, BASE);
			interrupt_tick = phases[i];
			interrupt_kind = kind;
			if (!i)
				assert(send() == -ESTALE && !writes && !u.mkii_output.failed);
			else if (kind == SIGNAL)
				assert(send() == 1 && writes == 6 && cancelled);
			else
				assert(send() == -EIO && writes == (i == 1 ? 3 : 6) &&
				       u.mkii_output.failed);
		}
	}
}

int main(void)
{
	struct snd_ctl_elem_info info = {0};
	u64 since;

	reset(NORMAL);
	check_row("mute since 10\n");
	mutex_lock(&u.lock);
	assert(ua_mkii_mute_offer(&u, &since) && since == (u64)request[2]);
	u.audio.running_subs = 1;
	assert(ua_mkii_mute_offer(&u, &since) && !since);
	u.audio.running_subs = 3;
	u.audio.mkii_mute_stopped = true;
	assert(ua_mkii_mute_offer(&u, &since) && !since);
	u.audio.mkii_mute_stopped = false;
	u.mkii_output.failed = true;
	assert(ua_mkii_mute_offer(&u, &since) && !since);
	u.mkii_output.failed = false;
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
	assert(!writes && !u.mkii_output.failed && !u.mkii_output.busy && !u.lock); } while (0)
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
		assert(send() == -EIO && writes >= 3 && u.mkii_output.failed);
		int count = writes;
		u.shutdown = false;
		assert(send() == -EIO && writes == count && !u.mkii_output.busy);
	}
	int before_zero[] = {BAD_WR, LOST_WR, TRANSIENT_WR, RETREAT, STOP_ZERO, NO_ACK, STOP_AFTER};
	for (unsigned int i = 0; i < sizeof(before_zero) / sizeof(*before_zero); i++) {
		reset(before_zero[i]);
		assert(send() == -EIO && writes == 3 && u.mkii_output.failed);
		/* A later healthy service pass must not replay even the zero. */
		wr = rd = 9;
		mutex_lock(&u.lock);
		ua_mixer_flush_settings(&u);
		mutex_unlock(&u.lock);
		assert(writes == 3);
	}
	for (int scenario = CANCEL_BEFORE_ZERO; scenario <= CANCEL_AFTER_ZERO; scenario++) {
		reset(scenario);
		assert(send() == 1 && writes == 6 && cancelled && !u.mkii_output.failed);
	}
	reset(CANCEL_BEFORE_ZERO);
	request[3] = now + 55 * NSEC_PER_MSEC;
	assert(send() == -EIO && cancelled && u.mkii_output.failed);
	reset(MAILBOX_TOGGLE);
	assert(send() == 1 && writes == 6 && !u.mixer_dirty);
	reset(COMPETING);
	assert(send() == 1 && ticks == 5 && !u.mkii_output.failed);
	assert(writes == 6 && wr == 10 && rd == 10 && !u.mixer_dirty);
	assert(registers[0] == 0x38c4 && !values[0]);
	assert(registers[1] == 0x38c8 && values[1] == 0x10001);
	assert(registers[2] == UA_REG_MIXER_SEQ_WR && values[2] == 9);
	assert(registers[3] == registers[0] && !values[3]);
	assert(registers[4] == registers[1] && !values[4]);
	assert(registers[5] == registers[2] && values[5] == 10);
	assert(send() == -EALREADY && writes == 6);

	test_outputs();

	/* Normal cards retain both shared flush modes, even with the option set. */
	for (int mailbox = 0; mailbox <= 1; mailbox++) {
		reset(NORMAL);
		u.mkii_duplex = false;
		mixer_mailbox = mailbox;
		mutex_lock(&u.lock);
		assert(ua_monitor_set_param(&u, 0, UA_MON_PARAM_MONO, 1) == -EINVAL);
		assert(!ua_monitor_set_param(&u, 0, UA_MON_PARAM_DSP_SPANNING, 1));
		assert(!u.mixer_dirty);
		assert(!ua_monitor_set_param(&u, 0, UA_MON_PARAM_LEVEL, 128));
		assert(!ua_monitor_set_param(&u, 0, UA_MON_PARAM_MUTE, UA_MON_MUTE_ON));
		ua_mixer_flush_settings(&u);
		assert(writes == 3 && values[0] == 0xff0080 && values[1] == 0x30001);
		assert(u.mixer_dirty == mailbox && u.mixer_mask[2] == (mailbox ? 0 : 0x300ff));
		mutex_unlock(&u.lock);
	}
}
