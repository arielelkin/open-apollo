// SPDX-License-Identifier: GPL-2.0-only
#include <sys/types.h>

enum { UA_REG_AX_CONTROL = 1, UA_REG_DMA_CTRL, UA_REG_NOTIF_RATE_INFO, UA_REG_AX_CONNECT,
       UA_REG_NOTIF_STATUS, UA_REG_NOTIF_CLOCK_CFG, UA_REG_FPGA_REV, UA_REG_MIXER_SEQ_WR,
       UA_REG_MIXER_SEQ_RD };
enum { UA_RING_WRITE_PTR, UA_RING_DOORBELL, UA_RING_POSITION };
enum { UA_DIR_REC, UA_DIR_PLAY, UA_DIRS };
#define UA_RATE_48000 2
#define UA_CLOCK_INTERNAL 12
#define UA_AX_CLOCK_DOORBELL 4
#define UA_NOTIF_BIT_EVENT BIT(5)
#define UA_NOTIF_BIT_SRATE BIT(22)
#define UA_NOTIF_BIT_TRANSPORT BIT(4)
#define UA_DEV_APOLLO_TWIN_MKII 0x92
#define ua_clock_ack_mask() (UA_NOTIF_BIT_EVENT | UA_NOTIF_BIT_SRATE | UA_NOTIF_BIT_TRANSPORT)
#define ua_audio_clock_written(ua, idx) assert((idx) == 2)
#define ua_audio_hi_dwell(ua, idx) assert((idx) == 2)
#define ua_event_post(ua, type, data) ((void)0)
#define ua_ctl_notify_name(ua, name) ((void)0)
#define ua_io_desc_log(ua, dir, why) ((void)0)
#define snd_iprintf(buf, ...) k_logf(__VA_ARGS__)
#define ua_mkii_dsp_failure(ua) (dsp_fault ? "dsp_fault" : NULL)
#define ua_mkii_lease_blocked(ua) leased
#define ua_mkii_lease_blocked_locked(ua) (lockdep_assert_held(&(ua)->audio.timer_lock), leased)
#define spin_lock_irqsave(lock, flags) do { (flags) = 0; mutex_lock(lock); } while (0)
#define spin_unlock_irqrestore(lock, flags) do { assert(!(flags)); mutex_unlock(lock); } while (0)
#define ua_mkii_present(ua) present
#define ua_mkii_mute_observe(ua) ((void)0)
#define signal_pending(task) cancelled
#define NSEC_PER_MSEC 1000000ULL
#define ktime_get_boottime_ns() (jiffies * NSEC_PER_MSEC)
#define ua_strips_mkii_idle(ua) idle
#define ua_strips_start_mkii(ua, buf, count) (starts++, 0)
#define uid_eq(a, b) ((a) == (b))
#define current_euid() uid
#define GLOBAL_ROOT_UID 0
#define dev_get_drvdata(dev) ((dev)->driver)

