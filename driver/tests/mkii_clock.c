// SPDX-License-Identifier: GPL-2.0-only
#include <sys/types.h>

enum { UA_MKII_CLOCK_NEW, UA_MKII_CLOCK_PENDING, UA_MKII_CLOCK_FAILED, UA_MKII_CLOCK_VERIFIED };
enum { UA_REG_AX_CONTROL = 1, UA_REG_DMA_CTRL, UA_REG_NOTIF_RATE_INFO, UA_REG_AX_CONNECT,
       UA_REG_NOTIF_STATUS, UA_REG_NOTIF_CLOCK_CFG, UA_REG_FPGA_REV };
enum { UA_RING_WRITE_PTR, UA_RING_DOORBELL, UA_RING_POSITION };
enum { UA_DIR_PLAY, UA_DIR_REC, UA_DIRS };
#define UA_RATE_48000 2
#define UA_CLOCK_INTERNAL 12
#define UA_CLOCK_TIMEOUT_MS 2000
#define UA_RATE_POLL_MS 25
#define UA_RATE_POLL_MAX_MS 4000
#define UA_RATE_ACK_HOLD_MS 1500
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
#define ua_audio_read_fw_latency(ua, why) ((void)0)
#define ua_mkii_desktop() desktop
#define ua_mkii_dsp_failure(ua, check) NULL
#define ua_mkii_monitor_fresh(ua) true
#define ua_mkii_panel_words_valid(rb) true
#define ua_mkii_line_parked(mon) ((mon) == 0x10000)
#define UA_RB_MON_VOLUME(mon) ((mon) & 255)
#define UA_RB_ALTMON_SEL(v) ((v) >> 28)
#define UA_RB_TALKBACK(v) ((v) & BIT(8))
#define UA_RB_PREAMP_48V(flags, ch) ((flags) & BIT((ch)*6 + 3))
#define ua_strips_mkii_idle(ua) idle
#define ua_strips_start_mkii(ua, buf, count) (starts++, 0)
#define uid_eq(a, b) ((a) == (b))
#define current_euid() uid
#define GLOBAL_ROOT_UID 0
#define dev_get_drvdata(dev) ((dev)->driver)

struct ua_dsp_ring { bool live; u32 capacity, write_ptr, hw_pos, reg_base; };
struct ua_io_desc { bool valid; u32 count, hdr[6]; u16 ids[46]; };
struct ua_audio {
	struct mutex io_lock;
	struct ua_io_desc io_desc[2];
	u32 io_desc_bad_hdr[2][6];
	bool io_desc_bad[2], io_ready, io_map_active, io_layout_stale;
	u32 io_map_rate, buf_frame_size, rec_channels, play_channels;
	struct { u32 channels; } chan_map[2];
	bool connected, transport_running, ax_fault_latch, dsp_service_running;
	unsigned long running_subs;
	u32 transport_gen, mkii_stops, rate_index, sample_rate, clock_source, fw_rate_mask, clock_src_mask;
	bool clock_locked, clock_lock_valid;
	u32 clock_lock_changes, last_rate_info, rate_ack_sent, rate_acked;
	u32 clock_ack_last, clock_ack_count[3];
};
struct ua_device;
struct device { struct ua_device *driver; };
struct device_attribute;
static bool mkii_inventory, owned[2], pools_idle, layout, running_ok;
static int direct;
#define ua_mkii_layout_ready(ua, bench, check) layout
#define ua_strips_mkii_monitor(ua) direct
#define ua_mkii_monitor_failure(ua, bench, check) (running_ok ? NULL : "monitor")
#define ua_plugin_dsp_admitted(u, i) owned[i]
#define ua_pool_owner_idle(pool) pools_idle
struct ua_mkii_classic { u32 id; };
static struct ua_plugin_host {
	const struct ua_mkii_classic *mkii_classic;
	struct mutex mutex;
	u32 board_queries, n_instances, xact_count, xact_leaked, mkii_insert_id, board_query_failures;
	unsigned int mkii_virtual;
	bool mkii_started, mkii_failed, mkii_record, mkii_desktop_insert, mkii_live_insert, mkii_live_direct;
	u32 mkii_service_gen;
	u8 mkii_taps;
	bool fence[2];
	bool (*payload_ready)(struct ua_device *);
	unsigned long payload_until;
	u64 epoch;
} host;
struct ua_device {
	struct mutex lock;
	atomic_t shutdown;
	struct ua_audio audio;
	struct { bool rings_allocated; struct ua_dsp_ring cmd, resp; } dsp[2];
	struct { struct device dev; } *pdev;
	typeof(host) *host;
	u32 num_dsps, device_type, mkii_clock, mixer_rb_data[7], mixer_rb_generation;
	bool mixer_rb_seen;
	bool mkii_test, dsps_connected, aceface_done, dsp_inherited;
	bool mkii_prepared, mkii_pcm_failed;
	u32 mkii_pcm_open;
};
static struct ua_device unit;
static struct device dev = { .driver = &unit };
static enum { OK, DROP, NO_ACK, NO_LOCK, LOST, PARTIAL, NO_ADVANCE, STALLED,
              BAD_DESC, CHANGED_DESC, NO_PANEL, NO_POST_PANEL, UNPLUG, BAD_LOCK,
              BAD_READ, LATE_LOSS, KNOB, INCONSISTENT } fault;
