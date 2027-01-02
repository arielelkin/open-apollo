/* SPDX-License-Identifier: GPL-2.0-only */
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
#include <stdio.h>
typedef uint8_t u8;
typedef int8_t s8;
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
#define min_t(t, a, b) ((t)(a) < (t)(b) ? (t)(a) : (t)(b))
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
#define mutex_trylock(p) (!*(p) && ++*(p))
#define mutex_unlock(p) assert((*(p))-- == 1)
#define spin_lock(p) mutex_lock(p)
#define spin_unlock(p) mutex_unlock(p)
#define spin_lock_irqsave(p, f) do { (f) = 0; mutex_lock(p); } while (0)
#define spin_unlock_irqrestore(p, f) do { assert(!(f)); mutex_unlock(p); } while (0)
#define down_read_trylock(p) (*(p) >= 0 && ++*(p))
#define up_read(p) assert((*(p))-- > 0)
#define lockdep_assert_held(p) assert(*(p))
#define ktime_get_boottime_ns() now
#define signal_pending(p) cancelled
#define ua_mkii_cached_ready(u) (admission_ok && inputs_ready((u)->mixer_rb_data))
#define ua_strips_mkii_monitor(u) mock_direct
#define ua_mkii_transport_ready(u) (link_ok && !mock_direct)
#define ua_instances_analog_conflict(u, i, m) stage(u, i)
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

struct hrtimer { int unused; };
struct work_struct { int unused; };
struct pid { int refs; };
static struct pid actors[2], *mock_actor;
#define task_tgid(p) mock_actor
#define get_pid(p) ((p)->refs++, (p))
#define put_pid(p) assert((p)->refs-- == 1)
#define hrtimer_start(t, expires, mode) assert(u.audio.timer_lock)
#define schedule_work(w) assert(u.audio.timer_lock)
#define min(a,b) min_t(u64, a, b)

/* definitions */