struct ua_dsp_ring { bool live; u32 capacity, write_ptr, hw_pos, reg_base; };
struct ua_io_desc { bool valid; u32 count, hdr[6]; u16 ids[46]; };
struct ua_chan_map { u32 channels; u8 slot[16]; u16 ch_id[16]; };
struct ua_audio {
	struct mutex io_lock, timer_lock;
	bool mkii_mute_stopped;
	u32 dsp_service_count;
	struct ua_io_desc io_desc[2];
	u32 io_desc_bad_hdr[2][6];
	bool io_desc_bad[2], io_ready, io_map_active, io_layout_stale;
	u32 io_map_rate, buf_frame_size, rec_channels, play_channels;
	struct ua_chan_map chan_map[2];
	bool connected, transport_running, ax_fault_latch, dsp_service_running;
	u32 transport_gen, rate_index, sample_rate, clock_source, fw_rate_mask, clock_src_mask;
	bool mkii_clock_confirmed, clock_locked, clock_lock_valid;
	u32 clock_lock_changes, last_rate_info, rate_ack_sent, rate_acked;
	u32 clock_ack_last, clock_ack_count[3];
};
struct ua_device;
struct device { struct ua_device *driver; };
struct device_attribute;
static struct {
	bool (*payload_ready)(struct ua_device *, bool);
	unsigned long payload_until;
	u64 epoch;
	u32 n_instances, xact_count, xact_leaked;
	void *fence[2];
} host;
struct ua_device {
	struct mutex lock;
	atomic_t shutdown, pause_mask;
	struct ua_audio audio;
	struct { bool rings_allocated; struct ua_dsp_ring cmd, resp; } dsp[2];
	struct { struct device dev; } *pdev;
	typeof(host) *host;
	enum ua_mkii_clock mkii_clock;
	u32 num_dsps, device_type, mixer_rb_data[40], mixer_rb_generation;
	u32 mixer_seq_wr, mixer_mask[UA_MIXER_BATCH_COUNT];
	u64 mixer_zero_pending;
	bool mixer_ready, mixer_dirty;
	u64 mkii_panel_sample_ns;
	struct { bool busy, direct_busy, failed, mailbox_lost; } mkii_output;
	bool mkii_pcm_used, removed, mixer_rb_seen, mkii_duplex, dsps_connected, aceface_done, dsp_inherited;
	bool mkii_prepared, mkii_pcm_open, mkii_pcm_failed;
};
static struct ua_device unit;
static struct device dev = { .driver = &unit };
static enum {
	OK, DROP,
	/* All failures above PARTIAL must leave both DSP rings untouched. */
	NO_ACK, NO_LOCK, LOST, CHANGED_DESC, NO_PANEL, UNPLUG, BAD_LOCK, CANCEL,
	LEASE, RELOCK_441, BACKSLIDE, BAD_REC, BAD_PLAY, TRANSIENT_DESC, DELAYED,
	BAD_HEADER, TRANSIENT_PANEL, OLD_PANEL, INCONSISTENT, MIXER_BUSY, EXPIRED, RETIRED,
	PARTIAL, NO_ADVANCE, STALLED, BAD_DESC, NO_POST_PANEL, BAD_READ, LATE_LOSS,
	KNOB, LATE_CANCEL, LATE_UNPLUG, MIXER_LOST, EXPIRED_LATE, SCENARIOS
} fault;
static u32 regs[64], uid, configs, bells, sends, starts, polls, holds;
static bool transient_bad, present, idle, leased, dsp_fault, cancelled;
static bool mixer_mailbox = true, mkii_preamps, rate_ack_real = true, post_start_clock = true, rate_change, adopt_fw_rate;
static void msleep(unsigned int ms);

static u32 ua_read(struct ua_device *ua, u32 reg)
{
	lockdep_assert_held(&ua->lock);
	assert(!atomic_read(&ua->shutdown) && reg < ARRAY_SIZE(regs));
	return regs[reg];
}

static void ua_write(struct ua_device *ua, u32 reg, u32 value)
{
	lockdep_assert_held(&ua->lock);
	if (reg == UA_REG_NOTIF_CLOCK_CFG)
		assert(value == 0x20c && !bells && ++configs == 1);
	else if (reg == UA_REG_AX_CONNECT) {
		assert(++bells == 1 && value == 4 && regs[UA_REG_NOTIF_CLOCK_CFG] == 0x20c);
		if (fault != NO_ACK)
			regs[UA_REG_NOTIF_STATUS] = UA_NOTIF_BIT_EVENT;
	} else
		assert(reg == UA_REG_NOTIF_STATUS && !value);
	regs[reg] = value;
}