static u32 regs[64], uid, bells, sends, starts, polls;
static bool desktop, idle, mkii_source_switch, mkii_mic_controls, ua_mkii_duplex = true;
static bool mkii_mic_gain, mkii_preamp_edits, mkii_desktop_insert;
static bool rate_ack_real = true, post_start_clock = true, rate_change, adopt_fw_rate;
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
		assert(value == 0x20c && !bells);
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
	if (sends && fault == BAD_DESC)
		d->valid = false;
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
	if (fault == NO_ADVANCE)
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
	if (ms == 10) {
		lockdep_assert_held(&unit.lock);
		assert(fault == NO_ACK);
		return;
	}
	assert(!mutexes_held && request() == -EALREADY && start() < 0 && !starts);
	mutex_lock(&unit.lock);
	if (ms == UA_RATE_POLL_MS) {
		assert(++polls <= UA_RATE_POLL_MAX_MS / UA_RATE_POLL_MS);
		if (fault != NO_PANEL)
			unit.mixer_rb_generation++;
		if (fault == UNPLUG)
			atomic_set(&unit.shutdown, 1);
		else if (fault == LOST)
			unit.audio.dsp_service_running = false;
		else if (fault == DROP && polls == 1)
			sample(0x100);
		else if (fault == BAD_LOCK)
			sample(0x200);
		else if (fault != NO_LOCK) {
			sample(0x201);
			if (fault == INCONSISTENT)
				regs[UA_REG_NOTIF_RATE_INFO] = 0x101;
		}
	} else {
		assert(ms == 1500 && sends == 2);
		if (fault != NO_POST_PANEL)
			unit.mixer_rb_generation++;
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
	uid = bells = sends = starts = polls = 0;
	desktop = idle = true;
	mkii_desktop_insert = false;
	mkii_preamp_edits = mkii_mic_gain = mkii_mic_controls = mkii_source_switch = false;
	fault = OK;
	host = (typeof(host)){ .epoch = 2 };
	unit = (struct ua_device){ .pdev = &pci, .host = &host, .num_dsps = 2,
		.mkii_test = true, .dsps_connected = true, .aceface_done = true,
		.device_type = UA_DEV_APOLLO_TWIN_MKII, .mixer_rb_data = { [2] = 0x10000 } };
	a->connected = a->dsp_service_running = a->io_ready = a->io_map_active = true;
	a->clock_locked = a->clock_lock_valid = true;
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
	a->chan_map[UA_DIR_PLAY].channels = 10;
	a->chan_map[UA_DIR_REC].channels = 16;
	regs[UA_REG_DMA_CTRL] = 7;
	for (unsigned i = 0; i < 2; i++) {
		u32 base = 16 + 8 * i;
		a->io_desc[i].valid = true;
		a->io_desc[i].count = i == UA_DIR_REC ? 34 : 46;
		unit.dsp[i].rings_allocated = true;
		unit.dsp[i].cmd = (struct ua_dsp_ring){true, 1024, 3-i, 0, base};
		unit.dsp[i].resp = (struct ua_dsp_ring){true, 1024, 0, 0, base + 4};
		regs[base] = regs[base+1] = regs[base+2] = 3-i;
	}
}