struct ua_audio {
	struct ua_preamp_state preamp[2];
	bool connected, mkii_clock_confirmed;
	u32 sample_rate, rate_acked, clock_source, rate_index;
	unsigned int num_hiz;
	void *model;
	int lock, timer_lock, dma_sem;
	bool play_sub, rec_sub;
	u32 stream_rate[2];
	bool transport_running, mkii_mute_stopped, dsp_service_running, irq_dead;
	bool mkii_play_ready, mkii_staging, mkii_play_stopped, period_timer_running;
	bool rb_synced_valid;
	u32 dsp_service_count, running_subs, irq_subs, transport_gen, ax_fault_latch;
	u32 ax_fault_count[2], ax_fault_status, ax_fault_last_ctrl;
	u64 stall_samples, stall_max_ns, stall_hist[5];
	u32 rb_synced[40];
};
static struct ua_plugin_host { int mutex; unsigned int n_instances; } host;
struct ua_device {
	enum ua_mkii_clock mkii_clock;
	struct ua_audio audio;
	int lock, ioctl_sem;
	bool shutdown, removed, mkii_duplex, mkii_pcm_failed, mkii_prepared;
	struct ua_plugin_host *host;
	bool mixer_ready, mixer_dirty, mixer_rb_seen;
	struct ua_mkii_output mkii_output;
	struct ua_mkii_lease lease;
	bool dsps_connected;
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

static bool mkii_mute_on, mkii_outputs, mkii_preamps, mkii_direct;
static bool mixer_mailbox, cancelled, link_ok, admission_ok;
static int mock_direct;
static struct snd_kcontrol_new copy;
static const struct snd_kcontrol_new *added;
static struct ua_device u;
static struct snd_kcontrol ctl = { .chip = &u };
static struct snd_ctl_elem_value val;
#define request val.value.integer64.value
static u64 now;
static u32 wr, rd, registers[14], values[14];
static int writes, ticks, interrupt_tick;
static enum { CLOCK_LOSS, EXPIRE, SHUTDOWN, SIGNAL, PROOF_EXPIRED, LEASE_EXPIRED } interrupt_kind;
static u32 initial_rb[4], ax_ctrl, transient_ctrl;
static unsigned int deny_index;
static u64 corrupt_pending;
static struct motion {
	int tick;
	unsigned int word;
	u32 bit;
	bool no_page;
} motion;
static int poll_tick;
static enum {
	NORMAL, NO_PAGES, NO_ACK, NO_ZERO_ACK, LATE_ACK, BAD_PAGE, STALL, STOP_BEFORE,
	STOP_AFTER, STOP_FINAL, REVERSE, KEEP_OLD, KNOB, REMOVE, DEVICE_LOST,
	DEADLINE, COMPETING, KILLED, NO_LINK, DAMAGED, LATE_STOP, STALE_SEQ, MAILBOX_TOGGLE, BAD_WR, LOST_WR,
	TRANSIENT_WR, RETREAT, TRANSIENT_ZERO, STOP_ZERO,
	CANCEL_STAGE, CANCEL_BEFORE_ZERO, CANCEL_AFTER_ZERO,
	THIRD, INDEPENDENT, OTHER_RETURN, MUTE_RETURN, BAD_ROUTE, BAD_FOCUS, BAD_ADMISSION,
	DELAYED_RELAY, PULSE_RELAY, STUCK_RELAY,
	TURN_AT_UNLINK, TURN_AFTER_UNLINK, TURN_LINKED, SELECT_AFTER, ONE_PROOF, GAP,
	STALE_SEND_PAGE, ABSENT_AFTER_POST, RETIRE_SLOW, DIRTY_RETURN, STALE_EDIT_PAGE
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
			case LEASE_EXPIRED:
				assert(now < dev->lease.expires && dev->lease.expires < (u64)request[3]);
				now = dev->lease.expires;
				break;
			case SHUTDOWN: dev->shutdown = true; break;
			case SIGNAL: cancelled = true; break;
			case PROOF_EXPIRED: now = dev->lease.expires + 2 * NSEC_PER_SEC; break;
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
	assert(dev->lock && writes < 14 && !dev->shutdown);
	if (mkii_direct && dev->lease.queued) {
		assert(dev->host->mutex && dev->audio.timer_lock && dev->mkii_output.published);
		assert(dev->mixer_zero_pending == dev->mkii_output.pending && rd == wr);
		assert(now < dev->lease.expires + 2 * NSEC_PER_SEC);
		assert(reg == UA_REG_MIXER_SEQ_WR ? value == wr + 1 : !value);
	} else if (dev->mkii_duplex && (mkii_mute_on || mkii_outputs))
		assert(dev->audio.lock && dev->audio.timer_lock && dev->audio.dma_sem &&
		       !dev->audio.mkii_mute_stopped);
	registers[writes] = reg;
	values[writes++] = value;
	if (reg == UA_REG_MIXER_SEQ_WR)
		wr = value;
}
static bool inputs_ready(const u32 *rb)
{
	unsigned int i;

	/* input guards */
	return true;
}

static bool stage(struct ua_device *dev, unsigned int index)
{
	if (fault == LATE_STOP)
		dev->audio.mkii_mute_stopped = true;
	if (fault == CANCEL_STAGE)
		cancelled = true;
	return index == deny_index;
}
/* Fake ring endpoints. Assert sequencing and lock boundaries while
 * running the actual process, deadline, observer and mailbox checks.
 */
static int staged, pending, posts, proof, fail_post;
static int ring_error;
static bool ua_mkii_present(struct ua_device *dev)
{
	assert(dev->lock && !dev->audio.timer_lock);
	if (fault == ABSENT_AFTER_POST && proof)
		dev->shutdown = true;
	return !dev->shutdown;
}

static int ua_mkii_direct_idle(struct ua_device *dev)
{
	assert(dev->lock && dev->host->mutex && !dev->audio.timer_lock && !pending);
	return ring_error;
}
static u64 first_deadline;
static bool ua_mkii_running_transport(struct ua_device *dev)
{
	assert(dev->lock && dev->host->mutex && dev->ioctl_sem && !dev->audio.timer_lock);
	return !dev->shutdown && dev->audio.transport_running && link_ok;
}

static int ua_mkii_direct_mask(struct ua_device *dev)
{
	assert(dev->lock);
	return dev->shutdown ? -ENODATA : pending ? -EBUSY : mock_direct;
}

static int ua_mkii_direct_stage(struct ua_device *dev, unsigned int ch, bool on)
{
	assert(!pending && ch < 2 && !!(mock_direct & BIT(ch)) != on);
	assert(ua_mkii_running_transport(dev));
	if (ua_mkii_direct_idle(dev))
		return ring_error;
	if (fault == LATE_STOP)
		dev->audio.mkii_mute_stopped = true;
	staged = mock_direct ^ BIT(ch);
	return 0;
}

static int ua_mkii_direct_publish(struct ua_device *dev, bool allowed)
{
	assert(dev->lock && dev->host->mutex && dev->audio.timer_lock);
	if (!allowed)
		return -ESTALE;
	assert(dev->lease.owner && !pending && !dev->mkii_output.busy);
	assert(!dev->mixer_dirty && !dev->mixer_zero_pending && wr == rd);
	if (!dev->lease.queued)
		assert(dev->audio.dma_sem && dev->audio.lock && !dev->audio.mkii_mute_stopped);
	pending = ++posts;
	proof = 0;
	return 0;
}

static int ua_mkii_direct_poll(struct ua_device *dev, u64 until)
{
	assert(dev->lock && dev->host->mutex && !dev->audio.timer_lock && pending);
	if (dev->lease.queued) {
		if (!first_deadline)
			first_deadline = until;
		assert(!until || first_deadline == until);
	}
	if (now >= until || fail_post == posts) {
		pending = 0;
		mock_direct = -EIO;
		return -EIO;
	}
	if (!proof++)
		return -EAGAIN;
	return 0;
}

static int ua_mkii_direct_finish(struct ua_device *dev, bool valid)
{
	assert(dev->lock && dev->host->mutex && dev->audio.timer_lock && pending);
	pending = 0;
	mock_direct = valid ? staged : -EIO;
	return valid ? 0 : -EIO;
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
	/* A target page armed just before the delayed zero ACK cannot count. */
	if (fault == LATE_ACK && ticks == 6)
		u.mkii_panel_sample_ns--;
	u.mixer_rb_data[8]++; /* ambient meters do not invalidate a click */
	ua_mkii_mute_observe(&u);
	memcpy(u.audio.rb_synced, u.mixer_rb_data, sizeof(u.audio.rb_synced));
	u.audio.rb_synced_valid = true;
	if (mkii_direct)
		ua_mkii_send_service(&u, wr, rd);
}

static unsigned int observable_word(void)
{
	if (request[0] == 8 || request[0] == 9)
		return 3;
	return request[0] >= 12 && request[0] <= 20 ? 0 : 2;
}

/* Apply only the observable setting from the actual posted words. */
static void consume(void)
{
	unsigned int index = observable_word();
	u32 mask = (values[0] >> 16) | (values[1] & 0xffff0000);
	u32 value = (values[0] & 0xffff) | (values[1] << 16);

	assert(u.mkii_output.published);
	assert(writes == (index == 3 ? 7 : 3) || (u.mkii_output.relay && writes == 6));
	assert(registers[0] == ua_mixer_setting_reg(index));
	u.mixer_rb_data[index] = (u.mixer_rb_data[index] & ~mask) | (value & mask);
}

/* Transient ownership can change even on a wake with no new panel page. */
enum { CUSTOM = 40, UNISON, SEND, RATE, FX, DETACH, HW_FREE };
static void toggle_motion(void)
{
	if (motion.word == CUSTOM)
		u.audio.preamp[motion.bit].custom ^= true;
	else if (motion.word == UNISON)
		u.audio.preamp[motion.bit].unison_owned ^= true;
	else if (motion.word == FX)
		host.n_instances ^= 1;
	else if (motion.word == DETACH)
		u.audio.rec_sub ^= true;
	else if (motion.word == HW_FREE)
		u.audio.stream_rate[motion.bit] ^= 48000;
	else if (motion.word == SEND)
		mock_direct ^= 1;
	else if (motion.word == RATE)
		u.audio.mkii_clock_confirmed ^= true;
	else
		u.mixer_rb_data[motion.word] ^= motion.bit;
}

static void check_row(const char *row)
{
	struct snd_info_buffer buf = {0};
	struct snd_info_entry entry = { .private_data = &u };

	ua_mixer_state_proc_read(&entry, &buf);
	assert(!row || strstr(buf.text, row));
	assert(!!strstr(buf.text, "mute since ") == !!(row && strstr(row, "mute since ")));
	assert(!!strstr(buf.text, "outputs since ") == !!(row && mkii_outputs));
	assert(!!strstr(buf.text, "gains mask ") == !!(row && mkii_preamps));
	assert(!!strstr(buf.text, "relays mask ") == !!(row && mkii_preamps));
	assert(!!strstr(buf.text, "link eligible ") == !!(row && mkii_preamps));
}

/* Deliver each transient through the production service entry for an
 * active mailbox edit, even if a clean sample follows before wakeup.
 */
static void service_sequence(u32 sampled_wr, u32 sampled_rd)
{
	if (u.mkii_output.edit_mask)
		ua_mkii_send_service(&u, sampled_wr, sampled_rd);
	else
		ua_mkii_mute_sequence(&u, sampled_wr, sampled_rd);
}

static void msleep(int ms)
{
	assert(!u.lock && !u.audio.timer_lock && u.ioctl_sem);
	assert(++ticks < (mkii_direct && u.lease.queued ? 600 : 110));
	if (mkii_direct)
		assert(host.mutex);
	now += ms * NSEC_PER_MSEC;
	if (mkii_direct && pending) {
		assert(ms == 5 && send() == -EBUSY);
		if (fault == CANCEL_AFTER_ZERO)
			cancelled = true;
		if (fault == DEVICE_LOST)
			u.shutdown = true;
		if (fault == BAD_PAGE)
			u.mixer_rb_data[39] = U32_MAX;
		mutex_lock(&u.lock);
		if (fault == STALE_SEND_PAGE && !u.lease.queued) {
			int mask;
			u64 revision;
			bool offer;

			now = u.mkii_panel_sample_ns + 201 * NSEC_PER_MSEC;
			ua_mkii_send_status(&u, &mask, &revision, &offer);
			assert(!offer && mask == -EBUSY && u.lease.queued);
		}
		if (!u.shutdown)
			sample();
		mutex_unlock(&u.lock);
		return;
	}
	if (mkii_direct && mock_direct && u.mkii_output.busy && !u.lease.queued) {
		assert(send() == -EBUSY);
		if (fault == STALE_EDIT_PAGE && ticks == 2)
			now = u.mkii_panel_sample_ns + 201 * NSEC_PER_MSEC;
		if (fault == NORMAL && now < u.lease.expires) {
			check_row(mock_direct == 3 ? "sends revision 5 eligible 0" : "sends revision 3 eligible 0");
			check_row("outputs since 0 manual ");
			assert(!u.lease.queued);
		}
		if (fault == STALE_EDIT_PAGE && ticks == 2) {
			check_row("sends revision 4 eligible 0");
			assert(u.lease.queued);
		}
	}
	if (fault == COMPETING && ticks == 1) {
		s64 op = request[0];
		if (mkii_preamps)
			request[0] = 2;
		assert(send() == -EBUSY);
		request[0] = op;
		if (op == 20)
			check_row("outputs since 0 manual 10\ngains mask 0 raw 28 28\nrelays mask 0\nlink eligible 0\n");
		else if (mkii_preamps)
			check_row("outputs since 0 manual 10\ngains mask 0 raw 28 29\nrelays mask 0\nlink eligible 0\n");
		else if (mkii_outputs)
			check_row("outputs since 0 manual 10\n");
	}
	mutex_lock(&u.lock);
	if (motion.tick == ticks) {
		toggle_motion();
		if (motion.no_page)
			goto out;
		sample();
		toggle_motion();
	} else if (motion.no_page && motion.tick + 1 == ticks) {
		toggle_motion();
	}
	if (poll_tick == ticks) {
		/* Two service passes before the waiter wakes. The first has
		 * no new panel page. AX_CONTROL recovers before the second.
		 */
		ax_ctrl = transient_ctrl;
		ua_audio_poll_transport(&u);
		ax_ctrl = UA_AX_CTRL_START;
		ua_audio_poll_transport(&u);
	}
	if (fault == NO_PAGES || (fault == STALL && ticks > 1) || (fault == ONE_PROOF && ticks > 4))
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
		if (fault == RETIRE_SLOW) {
			ua_mkii_mute_retire(&u);
			spin_lock(&u.audio.timer_lock);
			ua_mkii_lease_retire_locked(&u);
			spin_unlock(&u.audio.timer_lock);
			u.audio.running_subs = 0;
		}
		if (fault == DIRTY_RETURN) {
			u.mixer_mask[10] = 1;
			ua_mkii_send_service(&u, wr, rd);
			u.mixer_mask[10] = 0;
		}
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
		if (fault != KEEP_OLD && fault != DELAYED_RELAY && fault != PULSE_RELAY)
			consume();
		u.mixer_zero_pending ^= corrupt_pending;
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
	if ((fault == TURN_AT_UNLINK && ticks == 2) || (fault == TURN_AFTER_UNLINK && ticks == 4))
		u.mixer_rb_data[3]++;
	if (fault == TURN_LINKED && ticks == 2)
		u.mixer_rb_data[3] += 1 | (1 << 6);
	if (fault == SELECT_AFTER && ticks == 2)
		u.mixer_rb_data[3] &= ~BIT(28);
	if (fault == GAP && ticks == 4)
		u.mixer_rb_generation++;
	if ((fault == PULSE_RELAY && ticks >= 3 && ticks <= 5) ||
	    (fault == STUCK_RELAY && ticks >= 2))
		u.mixer_rb_data[3] |= BIT(12 + u.mkii_output.channel);
	if (fault == PULSE_RELAY && ticks == 6)
		u.mixer_rb_data[3] &= ~BIT(12 + u.mkii_output.channel);
	if ((fault == PULSE_RELAY || fault == DELAYED_RELAY) && ticks == 5)
		consume();
	if (ticks == 4 && fault == REVERSE) {
		unsigned int index = observable_word();
		u32 target = u.mixer_rb_data[index];
		u.mixer_rb_data[index] = initial_rb[index];
		sample();
		u.mixer_rb_data[index] = target;
	}
	if (ticks == 4 && fault == OTHER_RETURN) {
		u.mixer_rb_data[0] ^= BIT(27);
		sample();
		u.mixer_rb_data[0] ^= BIT(27);
	}
	if (fault == RETIRE_SLOW && ticks > 1) {
		/* No more panels. Delay each ACK independently across retirement. */
		if (ticks == 4 || ticks == 7)
			rd = wr;
		ua_mkii_send_service(&u, wr, rd);
		goto out;
	}
	sample();
	if (fault != NO_ACK && !(fault == NO_ZERO_ACK && ticks >= 3) &&
	    !(fault == LATE_ACK && (ticks == 2 || ticks == 4)))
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
		service_sequence(U32_MAX, rd);
	if (fault == RETREAT && ticks == 2) {
		service_sequence(wr, rd);
		service_sequence(wr, rd - 1);
	}
	if (fault == TRANSIENT_ZERO && ticks == 3)
		service_sequence(wr, U32_MAX);
	service_sequence(wr, rd);
out:
	mutex_unlock(&u.lock);
}

static void setup_panel(int scenario, bool outputs, bool preamps, u32 word, u32 flags, u32 gain)
{
	mkii_direct = false;
	host.n_instances = 0;
	u = (struct ua_device) {
		.audio = { .play_sub = true, .rec_sub = true, .stream_rate = {48000, 48000},
			.transport_running = true, .transport_gen = 1, .running_subs = 3,
			.connected = true, .mkii_clock_confirmed = true, .sample_rate = 48000,
			.rate_acked = 48000, .clock_source = 0x0c, .rate_index = 2,
			.dsp_service_running = true, .dsp_service_count = 30,
			.mkii_play_ready = true, .period_timer_running = true },
		.public_type = 0x12, .mkii_duplex = true, .mkii_prepared = true, .mkii_pcm_open = 3, .host = &host,
		.mixer_ready = true, .mixer_rb_seen = true, .mixer_rb_generation = 9,
		.mixer_seq_wr = 8, .mixer_rb_data = { [0] = flags, [2] = word, [3] = gain }
	};
	memcpy(initial_rb, u.mixer_rb_data, sizeof(initial_rb));
	deny_index = U32_MAX;
	corrupt_pending = 0;
	memset(&motion, 0, sizeof(motion));
	interrupt_tick = poll_tick = 0;
	wr = rd = 8;
	now = NSEC_PER_SEC;
	ticks = writes = 0;
	fault = scenario;
	cancelled = false;
	mkii_preamps = preamps;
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

static void setup(int scenario, bool outputs, u32 word)
{
	setup_panel(scenario, outputs, false, word, 0, 0);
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

#define LIVE (192 | (192 << 8) | BIT(17) | BIT(31))
#define PARKED (BIT(16) | (192 << 8))
#define GAINS (28 | (29 << 6))
#define LINE_PAIR (BIT(0) | BIT(6) | BIT(27))
#define MATCHED (28 | (28 << 6))
#define LINK_BITS 0x104u
static void preamp_setup(int scenario, unsigned int op)
{
	if (op == 20)
		setup_panel(scenario, true, true, LIVE, LINE_PAIR, MATCHED);
	else
		setup_panel(scenario, true, true, op >= 16 ? PARKED : LIVE, BIT(27), GAINS);
	request[0] = op;
	request[1] = op <= 9 ? 65 : 1;
}

static void test_preamp_profile(void)
{
	struct snd_ctl_elem_info info = {0};
	const s64 invalid[][2] = {
		{8, 0}, {8, 9}, {9, 66}, {9, -1}, {9, S64_MAX}, {8, BIT_ULL(32) + 10},
		{8, INT64_MIN + 65}, {BIT_ULL(32) + 8, 10}, {INT64_MIN + 9, 10},
		{3, 1}, {4, 1}, {10, 1}, {11, 0}, {16, -1}, {17, 2}, {18, BIT_ULL(32)}, {19, S64_MAX},
		{BIT_ULL(32) + 16, 1}, {INT64_MIN + 19, 0},
		{20, -1}, {20, 2}, {20, BIT_ULL(32)}, {BIT_ULL(32) + 20, 1},
		{21, 0}, {22, 1}, {12, -1}, {13, 2}, {14, BIT_ULL(32) + 1},
		{15, INT64_MIN + 1}, {14, 0xbf800000}, {BIT_ULL(32) + 12, 1}, {INT64_MIN + 15, 0}
	};

	preamp_setup(NORMAL, 8);
	added = NULL;
	assert(!ua_mkii_mute_init(&u) && added && !writes);
	assert(!strcmp(added->name, "Twin MkII Preamps") && !added->iface && added->access == 6);
	assert(!added->info(&ctl, &info) && info.type == 6 && info.count == 4);
	check_row("outputs since 10 manual 10\ngains mask 3 raw 28 29\n");
	ctl.vd[0].owner = false;
	assert(added->put(&ctl, &val) == -EPERM && !writes);
	ctl.vd[0].owner = true;
	for (unsigned int i = 0; i < ARRAY_SIZE(invalid); i++) {
		request[0] = invalid[i][0];
		request[1] = invalid[i][1];
		assert(send() == -EINVAL && !writes && !ticks);
	}
	added = NULL;
	mkii_mute_on = true;
	mkii_outputs = false;
	assert(!ua_mkii_mute_init(&u) && !added && send() == -EPERM);
	check_row(NULL);
	for (int op = 8; op <= 20; op++) {
		for (int outputs = 0; outputs <= 1; outputs++) {
			setup(NORMAL, outputs, BASE);
			request[0] = op;
			request[1] = op <= 9 ? 37 : 1;
			assert(send() == -EINVAL && !writes && !ticks);
		}
	}
	/* No eligible gains still permits output edits on the same lease. */
	setup_panel(NORMAL, true, true, LIVE, 0, 0);
	check_row("outputs since 10 manual 10\ngains mask 0 raw 0 0\n");
	assert(send() == 1 && writes == 6);
	check_row("outputs since 12 manual 10\ngains mask 0 raw 0 0\n");
	preamp_setup(COMPETING, 8);
	assert(send() == 1 && writes == 14);
	check_row("outputs since 12 manual 10\ngains mask 3 raw 56 29\n");
	ticks = writes = 0;
	fault = NORMAL;
	request[0] = 5;
	request[1] = 170;
	request[2] = u.mixer_rb_generation;
	assert(send() == 1 && writes == 6 && wr == 12 && rd == 12);
	check_row("outputs since 17 manual 10\ngains mask 3 raw 56 29\n");
}

static void test_gain_steps(void)
{
	const u32 focus[] = { BIT(27), BIT(27) | BIT(26), 0, 0 };
	const unsigned int index[] = { 3, 16, 17 }; /* SRAM order */

	for (unsigned int ch = 0; ch < 2; ch++) {
		for (unsigned int f = 0; f < ARRAY_SIZE(focus); f++) {
			for (u32 line = 0; line <= 1; line++) {
				u32 flags = focus[f] | (line << (6 * ch));
				u32 peer = (f == 3 ? BIT(28) : 0) | (32u << (6 * (1 - ch)));
				u32 first = line ? 0 : 1;

				for (u32 db = 65; db >= 10; db--) {
					u32 code = db - 9;
					u32 base = db == 10 ? 56 : first;

					setup_panel(NORMAL, true, true, LIVE, flags, peer | (base << (6 * ch)));
					request[0] = 8 + ch;
					request[1] = db;
					assert(send() == 1 && ticks == 5 && writes == 14);
					for (unsigned int i = 0; i < 3; i++) {
						u32 shift = ch * (i ? 8 : 6);
						u32 mask = (i ? 255u : 63u) << shift;
						u32 raw = (i ? db - 10 : code) << shift;
						unsigned int n = 2 * i;

						assert(registers[n] == ua_mixer_setting_reg(index[i]));
						assert(registers[n + 1] == registers[n] + 4);
						assert(values[n] == ((mask << 16) | raw) && !values[n + 1]);
						assert(registers[n + 7] == registers[n] && !values[n + 7]);
						assert(registers[n + 8] == registers[n + 1] && !values[n + 8]);
					}
					assert(registers[6] == UA_REG_MIXER_SEQ_WR && values[6] == 9);
					assert(registers[13] == registers[6] && values[13] == 10 && wr == rd && rd == 10);
					assert(!u.mixer_dirty && !u.mixer_zero_pending && !u.mkii_output.failed);
					assert(u.mixer_rb_data[0] == flags && u.mixer_rb_data[2] == LIVE);
					assert(u.mixer_rb_data[3] == (peer | (code << (6 * ch))));
					assert(u.mkii_output.since == 12 && u.mkii_output.manual == 10);
					assert(send() == -ESTALE && writes == 14);
					request[2] = u.mixer_rb_generation;
					assert(send() == -EALREADY && writes == 14);
				}
			}
		}
	}
}

static void test_preamp_switches(void)
{
	const u32 masks[] = { BIT(4), BIT(10), BIT(5), BIT(11) };

	/* Keep the same device, lease and mailbox across two setting-0
	 * transactions. The second post must not replay the first field.
	 */
	setup_panel(NORMAL, true, true, LIVE, BIT(1), GAINS);
	request[0] = 12;
	assert(send() == 1 && writes == 6 && wr == 10 && rd == wr);
	assert(u.mixer_rb_data[0] == (BIT(1) | BIT(4)));
	ticks = writes = 0;
	request[2] = u.mixer_rb_generation;
	request[0] = 15;
	assert(send() == 1 && writes == 6 && wr == 12 && rd == wr);
	/* The cached low-cut bit stays in the value, never in the write mask. */
	assert(values[0] >> 16 == BIT(11) && !values[1]);
	assert((values[0] & 0xffff) == (BIT(4) | BIT(11)));
	assert(u.mixer_rb_data[0] == (BIT(1) | BIT(4) | BIT(11)));
	assert(!u.mixer_dirty && !u.mixer_zero_pending && !u.mkii_output.failed);

	for (unsigned int i = 0; i < ARRAY_SIZE(masks); i++) {
		u32 ch = i % 2, mask = masks[i];

		for (u32 line = 0; line <= 1; line++) {
			/* Opposite selector, MIC peer and both stored PAD bits. */
			u32 gain = ((1 - ch) << 28) | (line ? GAINS & ~(63u << (6 * ch)) : GAINS);
			u32 flags = (line << (6 * ch)) | BIT(1) | BIT(7) |
				    BIT(4) | BIT(5) | BIT(10) | BIT(11);

			for (u32 on = 0; on <= 1; on++) {
				u32 before = on ? flags & ~mask : flags;
				u32 after = before ^ mask;

				setup_panel(NORMAL, true, true, LIVE, before, gain);
				request[0] = 12 + i;
				request[1] = on;
				assert(send() == 1 && ticks == 5 && writes == 6);
				assert(registers[0] == ua_mixer_setting_reg(0));
				assert(registers[1] == registers[0] + 4);
				assert(values[0] == ((mask << 16) | (after & mask)) && !values[1]);
				assert(registers[2] == UA_REG_MIXER_SEQ_WR && values[2] == 9);
				assert(registers[3] == registers[0] && !values[3]);
				assert(registers[4] == registers[1] && !values[4]);
				assert(registers[5] == registers[2] && values[5] == 10);
				assert(rd == wr && wr == 10 && !u.mkii_output.failed);
				assert(!u.mixer_dirty && !u.mixer_zero_pending);
				assert(u.mixer_rb_data[0] == after && u.mixer_rb_data[2] == LIVE);
				assert(u.mixer_rb_data[3] == gain && u.mkii_output.gain_mask == 3);
				assert(u.mkii_output.since == 12 && u.mkii_output.manual == 10);
				assert(send() == -ESTALE && writes == 6);
				request[2] = u.mixer_rb_generation;
				assert(send() == -EALREADY && writes == 6);
			}
		}
	}
}

static void test_relays(void)
{
	const u32 masks[] = { BIT(0), BIT(6), BIT(1), BIT(7) };
	const u32 unsafe[] = { BIT(0), BIT(16), BIT(17), BIT(31), BIT(8) };
	const struct { u32 op, target, mask, cache; } steps[] = {
		{ 18, 1, BIT(1), BIT(1) },
		{ 16, 1, BIT(0), BIT(0) | BIT(1) },
		{ 16, 0, BIT(0), BIT(1) },
		{ 18, 0, BIT(1), 0 },
		{ 12, 1, BIT(4), BIT(4) },
	};

	/* One lease. Switching to LINE preserves the stored MIC pad. The
	 * next masked edit never replays cached bits or touches the peer.
	 */
	setup_panel(NORMAL, true, true, PARKED, BIT(7), GAINS);
	for (unsigned int i = 0; i < ARRAY_SIZE(steps); i++) {
		ticks = writes = 0;
		request[0] = steps[i].op;
		request[1] = steps[i].target;
		request[2] = u.mixer_rb_generation;
		assert(send() == 1 && writes == 6 && wr == 10 + 2 * i && rd == wr);
		assert(values[0] == ((steps[i].mask << 16) | steps[i].cache) && !values[1]);
		assert(!values[3] && !values[4]);
		assert(u.mixer_rb_data[0] == (BIT(7) | steps[i].cache));
		assert(!u.mixer_dirty && !u.mixer_zero_pending && !u.mkii_output.failed);
	}

	for (unsigned int i = 0; i < ARRAY_SIZE(masks); i++) {
		u32 ch = i % 2, mask = masks[i], pulse = BIT(12 + ch);
		u32 gain = ((1 - ch) << 28) | GAINS; /* opposite input selected */
		const struct motion changes[] = {
			{ .word = 0, .bit = BIT(6 * (1 - ch)) }, /* peer source */
			{ .word = 0, .bit = BIT(6 * ch + (i < 2)) }, /* other relay */
			{ .word = 0, .bit = BIT(10) }, { .word = 0, .bit = BIT(5) },
			{ .word = 0, .bit = BIT(24) }, { .word = 0, .bit = BIT(2) },
			{ .word = 0, .bit = BIT(8) }, { .word = 0, .bit = BIT(3) },
			{ .word = 0, .bit = BIT(9) }, { .word = 2, .bit = BIT(20) },
			{ .word = 2, .bit = BIT(0) }, { .word = 2, .bit = BIT(16) },
			{ .word = 2, .bit = BIT(17) }, { .word = 2, .bit = BIT(31) },
			{ .word = 2, .bit = BIT(8) }, /* HP1 raw 193 */
			{ .word = 3, .bit = BIT(0) }, { .word = 3, .bit = BIT(6) },
			{ .word = 3, .bit = BIT(13 - ch) }, { .word = 3, .bit = BIT(14) },
			{ .word = 6, .bit = BIT(31) }, { .word = 6, .bit = BIT(8) },
			{ .word = 6, .bit = BIT(28) }, { .word = CUSTOM, .bit = 1 - ch },
			{ .word = UNISON, .bit = ch }, { .word = SEND }, { .word = RATE },
			{ .word = UNISON, .bit = 1 - ch, .no_page = true },
			{ .word = CUSTOM, .bit = ch, .no_page = true },
			{ .word = SEND, .no_page = true }, { .word = RATE, .no_page = true },
		};

		for (u32 on = 0; on <= 1; on++) {
			/* MIC peer and both stored PAD bits, even when switching to LINE. */
			u32 before = ((BIT(1) | BIT(7)) & ~mask) | (on ? 0 : mask);
			u32 after = before ^ mask;

			setup_panel(NORMAL, true, true, PARKED, before, gain);
			request[0] = 16 + i;
			request[1] = on;
			assert(send() == 1 && ticks == 5 && writes == 6);
			assert(registers[0] == ua_mixer_setting_reg(0) && registers[1] == registers[0] + 4);
			assert(values[0] == ((mask << 16) | (after & mask)) && !values[1]);
			assert(registers[3] == registers[0] && registers[4] == registers[1]);
			assert(!values[3] && !values[4] && wr == 10 && rd == wr);
			assert(u.mixer_rb_data[0] == after && u.mixer_rb_data[3] == gain);
			assert(u.mixer_rb_data[2] == PARKED && u.mkii_output.manual == 10);
			check_row(!(after & (BIT(0) | BIT(6))) ? "relays mask 15\n" :
				  ch ? "relays mask 7\n" : "relays mask 11\n");
			assert(send() == -ESTALE && writes == 6);
			request[2] = u.mixer_rb_generation;
			assert(send() == -EALREADY && writes == 6);
		}
		for (unsigned int j = 0; j < ARRAY_SIZE(unsafe); j++) {
			setup_panel(NORMAL, true, true, PARKED ^ unsafe[j], 0, gain);
			request[0] = 16 + i;
			check_row("relays mask 0\n");
			assert(send() == -ESTALE && !writes);
		}
		for (unsigned int j = 0; j < ARRAY_SIZE(changes); j++) {
			for (int tick = 1; tick <= 5; tick++) {
				preamp_setup(NORMAL, 16 + i);
				motion = changes[j];
				motion.tick = tick;
				if (tick == 1)
					assert(send() == -ESTALE && !writes && !u.mkii_output.failed);
				else
					assert(send() == -EIO && u.mkii_output.failed &&
					       writes == (tick == 2 ? 3 : 6));
				assert(ticks == tick);
			}
		}
		/* Valid HP and focus movement cancels an older click but is
		 * independent after publication, including under a pulse. */
		const struct motion independent[] = {
			{ .word = 0, .bit = BIT(26) | BIT(27) },
			{ .word = 2, .bit = BIT(14) }, { .word = 3, .bit = BIT(28) },
		};
		for (unsigned int j = 0; j < ARRAY_SIZE(independent); j++) {
			for (int tick = 1; tick <= 4; tick++) {
				preamp_setup(PULSE_RELAY, 16 + i);
				motion = independent[j];
				motion.tick = tick;
				if (tick == 1)
					assert(send() == -ESTALE && !writes);
				else
					assert(send() == 1 && writes == 6 && ticks == 7);
				assert(u.mkii_output.manual == 11u + tick);
			}
		}
		preamp_setup(DELAYED_RELAY, 16 + i);
		assert(send() == 1 && ticks == 6 && u.mkii_output.manual == 10);
		preamp_setup(PULSE_RELAY, 16 + i);
		assert(send() == 1 && ticks == 7 && u.mkii_output.manual == 10);
		assert(u.mkii_output.since == 16 && u.mkii_output.gain_mask == 3);
		/* The gain mask is already zero during the pulse. Ownership
		 * loss must still be detected without a new generation. */
		preamp_setup(PULSE_RELAY, 16 + i);
		motion = (struct motion){ .tick = 4, .word = UNISON, .bit = 1 - ch, .no_page = true };
		assert(send() == -EIO && ticks == 4 && u.mkii_output.failed);
		setup_panel(NORMAL, true, true, PARKED, 0, gain);
		request[0] = 16 + i;
		motion = (struct motion){ .tick = 4, .word = 3, .bit = BIT(29) };
		assert(send() == -EIO && ticks == 4 && u.mkii_output.failed);
		preamp_setup(STUCK_RELAY, 16 + i);
		assert(send() == -EIO && ticks == 35 && u.mkii_output.failed);
		/* A whole pulse between wakes may end with the target. An
		 * early fall, a late edge or another pulse always fails. */
		preamp_setup(NORMAL, 16 + i);
		motion = (struct motion){ .tick = 2, .word = 3, .bit = pulse };
		assert(send() == 1 && ticks == 5 && u.mkii_output.manual == 10);
		const int scenarios[] = { DELAYED_RELAY, NORMAL, PULSE_RELAY };
		const int edges[] = { 2, 4, 7 };
		for (unsigned int j = 0; j < ARRAY_SIZE(edges); j++) {
			preamp_setup(scenarios[j], 16 + i);
			motion = (struct motion){ .tick = edges[j], .word = 3, .bit = pulse };
			assert(send() == -EIO && ticks == edges[j] && u.mkii_output.failed);
		}
	}

	for (unsigned int ch = 0; ch < 2; ch++) {
		for (u32 code = 0; code <= 63; code++) {
			u32 gain = (code << (6 * ch)) | (28u << (6 * (1 - ch)));

			setup_panel(NORMAL, true, true, PARKED, BIT(0) | BIT(6), gain);
			request[0] = 16 + 1 - ch;
			request[1] = 0;
			if (code && code <= 38) {
				check_row("relays mask 3\n");
				assert(send() == 1 && writes == 6);
			} else {
				check_row("relays mask 0\n");
				assert(send() == -ESTALE && !writes);
			}
		}
		setup_panel(NORMAL, true, true, PARKED, BIT(6 * ch) | BIT(6 * ch + 1), GAINS);
		request[0] = 18 + ch;
		request[1] = 0;
		assert(send() == -ESTALE && !writes); /* no clearing stored LINE PAD */
		for (u32 pulse = 12; pulse <= 13; pulse++) {
			setup_panel(NORMAL, true, true, PARKED, 0, GAINS | BIT(pulse));
			request[0] = 16 + ch;
			check_row("relays mask 0\n");
			assert(send() == -ESTALE && !writes);
		}
	}
}

static void test_preamp_guards(unsigned int first)
{
	const u32 excluded[] = { BIT(2), BIT(8), BIT(3), BIT(9), BIT(24) };
	int total = first == 8 ? 14 : 6;

	for (unsigned int ch = 0; ch < 2; ch++) {
		for (unsigned int i = 0; i < ARRAY_SIZE(excluded); i++) {
			setup_panel(NORMAL, true, true, LIVE, excluded[i], GAINS);
			check_row("outputs since 0 manual 10\ngains mask 0 raw 28 29\n");
			request[0] = first + ch;
			request[1] = first == 8 ? 10 : 1;
			assert(send() == -ESTALE && !writes);
		}
		for (unsigned int bit = 12; bit <= 13; bit++) {
			setup_panel(NORMAL, true, true, LIVE, 0, GAINS | BIT(bit));
			check_row("outputs since 10 manual 10\ngains mask 0 raw 28 29\n");
			request[0] = first + ch;
			request[1] = first == 8 ? 10 : 1;
			assert(send() == -ESTALE && !writes);
		}
		for (unsigned int line = 0; line <= 1; line++) {
			for (u32 raw = 0; raw <= 63; raw++) {
				u32 codes = (raw << (6 * ch)) | (28u << (6 * (1 - ch)));
				bool eligible = (line || raw) && raw <= 56;
				char row[90];

				setup_panel(NORMAL, true, true, LIVE, line << (6 * ch), codes);
				snprintf(row, sizeof(row), "outputs since 10 manual 10\ngains mask %u raw %u %u\n",
					 eligible ? 3 : BIT(1 - ch), codes & 63, codes >> 6);
				check_row(row);
				request[0] = first + ch;
				request[1] = first == 8 ? (raw == 56 ? 10 : 65) : 1;
				if (eligible)
					assert(send() == 1 && writes == total);
				else
					assert(send() == -ESTALE && !writes && !ticks);
			}
		}
		preamp_setup(NORMAL, first + ch);
		u.audio.preamp[ch].custom = true;
		check_row("outputs since 0 manual 10\ngains mask 0 raw 28 29\n");
		u.audio.preamp[ch].custom = false;
		assert(send() == -ESTALE && !writes);
		mutex_lock(&u.lock);
		u.audio.preamp[ch].unison_owned = true;
		sample();
		mutex_unlock(&u.lock);
		check_row(ch ? "outputs since 11 manual 11\ngains mask 1 raw 28 29\n" :
			       "outputs since 11 manual 11\ngains mask 2 raw 28 29\n");
		request[2] = 11;
		assert(send() == -ESTALE && !writes);
		request[0] = first + (1 - ch);
		assert(send() == 1 && writes == total);
	}
}

static void test_preamp_motion(unsigned int first)
{
	int total = first == 8 ? 14 : 6;

	for (unsigned int ch = 0; ch < 2; ch++) {
		const struct motion unsafe[] = {
			{ .word = 0, .bit = BIT(6 * ch) }, /* equally eligible, wrong source */
			{ .word = 0, .bit = BIT(9) }, { .word = 0, .bit = BIT(3) },
			{ .word = 0, .bit = BIT(24) }, { .word = 0, .bit = BIT(2) },
			{ .word = 0, .bit = BIT(8) }, { .word = 3, .bit = BIT(12) },
			{ .word = 3, .bit = BIT(13) },
			/* Third gain code during a gain edit, reserved code during a switch. */
			{ .word = 3, .bit = BIT(ch * 6 + (first == 8 ? 0 : 5)) },
			{ .word = CUSTOM, .bit = ch }, { .word = UNISON, .bit = ch },
			{ .word = CUSTOM, .bit = ch, .no_page = true },
			{ .word = UNISON, .bit = ch, .no_page = true },
			{ .word = 3, .bit = BIT(12), .no_page = true },
			{ .word = 0, .bit = BIT(ch * 6), .no_page = true },
		};
		const struct motion independent[] = {
			{ .word = 0, .bit = BIT(27) }, { .word = 2, .bit = BIT(14) },
			{ .word = 3, .bit = BIT(28) }, { .word = 6, .bit = BIT(31) },
			{ .word = 0, .bit = BIT(6 * (1 - ch)) },
			{ .word = 0, .bit = BIT(6 * (1 - ch) + 4) },
			{ .word = 0, .bit = BIT(6 * ch + (first == 12 ? 5 : 4)) },
			{ .word = 3, .bit = BIT(6 * (1 - ch)) },
			{ .word = CUSTOM, .bit = 1 - ch },
			{ .word = UNISON, .bit = 1 - ch },
		};
		for (unsigned int i = 0; i < ARRAY_SIZE(unsafe); i++) {
			for (int tick = 1; tick <= 5; tick++) {
				preamp_setup(NORMAL, first + ch);
				motion = unsafe[i];
				motion.tick = tick;
				if (tick == 1)
					assert(send() == -ESTALE && !writes && !u.mkii_output.failed);
				else
					assert(send() == -EIO && u.mkii_output.failed &&
					       writes == (tick == 2 ? total / 2 : total));
				assert(ticks == tick);
			}
		}
		for (unsigned int i = 0; i < ARRAY_SIZE(independent); i++) {
			for (int tick = 1; tick <= 4; tick++) {
				preamp_setup(NORMAL, first + ch);
				motion = independent[i];
				motion.tick = tick;
				if (tick == 1)
					assert(send() == -ESTALE && !writes && !u.mkii_output.failed);
				else
					assert(send() == 1 && writes == total &&
					       !u.mkii_output.failed);
				assert(u.mkii_output.manual == 11u + tick &&
				       u.mkii_output.since == u.mkii_output.manual);
			}
		}
		/* No-page ownership blip after target and zero ACK. The next
		 * baseline still includes the superseding independent motion.
		 */
		preamp_setup(NORMAL, first + ch);
		motion = (struct motion){ .tick = 4, .word = CUSTOM, .bit = 1 - ch, .no_page = true };
		assert(send() == 1 && writes == total && u.mkii_output.manual == 14);
		assert(u.mkii_output.since == 14 && u.mkii_output.gain_mask == 3);
		/* Exact GainC confirmation rejects code 57. During a switch,
		 * an eligible gain movement instead expires the gesture.
		 */
		preamp_setup(NORMAL, first + ch);
		motion = (struct motion){ .tick = 4, .word = 3, .bit = BIT(ch * 6) };
		if (first == 8)
			assert(send() == -EIO && writes == 14 && u.mkii_output.failed);
		else
			assert(send() == 1 && writes == 6 && u.mkii_output.manual == 15);
	}
}

static void test_preamp_batch(unsigned int first)
{
	const struct {
		int scenario;
		unsigned int index;
	} denied[] = {
		{ LATE_STOP, U32_MAX }, { CANCEL_STAGE, U32_MAX },
		{ NORMAL, first == 8 ? 3 : 0 }, { NORMAL, 17 }, { NORMAL, 16 },
	};
	const int after[] = { NO_ACK, NO_ZERO_ACK, BAD_PAGE, STALL, STOP_AFTER, STOP_ZERO,
		STOP_FINAL, REVERSE, KEEP_OLD, REMOVE, DEVICE_LOST, DAMAGED, STALE_SEQ, BAD_WR,
		LOST_WR, TRANSIENT_WR, RETREAT, TRANSIENT_ZERO, BAD_ADMISSION, BAD_ROUTE };
	const u64 corrupt[] = { BIT(0), BIT(3), BIT(16), BIT(17), BIT(2), BIT_ULL(37) };
	int total = first == 8 ? 14 : 6;

	unsigned int other = first == 20 ? first : first + 1;

	preamp_setup(COMPETING, first);
	assert(send() == 1 && writes == total && ticks == 5);
	preamp_setup(LATE_ACK, first);
	assert(send() == 1 && writes == total && ticks == 8 && wr == 10 && rd == wr);
	for (unsigned int i = 0; i < ARRAY_SIZE(denied); i++) {
		u32 saved[UA_MIXER_BATCH_COUNT];

		if (first != 8 && (denied[i].index == 17 || denied[i].index == 16))
			continue;
		preamp_setup(denied[i].scenario, other);
		deny_index = denied[i].index;
		for (unsigned int j = 0; j < ARRAY_SIZE(saved); j++)
			saved[j] = u.mixer_val[j] = 0xa53c7f00 + j;
		assert(send() == -ESTALE && !writes && !u.mkii_output.failed);
		assert(!u.mixer_dirty && !u.mixer_zero_pending && u.mixer_seq_wr == 8);
		assert(!memcmp(u.mixer_val, saved, sizeof(saved)));
		for (unsigned int j = 0; j < ARRAY_SIZE(saved); j++)
			assert(!u.mixer_mask[j]);
		mutex_lock(&u.lock);
		ua_mixer_flush_settings(&u);
		mutex_unlock(&u.lock);
		assert(!writes);
	}
	for (unsigned int i = 0; i < ARRAY_SIZE(corrupt); i++) {
		preamp_setup(NORMAL, first);
		corrupt_pending = corrupt[i];
		assert(send() == -EIO && writes == total / 2 && u.mkii_output.failed);
	}
	for (unsigned int i = 0; i < ARRAY_SIZE(after); i++) {
		preamp_setup(after[i], other);
		assert(send() == -EIO && u.mkii_output.failed);
		int count = writes;
		assert(count == total / 2 || count == total);
		u.shutdown = false;
		wr = rd = u.mixer_seq_wr; /* even an eventual ACK cannot restart the flush */
		mutex_lock(&u.lock);
		ua_mixer_flush_settings(&u);
		mutex_unlock(&u.lock);
		request[0] = 2;
		request[1] = 1;
		assert(send() == -EIO && writes == count);
	}
	const int phases[] = { 1, 2, 5 };
	for (unsigned int i = 0; i < ARRAY_SIZE(phases); i++) {
		for (int kind = CLOCK_LOSS; kind <= SIGNAL; kind++) {
			preamp_setup(NORMAL, other);
			interrupt_tick = phases[i];
			interrupt_kind = kind;
			if (!i)
				assert(send() == -ESTALE && !writes && !u.mkii_output.failed);
			else if (kind == SIGNAL)
				assert(send() == 1 && writes == total && cancelled);
			else
				assert(send() == -EIO && writes == (i == 1 ? total / 2 : total) &&
				       u.mkii_output.failed);
		}
	}
}

/* Keep the same cache, lease, readback and sequence across dissimilar puts. */
static int edit(int op, int target)
{
	ticks = writes = 0;
	request[0] = op;
	request[1] = target;
	request[2] = u.mixer_rb_generation;
	request[3] = now + 700 * NSEC_PER_MSEC;
	return send();
}

static void test_link(void)
{
	const int inputs[] = {8, 9, 12, 13, 14, 15, 16, 17, 18, 19};
	const int outputs[][2] = {{1, 120}, {2, 0}, {5, 120}, {6, 1}, {7, 1}};

	setup_panel(NORMAL, true, true, PARKED, LINE_PAIR ^ BIT(6), MATCHED);
	assert(edit(17, 1) == 1 && writes == 6);
	check_row("relays mask 3\nlink eligible 1\n");
	assert(edit(20, 1) == 1 && ticks == 5 && writes == 6);
	assert(values[0] == ((LINK_BITS << 16) | LINK_BITS | BIT(6)) && !values[1]);
	assert(registers[0] == ua_mixer_setting_reg(0) && registers[1] == registers[0] + 4);
	assert(registers[3] == registers[0] && registers[4] == registers[1]);
	assert(!values[3] && !values[4] && wr == 12 && rd == wr);
	assert(u.mixer_rb_data[0] == (LINE_PAIR | LINK_BITS) && u.mixer_rb_data[3] == MATCHED);
	check_row("outputs since 17 manual 10\ngains mask 0 raw 28 28\nrelays mask 0\nlink eligible 1\n");
	assert(send() == -ESTALE && writes == 6);
	assert(edit(20, 1) == -EALREADY && !writes);
	for (unsigned int i = 0; i < ARRAY_SIZE(inputs); i++) {
		int op = inputs[i];

		assert(edit(op, op < 10 ? 65 : op < 16) == -ESTALE && !writes);
	}
	for (unsigned int i = 0; i < ARRAY_SIZE(outputs); i++) {
		assert(edit(outputs[i][0], outputs[i][1]) == 1 && writes == 6);
		assert(u.mixer_rb_data[0] == (LINE_PAIR | LINK_BITS));
		check_row("gains mask 0 raw 28 28\nrelays mask 0\nlink eligible 1\n");
	}
	assert(edit(20, 0) == 1 && writes == 6 && wr == 24 && rd == wr);
	assert(values[0] == ((LINK_BITS << 16) | BIT(6)) && !values[1]);
	assert(u.mixer_rb_data[0] == LINE_PAIR && u.mkii_output.manual == 10);
	check_row("gains mask 3 raw 28 28\nrelays mask 0\nlink eligible 1\n");
	assert(edit(8, 65) == 1 && writes == 14);
	check_row("link eligible 0\n");
	assert(edit(9, 65) == 1 && writes == 14);
	check_row("link eligible 1\n");
	assert(edit(20, 1) == 1 && writes == 6 && u.mkii_output.manual == 10);

	/* An idle physical edge invalidates older gestures even if reversed. */
	mutex_lock(&u.lock);
	u.mixer_rb_data[0] ^= LINK_BITS;
	sample();
	u.mixer_rb_data[0] ^= LINK_BITS;
	sample();
	mutex_unlock(&u.lock);
	request[1] = 0;
	assert(send() == -ESTALE && writes == 6);
	assert(u.mkii_output.manual == u.mixer_rb_generation);
	check_row("link eligible 1\n");
	ua_mkii_mute_retire(&u);
	check_row("relays mask 0\nlink eligible 0\n");
	assert(edit(20, 0) == -ESTALE && !writes && u.mixer_rb_data[0] == (LINE_PAIR | LINK_BITS));
}

static void test_link_guards(void)
{
	for (int outputs = 0; outputs <= 1; outputs++) {
		setup_panel(NORMAL, outputs, false, BASE, LINE_PAIR | LINK_BITS, MATCHED);
		check_row(outputs ? "outputs since 0 manual 10\n" : "mute since 0\n");
		assert(send() == -ESTALE && !writes);
	}
	for (int linked = 0; linked <= 1; linked++) {
		u32 pair = LINE_PAIR | (linked ? LINK_BITS : 0);

		for (u32 code = 0; code <= 63; code++) {
			/* Matching nonzero stored flags including PAD on LINE. */
			setup_panel(NORMAL, true, true, LIVE, pair | 0xcb2, code | (code << 6));
			if (code && code <= 56) {
				check_row("link eligible 1\n");
				assert(edit(20, !linked) == 1 && writes == 6);
				assert(u.mixer_rb_data[0] == ((pair | 0xcb2) ^ LINK_BITS));
			} else {
				check_row("link eligible 0\n");
				assert(edit(20, !linked) == -ESTALE && !writes);
			}
		}
		for (u32 bit = 0; bit < 12; bit++) {
			setup_panel(NORMAL, true, true, PARKED, pair ^ BIT(bit), MATCHED);
			check_row("link eligible 0\n");
			assert(edit(20, !linked) == -ESTALE && !writes);
			if (linked || (BIT(bit) & LINK_BITS))
				assert(edit(2, 0) == -ESTALE && !writes);
		}
		setup_panel(NORMAL, true, true, LIVE, pair, GAINS);
		check_row("link eligible 0\n");
		assert(edit(20, !linked) == -ESTALE && !writes);
		setup_panel(NORMAL, true, true, LIVE, pair, MATCHED);
		u.audio.preamp[1].custom = true;
		check_row("link eligible 0\n");
		u.audio.preamp[1].custom = false;
		check_row("link eligible 0\n");
		assert(edit(20, !linked) == -ESTALE && !writes);
	}
}

static void test_link_motion(void)
{
	const struct motion changes[] = {
		{ .word = 0, .bit = BIT(2) }, { .word = 0, .bit = BIT(8) },
		{ .word = 0, .bit = BIT(24) }, { .word = 0, .bit = BIT(9) },
		{ .word = 0, .bit = BIT(6) }, { .word = 0, .bit = BIT(7) },
		{ .word = 3, .bit = BIT(12) }, { .word = 3, .bit = BIT(13) },
		{ .word = 3, .bit = BIT(5) }, { .word = 3, .bit = 28 << 6 },
		{ .word = CUSTOM, .bit = 0 }, { .word = UNISON, .bit = 1 },
		{ .word = CUSTOM, .bit = 1, .no_page = true },
		{ .word = UNISON, .bit = 0, .no_page = true },
		{ .word = FX }, { .word = FX, .no_page = true },
		{ .word = SEND, .no_page = true }, { .word = RATE, .no_page = true },
		{ .word = DETACH, .no_page = true }, { .word = HW_FREE, .no_page = true },
	};
	for (int linked = 0; linked <= 1; linked++) {
		u32 pair = LINE_PAIR | (linked ? LINK_BITS : 0);

		for (unsigned int i = 0; i < ARRAY_SIZE(changes); i++) {
			for (int tick = 1; tick <= 5; tick++) {
				setup_panel(NORMAL, true, true, LIVE, pair, MATCHED);
				motion = changes[i];
				motion.tick = tick;
				if (tick == 1)
					assert(edit(20, !linked) == -ESTALE && !writes && !u.mkii_output.failed);
				else
					assert(edit(20, !linked) == -EIO && u.mkii_output.failed &&
					       writes == (tick == 2 ? 3 : 6));
				assert(ticks == tick);
			}
		}
		/* Even a valid physical pair edge during an output is ambiguous. */
		setup_panel(NORMAL, true, true, LIVE, pair, MATCHED);
		motion = (struct motion){ .tick = 4, .word = 0, .bit = LINK_BITS };
		assert(edit(5, 120) == -EIO && writes == 6 && u.mkii_output.failed);
		setup_panel(NORMAL, true, true, LIVE, pair, MATCHED);
		motion = (struct motion){ .tick = 1, .word = 0, .bit = LINK_BITS };
		assert(edit(20, !linked) == -ESTALE && !writes && u.mkii_output.manual == 12);
	}

	/* A one-sided gain turn fails up to and including linked pages. */
	for (int tick = 2; tick <= 4; tick++) {
		preamp_setup(NORMAL, 20);
		motion = (struct motion){ .tick = tick, .word = 3, .bit = 1 };
		assert(send() == -EIO && u.mkii_output.failed && ticks == tick);
	}
	for (int scenario = TURN_AT_UNLINK; scenario <= TURN_AFTER_UNLINK; scenario++) {
		setup_panel(scenario, true, true, LIVE, LINE_PAIR | LINK_BITS, MATCHED);
		assert(edit(20, 0) == 1 && writes == 6 && u.mkii_output.manual > 10);
		check_row("gains mask 3 raw 29 28\nrelays mask 0\nlink eligible 0\n");
		assert(edit(20, 1) == -ESTALE && !writes);
	}
	preamp_setup(TURN_LINKED, 20);
	assert(send() == 1 && u.mkii_output.manual == 12);
	check_row("gains mask 0 raw 29 29\nrelays mask 0\nlink eligible 1\n");
	setup_panel(SELECT_AFTER, true, true, LIVE, LINE_PAIR, MATCHED | BIT(28));
	assert(edit(20, 1) == 1 && u.mkii_output.manual == 12 && u.mixer_rb_data[3] == MATCHED);
	preamp_setup(OTHER_RETURN, 20);
	assert(send() == 1 && u.mkii_output.manual == 15);
	preamp_setup(ONE_PROOF, 20);
	assert(send() == -EIO && u.mkii_output.failed && writes == 6);
	preamp_setup(GAP, 20);
	assert(send() == -EIO && u.mkii_output.failed && writes == 6);
}

static void next_page(void)
{
	mutex_lock(&u.lock);
	sample();
	mutex_unlock(&u.lock);
}

static void setup_send(int scenario)
{
	assert(!actors[0].refs && !actors[1].refs && !host.mutex);
	setup_panel(scenario, true, true, LIVE, 0, GAINS);
	mkii_direct = true;
	u.dsps_connected = true;
	u.lease.revision = 1;
	mock_actor = &actors[0];
	posts = pending = fail_post = 0;
	ring_error = 0;
	first_deadline = 0;
	next_page();
}

static int command(s64 op, s64 value)
{
	ticks = 0;
	request[0] = op;
	request[1] = value;
	request[2] = u.mixer_rb_generation;
	request[3] = now + 900 * NSEC_PER_MSEC;
	return send();
}

/* Simulate the worker entry with the actual lease's shared deadline. */
static int withdraw(void)
{
	int ret;

	assert(u.lease.queued && down_read_trylock(&u.ioctl_sem));
	mutex_lock(&host.mutex);
	mutex_lock(&u.lock);
	ret = ua_mkii_send_withdraw(&u, u.lease.expires + 2 * NSEC_PER_SEC);
	spin_lock(&u.audio.timer_lock);
	u.lease.failed = !!ret;
	u.lease.queued = false;
	ua_mkii_lease_empty_locked(&u);
	ua_mkii_lease_changed_locked(&u);
	spin_unlock(&u.audio.timer_lock);
	mutex_unlock(&u.lock);
	mutex_unlock(&host.mutex);
	up_read(&u.ioctl_sem);
	return ret;
}

static void active_edit(int scenario)
{
	setup_send(NORMAL);
	assert(command(3, 1) == 1);
	next_page();
	fault = scenario;
}

static void test_active_edits(void)
{
	const int allowed[][2] = {
		{1, 21}, {2, 1}, {5, 65}, {6, 0}, {7, 0},
		{8, 24}, {9, 25}, {12, 1}, {13, 1}, {14, 1}, {15, 1}
	};
	const int forbidden[] = {10, 11, 16, 17, 18, 19, 20, 21, 22};
	const int retired[] = {STOP_AFTER, STOP_ZERO, STOP_FINAL, RETIRE_SLOW, BAD_PAGE,
			       STALE_EDIT_PAGE, REVERSE};
	const int lost[] = {TRANSIENT_WR, RETREAT, TRANSIENT_ZERO, DIRTY_RETURN, DEVICE_LOST,
			    NO_ACK, NO_ZERO_ACK};

	for (unsigned int i = 0; i < ARRAY_SIZE(allowed); i++) {
		active_edit(NORMAL);
		u64 expires = u.lease.expires;
		check_row("outputs since 14 manual 10\ngains mask 3 raw 28 29\n");
		assert(command(allowed[i][0], allowed[i][1]) == 1);
		assert(!u.lease.queued && u.lease.expires == expires && posts == 1);
		assert(wr == 10 && rd == wr && writes == (i == 5 || i == 6 ? 14 : 6));
		check_row("sends revision 3 eligible 1\ndirect monitor input1\n");
		assert(command(23, 1) == 1 && command(3, 0) == 1);
	}

	setup_send(NORMAL);
	assert(command(4, 1) == 1 && mock_direct == 2);
	next_page();
	assert(command(5, 65) == 1 && writes == 6 && wr == rd && posts == 1);
	check_row("sends revision 3 eligible 1\ndirect monitor input2\n");
	check_row("headphone raw 65 talk 0\n");
	assert(command(4, 0) == 1 && !mock_direct);

	active_edit(NORMAL);
	assert(command(4, 1) == 1 && mock_direct == 3);
	assert(command(2, 1) == -ESTALE && !writes);
	next_page();
	assert(command(2, 1) == 1 && posts == 2);
	check_row("sends revision 5 eligible 1\ndirect monitor both\n");
	assert(command(4, 0) == 1);
	next_page();
	assert(command(3, 0) == 1);

	active_edit(NORMAL);
	u.mixer_rb_data[2] = PARKED;
	u.mixer_rb_data[0] = LINE_PAIR;
	u.mixer_rb_data[3] = MATCHED;
	next_page();
	check_row("gains mask 3 raw 28 28\nrelays mask 0\nlink eligible 0\n");
	for (unsigned int i = 0; i < ARRAY_SIZE(forbidden); i++)
		assert(command(forbidden[i], 1) < 0 && !writes && !u.lease.queued);
	assert(command(3, 0) == 1);

	for (unsigned int i = 0; i < ARRAY_SIZE(retired); i++) {
		active_edit(retired[i]);
		assert(command(8, 24) == -EIO && u.mkii_output.failed && u.lease.queued);
		assert(writes == 14 && rd == 10 && wr == rd && !u.mixer_dirty);
		for (int k = 0; k < 6; k++)
			assert(registers[k] == registers[k + 7] && !values[k + 7]);
		assert(command(23, 1) < 0 && !withdraw() && posts == 2 && !mock_direct);
	}

	active_edit(NORMAL);
	u.lease.expires = now + 30 * NSEC_PER_MSEC;
	u64 deadline = u.lease.expires + 2 * NSEC_PER_SEC;
	assert(command(2, 1) == -EIO && writes == 6 && rd == wr && u.lease.queued);
	assert(!withdraw() && posts == 2 && first_deadline == deadline);

	/* The lease alone expires on the last SEQ_RD before publication.
	 * The panel is fresh and the edit deadline has time remaining.
	 */
	active_edit(NORMAL);
	u.lease.expires = now + 30 * NSEC_PER_MSEC;
	interrupt_tick = 1;
	interrupt_kind = LEASE_EXPIRED;
	assert(command(2, 1) == -ESTALE && now == u.lease.expires && now < (u64)request[3]);
	interrupt_tick = 0;
	assert(!writes && !u.mixer_dirty && u.lease.queued && u.lease.revision == 4);
	assert(!withdraw() && posts == 2 && !mock_direct && !u.lease.owner && !u.lease.failed);

	active_edit(STOP_BEFORE);
	assert(command(2, 1) == -ESTALE && !writes && u.lease.queued);
	assert(!withdraw() && posts == 2);

	active_edit(CANCEL_STAGE);
	assert(command(2, 1) == -ESTALE && !writes && !u.lease.queued);
	cancelled = false;
	assert(command(3, 0) == 1);

	active_edit(NORMAL);
	ring_error = -EBUSY;
	assert(command(2, 1) == -ESTALE && !writes && u.lease.queued);
	ring_error = 0;
	assert(!withdraw() && posts == 2);

	active_edit(NORMAL);
	corrupt_pending = BIT_ULL(3);
	assert(command(8, 24) == -EIO && writes == 7 && u.lease.queued);
	assert(withdraw() && posts == 1);

	active_edit(RETIRE_SLOW);
	interrupt_tick = 4;
	interrupt_kind = PROOF_EXPIRED;
	assert(command(2, 1) == -EIO && writes == 3 && u.lease.queued);
	assert(withdraw() && posts == 1);

	for (unsigned int i = 0; i < ARRAY_SIZE(lost); i++) {
		active_edit(lost[i]);
		assert(command(2, 1) == -EIO && u.mkii_output.failed && u.lease.queued);
		assert(writes == (fault == NO_ZERO_ACK || fault == TRANSIENT_ZERO ? 6 : 3));
		assert(now <= u.lease.expires + 2 * NSEC_PER_SEC);
		rd = wr; /* even a later ACK cannot rescue lost proof */
		assert(withdraw() && posts == 1 && u.lease.failed && !u.lease.owner);
		check_row("outputs since 0 manual ");
		check_row("gains mask 0 raw 28 29\n");
		check_row(fault == DEVICE_LOST ? "sends revision 5 eligible 0\ndirect monitor unknown\n" :
						 "sends revision 5 eligible 0\ndirect monitor input1\n");
	}
}

static void test_send(void)
{
	setup_send(NORMAL);
	u.mkii_clock = UA_MKII_CLOCK_VERIFIED;
	next_page();
	check_row("sends revision 1 eligible 0\ndirect monitor off\n");
	assert(command(3, 1) < 0 && !writes && !posts);
	setup_panel(NORMAL, true, true, PARKED, LINE_PAIR, MATCHED);
	u.mkii_clock = UA_MKII_CLOCK_VERIFIED;
	next_page();
	check_row("gains mask 3 raw 28 28\nrelays mask 0\nlink eligible 0\n");
	assert(edit(16, 0) < 0 && edit(20, 1) < 0 && !writes);
	assert(edit(8, 24) == 1 && writes == 14);
	assert(edit(1, 120) == 1 && writes == 6);

	setup_send(NORMAL);
	added = NULL;
	assert(!ua_mkii_mute_init(&u) && added && !strcmp(added->name, "Twin MkII Mixer"));
	mkii_preamps = false;
	assert(command(3, 1) == -EPERM);
	mkii_preamps = true;
	assert(command(3, 2) == -EINVAL && command(4, -1) == -EINVAL);
	assert(command(21, 1) == -EINVAL && command(22, 1) == -EINVAL);
	assert(command(23, 0) == -EINVAL && command(23, 4) == -EINVAL);
	assert(command(3, 0) == -EALREADY && command(23, 1) == -ESTALE);
	assert(!posts && !writes);
	check_row("sends revision 1 eligible 1\ndirect monitor off\n");
	mutex_lock(&host.mutex);
	assert(command(3, 1) == -EBUSY && command(2, 1) == -EBUSY);
	mutex_unlock(&host.mutex);
	assert(command(3, 1) == 1 && mock_direct == 1 && posts == 1 && !writes);
	u64 first = u.lease.expires;
	check_row("sends revision 3 eligible 0\ndirect monitor input1\n");
	assert(command(4, 1) == -ESTALE && command(23, 1) == -ESTALE);
	mutex_lock(&u.lock);
	ua_mkii_send_service(&u, wr, rd); /* no new page yet */
	mutex_unlock(&u.lock);
	assert(!u.lease.queued);
	next_page();
	check_row("sends revision 3 eligible 1\ndirect monitor input1\n");
	mock_actor = &actors[1];
	assert(command(2, 1) == -ESTALE && command(8, 24) == -ESTALE);
	assert(command(23, 1) == -ESTALE && command(4, 1) == -ESTALE);
	assert(!u.lease.queued && u.lease.expires == first && posts == 1);
	mock_actor = &actors[0];
	assert(command(4, 1) == 1 && mock_direct == 3 && posts == 2);
	assert(u.lease.expires == first && command(23, 3) == -ESTALE);
	next_page();
	assert(command(23, 1) == -ESTALE && command(23, 3) == 1);
	assert(u.lease.expires > first && posts == 2 && !writes);
	check_row("sends revision 5 eligible 1\ndirect monitor both\n");
	assert(command(23, 3) == -ESTALE);
	mock_actor = &actors[1];
	assert(command(3, 0) == 1 && mock_direct == 2);
	next_page();
	assert(command(4, 0) == 1 && !mock_direct && !u.lease.owner);
	assert(!writes && posts == 4 && command(2, 1) == -ESTALE);
	next_page();
	request[2]--;
	assert(send() == -ESTALE && !writes);
	assert(command(2, 1) == 1 && writes == 6);

	setup_send(LATE_STOP);
	assert(command(3, 1) == -ESTALE && !posts && !u.lease.owner);
	/* A single bad observation must not disappear behind the next
	 * good service tick, even during a posted but unresolved edit. */
	for (int op = 0; op < 3; op++) {
		setup_send(NORMAL);
		assert(command(3, 1) == 1);
		next_page();
		ring_error = op == 0 ? -EIO : -EBUSY;
		assert(command(op == 0 ? 3 : op == 1 ? 4 : 23, op != 0) < 0);
		ring_error = 0;
		next_page();
		assert(u.lease.queued && command(23, 1) == -ESTALE && posts == 1);
		assert(!withdraw() && !mock_direct && posts == 2);
	}
	setup_send(STALE_SEND_PAGE);
	assert(command(3, 1) == -EIO && mock_direct == 1 && u.lease.queued);
	assert(!withdraw() && !mock_direct && posts == 2);
	setup_send(ABSENT_AFTER_POST);
	assert(command(3, 1) == -EIO && u.shutdown && u.lease.queued);
	assert(withdraw() && posts == 1);
	setup_send(KNOB);
	assert(command(4, 1) == -ESTALE && !posts);
	setup_send(NORMAL);
	u.audio.preamp[1].unison_owned = true;
	assert(command(3, 1) == -ESTALE && !posts);
	setup_send(NORMAL);
	u.mixer_mask[0] = 1;
	assert(command(4, 1) == -ESTALE && !posts);
	/* STOP or expiry on the last PCI read, after drain. */
	setup_send(STOP_ZERO);
	assert(command(4, 1) == -EIO && mock_direct == 2 && u.lease.queued);
	u.audio.running_subs = 0;
	assert(!withdraw() && !mock_direct && posts == 2);
	setup_send(NORMAL);
	interrupt_tick = 2;
	interrupt_kind = EXPIRE;
	assert(command(3, 1) == -EIO && mock_direct == 1 && u.lease.queued);
	interrupt_tick = 0;
	assert(!withdraw() && !mock_direct && posts == 2);

	setup_send(NORMAL);
	interrupt_tick = 2;
	interrupt_kind = PROOF_EXPIRED;
	assert(command(4, 1) == -EIO && mock_direct == -EIO && u.lease.queued);
	assert(withdraw() && posts == 1);

	setup_send(BAD_PAGE);
	assert(command(3, 1) == -EIO && u.lease.queued);
	assert(!withdraw() && !mock_direct && posts == 2);
	setup_send(NORMAL);
	assert(command(4, 1) == 1);
	next_page();
	interrupt_tick = 2;
	interrupt_kind = EXPIRE;
	assert(command(4, 0) == -EIO && !mock_direct && u.lease.queued);
	assert(!withdraw() && posts == 2); /* late OFF already proved zero */

	setup_send(CANCEL_AFTER_ZERO);
	assert(command(3, 1) == 1 && cancelled && !u.lease.queued);
	now += 201 * NSEC_PER_MSEC;
	mutex_lock(&u.lock);
	ua_mkii_send_service(&u, wr, rd);
	mutex_unlock(&u.lock);
	assert(!withdraw() && posts == 2);
	setup_send(NORMAL);
	assert(command(3, 1) == 1);
	next_page();
	interrupt_tick = 1;
	interrupt_kind = EXPIRE;
	assert(command(23, 1) == -ESTALE && u.lease.queued);
	interrupt_tick = 0;
	assert(!withdraw() && posts == 2);
	setup_send(NORMAL);
	assert(command(3, 1) == 1);
	mutex_lock(&u.lock);
	ua_mkii_send_service(&u, wr, rd - 1);
	mutex_unlock(&u.lock);
	assert(!withdraw() && posts == 2);
	setup_send(DEVICE_LOST);
	assert(command(3, 1) == -EIO && mock_direct == -EIO && u.lease.queued);
	assert(withdraw() && posts == 1);

	for (int fail = 0; fail <= 1; fail++) {
		setup_send(NORMAL);
		assert(command(4, 1) == 1);
		next_page();
		assert(command(3, 1) == 1);
		u.mixer_rb_data[3] |= BIT(12); /* transient input switch */
		next_page();
		u.mixer_rb_data[3] &= ~BIT(12);
		next_page();
		assert(u.lease.queued && command(23, 3) == -ESTALE);
		fail_post = fail ? 4 : 0;
		assert(withdraw() == (fail ? -EIO : 0));
		assert(posts == 4 && first_deadline && mock_direct == (fail ? -EIO : 0));
	}
}

int main(void)
{
	struct snd_ctl_elem_info info = {0};
	u64 since;
	u32 relays;
	bool link;

	reset(NORMAL);
	check_row("mute since 10\n");
	mutex_lock(&u.lock);
	assert(ua_mkii_mute_offer(&u, &since, &relays, &link) && since == (u64)request[2]);
	u.audio.running_subs = 1;
	assert(ua_mkii_mute_offer(&u, &since, &relays, &link) && !since);
	u.audio.running_subs = 3;
	u.audio.mkii_mute_stopped = true;
	assert(ua_mkii_mute_offer(&u, &since, &relays, &link) && !since);
	u.audio.mkii_mute_stopped = false;
	u.mkii_output.failed = true;
	assert(ua_mkii_mute_offer(&u, &since, &relays, &link) && !since);
	u.mkii_output.failed = false;
	u.mixer_rb_data[2] |= BIT(16);
	assert(ua_mkii_mute_offer(&u, &since, &relays, &link) && !since);
	u.mixer_rb_data[2] &= ~BIT(16);
	mkii_mute_on = false;
	assert(!ua_mkii_mute_offer(&u, &since, &relays, &link) && !writes);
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
	test_send();
	test_active_edits();
	test_preamp_profile();
	test_gain_steps();
	test_preamp_switches();
	test_relays();
	test_preamp_batch(16);
	test_preamp_batch(18);
	test_preamp_batch(20);
	test_link();
	test_link_guards();
	test_link_motion();
	const unsigned int preamp_ops[] = { 8, 12, 14 };
	for (unsigned int i = 0; i < ARRAY_SIZE(preamp_ops); i++) {
		test_preamp_guards(preamp_ops[i]);
		test_preamp_motion(preamp_ops[i]);
		test_preamp_batch(preamp_ops[i]);
	}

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