static void ua_io_desc_fetch(struct ua_device *ua, unsigned int dir, struct ua_io_desc *d)
{
	lockdep_assert_held(&ua->audio.io_lock);
	*d = ua->audio.io_desc[dir];
	if (dir == UA_DIR_REC) {
		if ((bells && fault == EXPIRED) || (sends && fault == EXPIRED_LATE))
			jiffies += 200;
		if (bells && fault == RETIRED)
			ua->audio.mkii_mute_stopped = true;
	}
	if (transient_bad || (sends && fault == BAD_DESC) ||
	    (bells && ((fault == BAD_REC && dir == UA_DIR_REC) ||
		       (fault == BAD_PLAY && dir == UA_DIR_PLAY))))
		d->valid = false;
	if (bells && fault == BAD_HEADER)
		d->hdr[0]++;
	if (bells && fault == CHANGED_DESC)
		d->ids[0]++;
}

static int ua_dsp_ring_send_raw(struct ua_device *ua, unsigned int i, u32 cmd,
				u32 rate, u32 a, u32 b)
{
	struct ua_dsp_ring *r = &ua->dsp[i].cmd;

	assert(ua_read(ua, UA_REG_NOTIF_RATE_INFO) == 0x201 && i == sends++);
	assert(cmd == 0x001a0002 && rate == 48000 && !a && !b);
	if (fault == PARTIAL && i)
		return -ENOSPC;
	if (fault == NO_ADVANCE && i == 1)
		return 0;
	regs[r->reg_base + UA_RING_WRITE_PTR] = ++r->write_ptr;
	regs[r->reg_base + UA_RING_DOORBELL] = r->write_ptr;
	if (fault != STALLED || i)
		regs[r->reg_base + UA_RING_POSITION] = r->write_ptr;
	return 0;
}

/* driver */

static ssize_t request(void) { return mkii_clock_48k_store(&dev, NULL, "48000", 5); }
static ssize_t start(void) { return mkii_strips_start_store(&dev, NULL, "pins", 4); }

static void sample(u32 word)
{
	regs[UA_REG_NOTIF_RATE_INFO] = word;
	ua_clock_lock_update(&unit, word);
}

static void msleep(unsigned int ms)
{
	jiffies += ms;
	if (ms == 10) {
		lockdep_assert_held(&unit.lock);
		assert(fault == NO_ACK);
		return;
	}
	assert(unit.mkii_clock == UA_MKII_CLOCK_PENDING);
	report(&unit);
	assert(K_HAS("mkii_clock pending"));
	assert(!mutexes_held && request() == -EALREADY && start() < 0 && !starts);
	mutex_lock(&unit.lock);
	if (ms == UA_RATE_POLL_MS) {
		assert(++polls <= UA_RATE_POLL_MAX_MS / UA_RATE_POLL_MS);
		if (fault == DELAYED)
			jiffies += UA_RATE_POLL_MAX_MS;
		if (fault == TRANSIENT_DESC) {
			/* Two service reads between polls. The second clears io_desc_bad. */
			mutex_lock(&unit.audio.io_lock);
			transient_bad = true;
			ua_io_desc_read_locked(&unit, "service", false);
			transient_bad = false;
			ua_io_desc_read_locked(&unit, "service", false);
			mutex_unlock(&unit.audio.io_lock);
		}
		if (fault != NO_PANEL) {
			unit.mixer_rb_generation++;
			if (fault != OLD_PANEL)
				unit.mkii_panel_sample_ns = ktime_get_boottime_ns();
			if (fault == TRANSIENT_PANEL) {
				unit.mixer_rb_data[39] = U32_MAX;
				service_panel(&unit);
				unit.mixer_rb_data[39] = 0;
			}
			service_panel(&unit);
		}
		if (fault == MIXER_BUSY)
			unit.mixer_dirty = true;
		if (fault == CANCEL)
			cancelled = true;
		if (fault == LEASE)
			leased = true;
		if (fault == UNPLUG)
			atomic_set(&unit.shutdown, 1);
		else if (fault == LOST)
			unit.audio.dsp_service_running = false;
		else if (fault == DROP && polls == 1)
			sample(0x100);
		else if (fault == RELOCK_441) {
			sample(0x100);
			sample(0x101);
			sample(0x201);
		} else if (fault == BACKSLIDE) {
			sample(0x201);
			sample(0x101);
			sample(0x201);
		} else if (fault == BAD_LOCK)
			sample(0x200);
		else if (fault != NO_LOCK) {
			sample(0x201);
			if (fault == INCONSISTENT)
				regs[UA_REG_NOTIF_RATE_INFO] = 0x101;
		}
	} else {
		assert(ms == 1500 && sends == 2 && ++holds == 1);
		if (fault != NO_POST_PANEL) {
			unit.mixer_rb_generation++;
			unit.mkii_panel_sample_ns = ktime_get_boottime_ns();
		}
		if (fault == MIXER_LOST)
			regs[UA_REG_MIXER_SEQ_RD]--;
		if (fault == LATE_CANCEL)
			cancelled = true;
		if (fault == LATE_UNPLUG)
			atomic_set(&unit.shutdown, 1);
		if (fault == LATE_LOSS || fault == BAD_READ) {
			sample(fault == LATE_LOSS ? 0x200 : U32_MAX);
			sample(0x201);
		}
		if (fault == KNOB)
			unit.mixer_rb_data[2]++;
	}
	mutex_unlock(&unit.lock);
}