static void insert_ready_test(void)
{
	struct ua_mkii_check check = {};

	reset();
	owned[0] = owned[1] = pools_idle = layout = true;
	host.mkii_insert_id = 2067;
	mutex_lock(&unit.lock);
	assert(!ua_mkii_insert_ready(&unit, false, true));
	unit.audio.rate_acked = 48000;
	unit.audio.clock_lock_valid = unit.audio.clock_locked = false;
	sample(0x201);
	assert(unit.audio.clock_lock_valid && unit.audio.clock_locked && !unit.audio.clock_lock_changes);
	assert(ua_mkii_insert_ready(&unit, false, true));
	assert(!ua_mkii_virtual_panel_ready(&unit, NULL));
	unit.mixer_rb_seen = true;
	assert(ua_mkii_virtual_panel_ready(&unit, NULL));
	for (unsigned i = 0; i < 17; i++) {
		unit.mixer_rb_data[2] ^= BIT(i);
		assert(!ua_mkii_virtual_panel_ready(&unit, NULL));
		unit.mixer_rb_data[2] ^= BIT(i);
	}
	unit.mixer_rb_data[6] = BIT(8);
	assert(!ua_mkii_virtual_panel_ready(&unit, NULL));
	unit.mixer_rb_data[6] = BIT(28);
	assert(!ua_mkii_virtual_panel_ready(&unit, NULL));
	unit.mixer_rb_data[6] = 0;
	host.mkii_desktop_insert = true;
	unit.mixer_rb_data[0] |= BIT(3);
	assert(!ua_mkii_virtual_panel_ready(&unit, &check));
	assert(!strcmp(check.reason, "phantom"));
	unit.mixer_rb_data[0] &= ~BIT(3);
	host.mkii_desktop_insert = false;
#define DENY(field, value) do { \
	typeof(field) saved = field; field = value; \
	assert(!ua_mkii_insert_ready(&unit, false, true)); field = saved; \
} while (0)
	DENY(layout, false);
	DENY(direct, 1);
	DENY(direct, -ENODATA);
	DENY(owned[0], false);
	DENY(owned[1], false);
	DENY(host.mkii_failed, true);
	DENY(host.board_query_failures, 1);
	DENY(host.fence[1], true);
	DENY(regs[UA_REG_AX_CONTROL], 1);
	DENY(regs[UA_REG_DMA_CTRL], 0);
#undef DENY
	unit.audio.transport_running = host.mkii_started = true;
	unit.mkii_pcm_open = 1;
	assert(!ua_mkii_insert_ready(&unit, true, true));
	unit.mkii_pcm_open = 3;
	assert(!ua_mkii_insert_ready(&unit, true, true));
	running_ok = true;
	assert(ua_mkii_insert_ready(&unit, true, true));
	assert(!ua_mkii_insert_ready(&unit, false, true));
	host.mkii_insert_id = 2054;
	host.mkii_virtual = 1;
	host.mkii_record = true;
	host.mkii_taps = 15;
	host.n_instances = unit.audio.transport_gen = 1;
	unit.audio.running_subs = BIT(UA_DIR_PLAY) | BIT(UA_DIR_REC);
	host.payload_until = jiffies + 1;
	assert(ua_mkii_insert_ready(&unit, true, true));
	host.mkii_desktop_insert = true;
	/* A physical 48V change leaves both running streams valid. It
	 * cannot weaken the check at startup, even with parked outputs. */
	unit.mixer_rb_data[0] |= BIT(3) | BIT(9);
	assert(ua_mkii_line_parked(unit.mixer_rb_data[2]));
	assert(ua_mkii_virtual_panel_ready(&unit, NULL));
	assert(ua_mkii_insert_ready(&unit, true, true));
	unit.audio.mkii_stops = 1;
	check = (struct ua_mkii_check){};
	assert(!ua_mkii_virtual_panel_ready(&unit, &check) && !strcmp(check.reason, "stop"));
	unit.audio.mkii_stops = 0;
	unit.audio.running_subs = BIT(UA_DIR_PLAY);
	check = (struct ua_mkii_check){};
	assert(!ua_mkii_virtual_panel_ready(&unit, &check) && !strcmp(check.reason, "streams"));
	unit.mixer_rb_data[0] &= ~(BIT(3) | BIT(9));
	assert(ua_mkii_virtual_panel_ready(&unit, NULL));
	unit.audio.running_subs = BIT(UA_DIR_PLAY) | BIT(UA_DIR_REC);
	unit.mixer_rb_data[2] = 192;
	assert(ua_mkii_virtual_panel_ready(&unit, NULL));
	assert(ua_mkii_insert_ready(&unit, true, true));
	unit.audio.running_subs = BIT(UA_DIR_PLAY);
	assert(!ua_mkii_virtual_panel_ready(&unit, NULL));
	assert(!ua_mkii_insert_ready(&unit, true, true));
	assert(ua_mkii_payload_ready(&unit)); /* STOP alone leaves the link healthy. */
	sample(0x200);
	assert(!ua_mkii_payload_ready(&unit));
	mutex_unlock(&unit.lock);
}

static void inventory_test(void)
{
	reset();
	mkii_inventory = true;
	owned[0] = owned[1] = pools_idle = true;
	mutex_lock(&host.mutex);
	mutex_lock(&unit.lock);
	assert(!ua_mkii_inventory_ready(&unit, true)); /* 44.1 kHz */
	unit.audio.rate_acked = 48000;
	sample(0x201);
	assert(ua_mkii_inventory_ready(&unit, true));
#define REFUSE(field, value) do { \
	typeof(field) saved = field; field = value; \
	assert(!ua_mkii_inventory_ready(&unit, true)); field = saved; \
} while (0)
	REFUSE(mkii_inventory, false);
	REFUSE(unit.mkii_test, false);
	REFUSE(host.board_queries, 1);
	REFUSE(host.epoch, 3);
	REFUSE(host.xact_count, 1);
	REFUSE(host.fence[1], true);
	REFUSE(unit.mkii_pcm_open, true);
	REFUSE(unit.audio.transport_running, true);
	REFUSE(unit.audio.dsp_service_running, false);
	REFUSE(unit.dsp_inherited, true);
	REFUSE(owned[0], false);
	REFUSE(owned[1], false);
	REFUSE(pools_idle, false);
	REFUSE(idle, false);
	REFUSE(regs[UA_REG_AX_CONTROL], 1);
	REFUSE(regs[UA_REG_DMA_CTRL], 0);
	REFUSE(regs[16 + UA_RING_POSITION], 2);
	REFUSE(regs[28 + UA_RING_DOORBELL], 1);
	REFUSE(unit.dsp[0].resp.live, false);
	atomic_set(&unit.shutdown, 1);
	assert(!ua_mkii_inventory_ready(&unit, false));
	assert(!bells && !sends && !starts);
	mutex_unlock(&unit.lock);
	mutex_unlock(&host.mutex);
	mkii_inventory = false;
#undef REFUSE
}