static void reset(void)
{
	static typeof(*unit.pdev) pci;
	struct ua_audio *a = &unit.audio;

	k_log_reset();
	memset(regs, 0, sizeof(regs));
	uid = configs = bells = sends = starts = polls = holds = 0;
	present = idle = true;
	cancelled = leased = dsp_fault = false;
	fault = OK;
	host = (typeof(host)){ .epoch = 2 };
	unit = (struct ua_device){ .pdev = &pci, .host = &host, .num_dsps = 2,
		.mkii_duplex = true, .mixer_rb_seen = true,
		.mkii_panel_sample_ns = ktime_get_boottime_ns(), .dsps_connected = true, .aceface_done = true,
		.device_type = UA_DEV_APOLLO_TWIN_MKII, .mixer_rb_data = { 65, 0, BIT(16), 28 + (30 << 6) } };
	a->connected = a->dsp_service_running = a->io_ready = a->io_map_active = true;
	a->clock_locked = a->clock_lock_valid = true;
	a->dsp_service_count = 8;
	unit.mixer_ready = true;
	unit.mixer_seq_wr = regs[UA_REG_MIXER_SEQ_WR] = regs[UA_REG_MIXER_SEQ_RD] = 3;
	a->sample_rate = a->io_map_rate = 48000;
	a->rate_index = 2;
	a->clock_source = 12;
	a->clock_src_mask = 0x1421;
	a->fw_rate_mask = 0x7e;
	a->last_rate_info = regs[UA_REG_NOTIF_RATE_INFO] = 0x101;
	a->rate_ack_sent = 1;
	a->rate_acked = 44100;
	a->buf_frame_size = 8192;
	a->rec_channels = 34;
	a->play_channels = 46;
	a->chan_map[UA_DIR_PLAY] = (struct ua_chan_map){
		10, {0,1,30,31,20,21,22,23,28,29},
		{0x901,0x902,0xa03,0xa04,0x701,0x702,0x703,0x704,0xa01,0xa02} };
	a->chan_map[UA_DIR_REC] = (struct ua_chan_map){
		16, {0,1,26,27,18,19,20,21,16,17,28,29,30,31,32,33},
		{1,2,0x901,0x902,0x701,0x702,0x703,0x704,0x501,0x502,0x201,0x202,
		 0x203,0x204,0xb01,0xb02} };
	regs[UA_REG_DMA_CTRL] = 7;
	for (unsigned i = 0; i < 2; i++) {
		u32 base = 16 + 8 * i;
		a->io_desc[i].valid = true;
		a->io_desc[i].count = i == UA_DIR_REC ? 34 : 46;
		unit.dsp[i].rings_allocated = true;
		unit.dsp[i].cmd = (struct ua_dsp_ring){true, UA_RING_MAX_SIZE, 3-i, 0, base};
		unit.dsp[i].resp = (struct ua_dsp_ring){true, UA_RING_MAX_SIZE, 0, 0, base + 4};
		regs[base] = regs[base+1] = regs[base+2] = 3-i;
	}
}