int main(void)
{
	inventory_test();
	insert_ready_test();
	reset();
	uid = 1000;
	assert(request() == -EPERM);
	uid = 0;
	assert(mkii_clock_48k_store(&dev, NULL, "48000\n", 6) == -EINVAL);
	assert(mkii_clock_48k_store(&dev, NULL, "44100", 5) == -EINVAL);
	assert(!bells && !sends && start() < 0);
	/* Gain alone leaves the cold startup sequence and exclusions intact. */
	reset();
	mkii_mic_gain = true;
	assert(request() == 5 && bells == 1 && sends == 2 && start() == 4);
	/* Only the complete relay grant joins the ordinary clock profiles. */
	for (unsigned i = 0; i < 16; i++) {
		reset();
		mkii_source_switch = i & 1;
		mkii_mic_controls = i & 2;
		mkii_preamp_edits = i & 4;
		mkii_mic_gain = i & 8;
		if (!(i & 3) || i == 7) {
			assert(request() == 5 && unit.mkii_clock == UA_MKII_CLOCK_VERIFIED);
			assert(request() == -EALREADY && bells == 1 && sends == 2 && start() == 4);
		} else {
			assert(request() < 0 && !bells && !sends);
		}
	}
	reset();
	mkii_source_switch = mkii_mic_controls = mkii_preamp_edits = mkii_desktop_insert = true;
	assert(request() < 0 && !bells && !sends);
	reset();
	mkii_source_switch = mkii_mic_controls = mkii_preamp_edits = true;
	desktop = false;
	assert(request() < 0 && !bells && !sends);
	for (int i = OK; i <= INCONSISTENT; i++) {
		reset();
		fault = i;
		if (i == OK || i == DROP) {
			assert(request() == 5 && sends == 2);
			assert(K_HAS("rate ack 48000 Hz to the DSPs (MkII idle clock)"));
			assert(K_HAS("MkII idle clock verified at 48000 Hz"));
			assert(unit.audio.clock_lock_changes == (i == DROP ? 2u : 0u));
			assert(!starts && start() == 4 && starts == 1);
		} else {
			assert(request() < 0 && !K_HAS("verified"));
			assert(K_HAS("MkII idle clock failed during "));
			if (i == NO_ACK)
				assert(K_HAS("during clock acknowledgment"));
			if (i == NO_LOCK)
				assert(K_HAS("during firmware lock"));
			if (i == PARTIAL)
				assert(K_HAS("during DSP acknowledgment"));
			if (i == STALLED)
				assert(K_HAS("during post-ack verification"));
			assert(unit.mkii_clock == UA_MKII_CLOCK_FAILED);
			unit.audio.rate_acked = 48000;
			regs[UA_REG_NOTIF_RATE_INFO] = 0x201;
			assert(start() < 0 && !starts);
		}
		assert(request() == -EALREADY && bells == 1 && !mutexes_held);
	}
#define REJECT(cond) do { reset(); cond; assert(request() < 0 && !bells && !sends); } while (0)
	REJECT(desktop = false);
	REJECT(mkii_mic_gain = mkii_source_switch = true);
	REJECT(mkii_mic_gain = mkii_mic_controls = true);
	REJECT(idle = false);
	assert(unit.mkii_clock == UA_MKII_CLOCK_NEW);
	REJECT(unit.audio.clock_source = 5);
	REJECT(unit.audio.rate_acked = 0);
	REJECT(unit.audio.clock_lock_changes = 2);
	REJECT(unit.mixer_rb_data[0] = BIT(3));
	REJECT(unit.mixer_rb_data[0] = BIT(9));
	REJECT(unit.dsp[0].cmd.live = false);
	REJECT(unit.dsp[1].resp.live = false);
	REJECT(unit.dsp[1].rings_allocated = false);
	REJECT(regs[18] = 2);
	REJECT(regs[30] = 1);
	REJECT(unit.mkii_pcm_open = true);
	assert(unit.mkii_clock == UA_MKII_CLOCK_NEW);
	REJECT(unit.audio.transport_gen = 1);
	REJECT(unit.audio.io_desc_bad[0] = true);
	REJECT(unit.shutdown.counter = 1);
	reset();
	unit.audio.rate_acked = 48000;
	unit.audio.last_rate_info = regs[UA_REG_NOTIF_RATE_INFO] = 0x201;
	assert(request() == -EBUSY && unit.mkii_clock == UA_MKII_CLOCK_NEW);
	assert(start() == 4 && !bells && !sends);
	return 0;
}