int main(void)
{
	reset();
	unit.mkii_duplex = false;
	report(&unit);
	assert(!K_HAS("mkii_clock"));
	unit.mkii_duplex = true;
	report(&unit);
	assert(K_HAS("mkii_clock new confirmed 0 pcm_failed 0"));
	uid = 1000;
	assert(request() == -EPERM);
	uid = 0;
	assert(mkii_clock_48k_store(&dev, NULL, "48000\n", 6) == -EINVAL);
	assert(mkii_clock_48k_store(&dev, NULL, "44100", 5) == -EINVAL);
	assert(!configs && !bells && !sends && start() < 0 && unit.mkii_clock == UA_MKII_CLOCK_NEW);
	for (int i = OK; i < SCENARIOS; i++) {
		reset();
		fault = i;
		if (i == OLD_PANEL)
			unit.mkii_panel_sample_ns -= NSEC_PER_MSEC;
		fprintf(stderr, "clock scenario %d\n", i);
		if (i == OK || i == DROP) {
			assert(request() == 5 && sends == 2 && polls == (i == DROP ? 2u : 1u));
			assert(unit.mkii_clock == UA_MKII_CLOCK_VERIFIED && unit.audio.mkii_clock_confirmed);
			assert(K_HAS("rate ack 48000 Hz to the DSPs (MkII idle clock)"));
			assert(K_HAS("MkII idle clock verified at 48000 Hz"));
			report(&unit);
			assert(K_HAS("mkii_clock verified confirmed 1 pcm_failed 0"));
			assert(!ua_mkii_native_clock(&unit));
			assert(unit.audio.clock_lock_changes == (i == DROP ? 2u : 0u));
			assert(!starts && start() == 4 && starts == 1);
			sample(0x200);
			sample(0x201);
			assert(unit.mkii_pcm_failed && start() < 0 && starts == 1);
		} else {
			assert(request() < 0 && !K_HAS("verified"));
			assert(K_HAS("MkII idle clock failed during "));
			if (i == NO_ACK)
				assert(K_HAS("during clock acknowledgment"));
			if (i == NO_LOCK) {
				assert(K_HAS("during firmware lock"));
				assert(polls * UA_RATE_POLL_MS == 4000);
			}
			assert(sends == (i < PARTIAL ? 0u : 2u));
			if (i == PARTIAL) {
				assert(!unit.audio.rate_acked);
				assert(K_HAS("during DSP acknowledgment"));
			}
			if (i == STALLED)
				assert(K_HAS("during post-ack verification"));
			assert(unit.mkii_clock == UA_MKII_CLOCK_FAILED);
			report(&unit);
			assert(K_HAS("mkii_clock failed"));
			unit.audio.rate_acked = 48000;
			regs[UA_REG_NOTIF_RATE_INFO] = 0x201;
			assert(start() < 0 && !starts);
		}
		assert(holds == (i == OK || i == DROP || i > PARTIAL));
		assert(request() == -EALREADY && configs == 1 && bells == 1 && !mutexes_held);
	}
#define REJECT(cond) do { \
	reset(); cond; \
	assert(request() < 0 && !configs && !bells && !sends && !mutexes_held); \
} while (0)
	REJECT(unit.mkii_duplex = false);
	REJECT(present = false);
	REJECT(unit.num_dsps = 1);
	REJECT(unit.removed = true);
	REJECT(unit.audio.dsp_service_count = 4);
	REJECT(mixer_mailbox = false);
	mixer_mailbox = true;
	REJECT(unit.mixer_ready = false);
	REJECT(unit.mixer_dirty = true);
	REJECT(unit.mixer_zero_pending = BIT(2));
	REJECT(unit.mixer_mask[35] = 0x1f);
	REJECT(unit.mkii_output.mailbox_lost = true);
	REJECT(regs[UA_REG_MIXER_SEQ_RD]--);
	REJECT(regs[UA_REG_MIXER_SEQ_WR]++);
	REJECT(unit.mixer_seq_wr = U32_MAX);
	REJECT(unit.audio.clock_src_mask = 0xffff; unit.audio.fw_rate_mask = 0xff);
	REJECT(cancelled = true);
	REJECT(unit.audio.mkii_mute_stopped = true);
	REJECT(host.n_instances = 1);
	REJECT(host.xact_count = 1);
	REJECT(host.xact_leaked = 1);
	REJECT(host.fence[1] = &host);
	REJECT(unit.audio.clock_ack_last = UA_NOTIF_BIT_EVENT);
	REJECT(unit.audio.mkii_clock_confirmed = true);
	REJECT(unit.mixer_rb_data[3] |= BIT(12));
	REJECT(leased = true);
	REJECT(dsp_fault = true);
	REJECT(unit.pause_mask.counter = 1);
	REJECT(unit.mkii_output.busy = true);
	REJECT(unit.mkii_output.direct_busy = true);
	REJECT(unit.mkii_output.failed = true);
	REJECT(unit.mkii_pcm_used = true);
	REJECT(unit.mkii_panel_sample_ns -= 200 * NSEC_PER_MSEC);
	REJECT(unit.mixer_rb_data[0] ^= BIT(0));
	REJECT(unit.mixer_rb_data[0] ^= BIT(6));
	REJECT(unit.mixer_rb_data[0] |= BIT(2));
	REJECT(unit.mixer_rb_data[0] |= BIT(8));
	REJECT(unit.audio.chan_map[UA_DIR_REC].slot[2]++);
	REJECT(idle = false);
	assert(unit.mkii_clock == UA_MKII_CLOCK_NEW);
	REJECT(unit.audio.clock_source = 5);
	REJECT(unit.audio.sample_rate = 44100);
	REJECT(unit.audio.rate_ack_sent = 2);
	REJECT(regs[UA_REG_NOTIF_RATE_INFO] = 0x100);
	REJECT(unit.audio.rate_acked = 0);
	REJECT(unit.audio.clock_lock_changes = 2);
	REJECT(unit.mixer_rb_data[0] |= BIT(3));
	REJECT(unit.mixer_rb_data[0] |= BIT(9));
	REJECT(unit.dsp[0].cmd.live = false);
	REJECT(unit.dsp[1].resp.live = false);
	REJECT(unit.dsp[1].rings_allocated = false);
	REJECT(unit.dsp[0].cmd.capacity = UA_RING_MAX_SIZE / 2);
	REJECT(regs[18] = 2);
	REJECT(regs[26] = UA_RING_MAX_SIZE);
	REJECT(regs[25] = 0);
	REJECT(regs[30] = 1);
	REJECT(unit.mkii_pcm_open = true);
	assert(unit.mkii_clock == UA_MKII_CLOCK_NEW);
	REJECT(unit.audio.transport_gen = 1);
	REJECT(unit.audio.io_desc_bad[0] = true);
	REJECT(unit.audio.io_desc_bad[1] = true);
	REJECT(unit.shutdown.counter = 1);
	reset();
	unit.audio.rate_acked = 48000;
	unit.audio.last_rate_info = regs[UA_REG_NOTIF_RATE_INFO] = 0x201;
	assert(request() == -EBUSY && unit.mkii_clock == UA_MKII_CLOCK_NEW);
	assert(start() == 4 && !configs && !bells && !sends && ua_mkii_native_clock(&unit));
	return 0;
}
