# SPDX-License-Identifier: GPL-2.0-only
"""Native TB2 Twin MkII DUO probe and strip lifecycle."""
import csrc


PREFIX = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef uint8_t u8;
typedef uint16_t u16;
typedef uint32_t u32;
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
#define BIT(n) (1u << (n))
#define scnprintf snprintf
'''

def test_readback_freshness_includes_time_waiting_for_service():
    """A readback ready before a worker stall must not admit a payload."""
    handler = csrc.extract(csrc.source('ua_audio.c'), 'static void ua_dsp_service_handler(')
    drain = csrc.between(handler, 'rb_status = ua_read(ua, UA_REG_MIXER_RB_STATUS);',
                         '/* Flush pending mixer settings')
    csrc.build_and_run(PREFIX + r'''
#define UA_MIXER_RB_WORDS 40
#define UA_REG_MIXER_RB_STATUS 0x3810
#define UA_REG_MIXER_RB_DATA 0x3814
#define U32_MAX UINT32_MAX
#define dev_dbg(...) ((void)0)
#define ua_mixer_sync_readback(u) assert((u)->mixer_rb_data[39] == 39)
struct device {
    bool mkii_duplex, mixer_rb_seen;
    uint64_t mkii_panel_sample_ns, mkii_panel_arm_ns;
    u32 mixer_rb_data[40], mixer_rb_status, mixer_rb_generation;
};
static u32 status;
static uint64_t now;
#define ktime_get_boottime_ns() now
#define ua_read(u, reg) ((reg) == UA_REG_MIXER_RB_STATUS ? status : ((reg) - UA_REG_MIXER_RB_DATA) / 4u)
#define ua_write(u, reg, v) do { assert(reg == UA_REG_MIXER_RB_STATUS); status = v; } while (0)
static void drain(struct device *ua, u32 ready, uint64_t time)
{
    u32 rb_status, i, data[40];
    status = ready;
    now = time;
''' + drain + r'''
}
int main(void)
{
    struct device u = { .mkii_duplex = true };
    drain(&u, 1, 10);
    assert(!u.mkii_panel_sample_ns && u.mkii_panel_arm_ns == 10);
    drain(&u, 1, 20);
    assert(u.mkii_panel_sample_ns == 10);
    drain(&u, 0, 30);
    drain(&u, 1, 1000);
    assert(u.mkii_panel_sample_ns == 20 && u.mkii_panel_arm_ns == 1000);
    drain(&u, 1, 1010);
    assert(u.mkii_panel_sample_ns == 1000);
    drain(&u, U32_MAX, 1020);
    assert(!u.mkii_panel_sample_ns && !u.mkii_panel_arm_ns);
    drain(&u, 1, 1030);
    assert(!u.mkii_panel_sample_ns && u.mixer_rb_generation == 5);
    struct device other = {0};
    drain(&other, 1, 20);
    assert(other.mixer_rb_seen && !other.mkii_panel_arm_ns && status == 0);
}
''')


def test_mkii_warm_refusal_during_registration():
    """Run the real admission guards and module init with synchronous PCI stubs."""
    core = csrc.source('ua_core.c')
    state = csrc.between(core, 'enum ua_mkii_probe_state {', 'static char *mkii_duplex_bdf;')
    claim = csrc.extract(core, 'static bool ua_mkii_claim_cold_probe(')
    probe = csrc.extract(core, 'static int ua_probe(')
    early = csrc.between(probe, 'if (mkii_duplex_bdf', 'ua = kzalloc(')
    guards = csrc.between(probe, 'if (ua->mkii_duplex && !ua_mkii_claim_cold_probe', '/* tools/contribute/')
    assert probe.index('ua_detect_capabilities(ua)') < probe.index(guards) < probe.index(
        'ua_hw_stop_xport_irqs(ua);')
    init = csrc.extract(core, 'static int __init ua_init(')
    window = csrc.extract(csrc.source('ua_plugin_place.c'), 'u32 ua_plugin_dsp_window(')
    options = csrc.extract(csrc.source('ua_audio.c'), 'bool ua_mkii_audio_options_ok(')
    csrc.build_and_run(PREFIX + r'''
#include <errno.h>
#include <stdatomic.h>
#define dev_err(...) ((void)0)
#define pr_err(...) ((void)0)
typedef atomic_int atomic_t;
#define ATOMIC_INIT(v) (v)
#define atomic_read(p) atomic_load(p)
static int atomic_cmpxchg(atomic_t *p, int old, int next)
{
	atomic_compare_exchange_strong(p, &old, next);
	return old;
}
static const char *mkii_duplex_bdf = "0000:01:00.0";
static bool mkii_outputs, mkii_mute_on, mkii_preamps, mkii_direct;
#define PCI_DEVICE_ID_UA_APOLLO 2
#define PCI_VENDOR_ID_UA 0x1a00
#define pci_name(p) ((p)->name)
static struct pci_dev {
	const char *name;
	u32 device, subsystem_vendor, subsystem_device;
} pci = { "0000:01:00.0", 2, 0x1a00, 13 };
static int dsp_status_check = 2;
static bool ua_kext_connect = true, mixer_fw_stage, full_shutdown, warm_dma_reset;
static bool strips = true, host, chain;
static int play_ch = -1, rec_ch = -1, io_map = -1;
static bool no_connect, warm_boot, dma64_audio, pcie_tuning;
static bool skip_bus_coeff = true, no_plugins = true;
#define ua_strips_wanted() strips
#define ua_plugin_host_enabled() host
#define ua_plugin_chain_enabled() chain
#define UA_DEV_APOLLO_TWIN_MKII 0x92
#define UA_REG_FW_RELEASE 8
#define UA_DSP_WIN_BOOT 0x1a4
static struct ua_device {
	u32 device_type, public_type, num_dsps, subsystem_id, fpga_rev;
	bool fw_v2, mkii_duplex;
} dev = { UA_DEV_APOLLO_TWIN_MKII, 0x12, 2, 0xd, 0x9c0c852b, true, true };
static u32 boot[2], firmware = 0x090f8d84;
static int reads, admitted;
static u32 ua_read(struct ua_device *ua, u32 reg)
{
	assert(ua == &dev);
	if (reg == UA_REG_FW_RELEASE)
		return firmware;
	assert(reg == UA_DSP_WIN_BOOT || reg == 0x800 + UA_DSP_WIN_BOOT);
	reads++;
	return boot[reg / 0x800];
}
''' + state + window + claim + r'''
static int probe(struct ua_device *ua)
{
	struct pci_dev *pdev = &pci;
	int ret;
''' + early + r'''
	ua->mkii_duplex = !!mkii_duplex_bdf;
''' + guards + r'''
	admitted++;
	return -EIO; /* A failure later in probe must not trigger unregistration. */
err_put:
	return ret;
}

#define __init
#define PROBE_FORCE_SYNCHRONOUS 2
static struct pci_driver { struct { int probe_type; } driver; } ua_pci_driver;
static int ua_class, probes, register_error;
static char cleanup[16];
#define alloc_chrdev_region(...) 0
#define ua_class_create(...) 1
#define IS_ERR(v) ((v) < 0)
#define PTR_ERR(v) (v)
#define pr_info(...) ((void)0)
#define pci_unregister_driver(...) strcat(cleanup, "pci ")
#define class_destroy(...) strcat(cleanup, "class ")
#define unregister_chrdev_region(...) strcat(cleanup, "dev")
static int pci_register_driver(struct pci_driver *driver)
{
	assert(driver->driver.probe_type ==
	       (mkii_duplex_bdf ? PROBE_FORCE_SYNCHRONOUS : 0));
	if (register_error)
		return register_error;
	if (probes) {
		int ret = probe(&dev);
		assert(ret == (admitted ? -EIO : -ENODEV));
	}
	if (probes > 1) {
		int before = reads;
		boot[0] = 0x81c0b;
		boot[1] = 0x8000b;
		assert(probe(&dev) == -ENODEV);
		boot[0] = 0x1c03;
		boot[1] = 3;
		assert(probe(&dev) == -ENODEV && reads == before);
	}
	return 0; /* PCI registration does not propagate individual probe failures. */
}
''' + options + init + r'''
static void check(int count, u32 a, u32 b, int expected, int nreads, int allowed)
{
	atomic_store(&mkii_probe_state, MKII_PROBE_UNUSED);
	ua_pci_driver.driver.probe_type = 0;
	reads = admitted = 0;
	cleanup[0] = 0;
	probes = count;
	boot[0] = a;
	boot[1] = b;
	assert(ua_init() == expected);
	assert(reads == nreads && admitted == allowed);
	assert(!strcmp(cleanup, register_error ? "class dev" :
		       expected ? "pci class dev" : ""));
}
int main(void)
{
	check(0, 0, 0, 0, 0, 0);
	check(1, 0x81c0b, 0x8000b, -ENODEV, 2, 0);
	check(3, 0x81c0b, 0x8000b, -ENODEV, 2, 0);
	check(3, 0x1c03, 3, 0, 2, 1);
	check(3, 0x1c03, 0x8000b, 0, 2, 0);
	check(3, 0x81c0b, 3, 0, 2, 0);
	check(3, 0x81c0b, 0x8000a, 0, 2, 0);
	check(3, 0x81c0a, 0x8000b, 0, 1, 0);
	check(3, UINT32_MAX, UINT32_MAX, 0, 1, 0);
	mkii_outputs = true;
	check(1, 0x1c03, 3, 0, 2, 1);
	mkii_direct = true;
	assert(ua_init() == -EINVAL);
	mkii_preamps = true;
	check(1, 0x1c03, 3, 0, 2, 1);
	mkii_direct = false;
	check(1, 0x1c03, 3, 0, 2, 1);
	check(1, 0x81c0b, 0x8000b, -ENODEV, 2, 0);
	mkii_mute_on = true;
	assert(ua_init() == -EINVAL);
	mkii_outputs = false;
	assert(ua_init() == -EINVAL);
	mkii_mute_on = false;
	assert(ua_init() == -EINVAL);
	mkii_preamps = false;
	mkii_outputs = true;
	mkii_mute_on = true;
	assert(ua_init() == -EINVAL);
	mkii_mute_on = mkii_outputs = false;
	/* Each option must be rejected before PCI registration. */
	for (unsigned int i = 0; i < 8; ++i) {
		dsp_status_check = i == 0 ? 1 : 2;
		ua_kext_connect = i != 1;
		strips = i != 2;
		host = i == 3;
		chain = i == 4;
		mixer_fw_stage = i == 5;
		full_shutdown = i == 6;
		warm_dma_reset = i == 7;
		assert(ua_init() == -EINVAL);
	}
	warm_dma_reset = false;
	bool *unsafe[] = { &no_connect, &warm_boot, &dma64_audio, &pcie_tuning,
			   &no_plugins, &skip_bus_coeff };
	for (unsigned int i = 0; i < ARRAY_SIZE(unsafe); i++) {
		*unsafe[i] = !*unsafe[i];
		assert(ua_init() == -EINVAL);
		*unsafe[i] = !*unsafe[i];
	}
	play_ch = 2;
	assert(ua_init() == -EINVAL);
	play_ch = -1;
	rec_ch = 2;
	assert(ua_init() == -EINVAL);
	rec_ch = -1;
	io_map = 0;
	assert(ua_init() == -EINVAL);
	io_map = 1;

	/* No DSP access for the wrong endpoint, model or firmware. */
	pci.name = "0000:02:00.0";
	check(1, 0x1c03, 3, 0, 0, 0);
	pci.name = mkii_duplex_bdf;
	u32 *fields[] = { &pci.device, &pci.subsystem_vendor, &pci.subsystem_device,
		&dev.device_type, &dev.public_type, &dev.num_dsps, &dev.subsystem_id,
		&dev.fpga_rev, &firmware };
	for (unsigned int i = 0; i < ARRAY_SIZE(fields); ++i) {
		(*fields[i])++;
		check(1, 0x1c03, 3, 0, 0, 0);
		(*fields[i])--;
	}
	dev.fw_v2 = false;
	check(1, 0x1c03, 3, 0, 0, 0);
	dev.fw_v2 = true;
	register_error = -EBUSY;
	check(0, 0, 0, -EBUSY, 0, 0);
	register_error = 0;
	mkii_duplex_bdf = NULL;
	mkii_outputs = true;
	assert(ua_init() == -EINVAL);
	mkii_outputs = false;
	check(1, 0x1c03, 3, 0, 0, 1);
	strips = false;
	check(1, 0x81c0b, 0x8000b, 0, 0, 1);
	strips = true;
	dev.device_type++;
	check(1, 0, 0, 0, 0, 1);
}
''')


def test_mkii_manual_strip_lifecycle():
    """The sysfs stores run against simulated cold-owned DSP windows."""
    core = csrc.source('ua_core.c')
    functions = [csrc.extract(csrc.source('ua_audio.c'), 'bool ua_mkii_clock_sample(')]
    functions += [csrc.extract(core, sig) for sig in (
        'static const char *ua_mkii_dsp_failure(',
        'const char *ua_mkii_link_failure(',
        'static bool ua_mkii_link_ready(',
        'static bool ua_mkii_payload_ready(',
        'static ssize_t mkii_strips_start_store(',
        'static ssize_t mkii_strips_stop_store(')]
    clock = csrc.extract(csrc.source('ua_apollo.h'), 'enum ua_mkii_clock {') + ';\n'
    csrc.build_and_run(PREFIX + clock + r'''
#include <errno.h>
#include <sys/types.h>
#define UA_REG_FPGA_REV 0x2218
#define UA_REG_NOTIF_RATE_INFO 0xc07c
#define UA_REG_AX_CONTROL 0x2248
#define UA_REG_DMA_CTRL 0x2200
#define UA_DSP_WIN_SIZE 0x10
#define UA_DSP_WIN_BASE 0x184
#define UA_DSP_WIN_BOOT 0x1a4
#define UA_DSP_FAULT_MASK 0x80007f
#define ua_plugin_dsp_window(i) ((i) * 0x800)
#define ua_plugin_dsp_admitted(u, i) ((u)->dsp[i].owned)
#define ua_audio_plugin_rate_ready(u) ((u)->ready)
#define WRITE_ONCE(v,x) ((v) = (x))
static int blocked;
#define ua_mkii_lease_blocked(u) false
#define ua_mkii_admission_ready(u, parked) (assert((u)->lock && (parked)), !blocked)
#define atomic_read(p) (*(p))
#define time_before(a,b) ((long)((a)-(b)) < 0)
#define msecs_to_jiffies(t) (t)
#define dev_get_drvdata(d) ((d)->ua)
#define mutex_lock(p) assert(++*(p) == 1)
#define mutex_unlock(p) assert(--*(p) == 0)
#define lockdep_assert_held(p) assert(*(p) == 1)
static unsigned long jiffies = 500;
struct device_attribute { int unused; };
struct device { struct ua_device *ua; };
struct host {
	int mutex;
	struct { u32 regs[11]; } dsp[2];
	unsigned long payload_until;
	bool (*payload_ready)(struct ua_device *, bool);
};
struct ua_device {
	struct host *host;
	enum ua_mkii_clock mkii_clock;
	int lock, shutdown, mkii_pcm_open;
	bool ready, dsps_connected, mkii_pcm_used, mkii_duplex, mkii_pcm_failed;
	u32 fpga_rev;
	struct { bool owned; struct { bool live; } cmd, resp; } dsp[2];
	struct {
		u32 sample_rate, clock_source, rate_index;
		bool transport_running, ax_fault_latch;
		u32 rate_acked;
		bool mkii_clock_confirmed;
	} audio;
};

static u32 regs[0xc080 / 4];
static int starts, stops, fences, fence_error;
static u32 ua_read(struct ua_device *ua, u32 offset)
{
	assert(!ua->shutdown && ua->lock && !(offset % 4) && offset / 4 < ARRAY_SIZE(regs));
	return regs[offset / 4];
}
static int ua_strips_start_mkii(struct ua_device *ua, const char *buf, size_t count)
{
	assert(ua->lock && buf && count == 320);
	starts++;
	return buf[0] == 'a' ? 0 : -EPERM;
}
static int ua_strips_stop_mkii(struct ua_device *ua)
{
	assert(ua->lock && ua->host->mutex);
	stops++;
	return 0;
}
static int ua_plugin_fence_wait(struct ua_device *ua, unsigned int dsp)
{
	assert(!ua->lock && ua->host->mutex && dsp == 1);
	fences++;
	return fence_error;
}
''' + '\n'.join(functions) + r'''
int main(void)
{
	struct host h = {};
	struct ua_device u = { .host = &h, .ready = true, .dsps_connected = true,
		.mkii_duplex = true, .fpga_rev = 0x9c0c852b, .audio = { 48000, 12, 2, false, false, 48000, true } };
	struct device dev = { &u };
	char hashes[320] = {};
	const u32 geometry[] = { 0x4000, 0xa9b9, 0x1fff, 0xff51b0, 0xe0000, 0x92800,
				  0xc5000, 0x8008e50, 0x80, 0x80, 0x8000 };
#define START() mkii_strips_start_store(&dev, NULL, hashes, sizeof(hashes))
#define STOP() mkii_strips_stop_store(&dev, NULL, "stop", 4)
	regs[0x2218 / 4] = u.fpga_rev;
	regs[0xc07c / 4] = 0x201;
	regs[UA_REG_DMA_CTRL / 4] = 7;
	for (unsigned int i = 0; i < 2; ++i) {
		u.dsp[i].owned = u.dsp[i].cmd.live = u.dsp[i].resp.live = true;
		regs[(0x800 * i + 0x1a4) / 4] = i ? 0x8000b : 0x81c0b;
		for (unsigned int j = 0; j < ARRAY_SIZE(geometry); ++j) {
			u32 off = j < 4 ? 0x10 + j * 4 : 0x184 + (j - 4) * 4;
			regs[(0x800 * i + off) / 4] = h.dsp[i].regs[j] = geometry[j];
		}
	}
#define REJECT(field) do { (field) ^= 1; assert(START() == -EIO); (field) ^= 1; } while (0)
	REJECT(regs[UA_REG_AX_CONTROL / 4]);
	REJECT(regs[UA_REG_DMA_CTRL / 4]);
	regs[UA_REG_AX_CONTROL / 4] = UINT32_MAX;
	assert(START() == -EIO && !starts && !h.payload_ready);
	regs[UA_REG_AX_CONTROL / 4] = 0;
	regs[UA_REG_DMA_CTRL / 4] = UINT32_MAX;
	assert(START() == -EIO && !starts && !h.payload_ready);
	regs[UA_REG_DMA_CTRL / 4] = 7;
	REJECT(blocked);
	REJECT(u.shutdown);
	REJECT(u.ready);
	REJECT(u.dsps_connected);
	REJECT(u.audio.sample_rate);
	REJECT(u.audio.clock_source);
	REJECT(u.audio.rate_index);
	REJECT(regs[0xc07c / 4]);
	assert(u.mkii_pcm_failed);
	u.mkii_pcm_failed = false; /* New probe. */
	REJECT(regs[0x2218 / 4]);
	for (unsigned int i = 0; i < 2; ++i) {
		REJECT(u.dsp[i].owned);
		REJECT(u.dsp[i].cmd.live);
		REJECT(u.dsp[i].resp.live);
		REJECT(regs[0x800 * i / 4]);
		REJECT(regs[(0x800 * i + 0x1a4) / 4]);
		for (unsigned int j = 0; j < ARRAY_SIZE(geometry); ++j) {
			u32 off = j < 4 ? 0x10 + j * 4 : 0x184 + (j - 4) * 4;
			REJECT(h.dsp[i].regs[j]);
			REJECT(regs[(0x800 * i + off) / 4]);
		}
	}
	assert(!starts && START() == -EPERM && !h.payload_ready);
	memset(hashes, 'a', sizeof(hashes));
	assert(START() == 320 && starts == 2 && h.payload_ready);
	mutex_lock(&u.lock);
	blocked = true;
	assert(!h.payload_ready(&u, true));
	assert(h.payload_ready(&u, false));
	blocked = false;
	u.ready = false;
	assert(!h.payload_ready(&u, true) && !h.payload_ready(&u, false));
	u.ready = true;
	jiffies += 1999;
	assert(h.payload_ready(&u, true));
	jiffies++;
	assert(!h.payload_ready(&u, true) && !h.payload_ready(&u, false));
	mutex_unlock(&u.lock);

	assert(mkii_strips_stop_store(&dev, NULL, "stop\n", 5) == -EINVAL);
	u.mkii_clock = UA_MKII_CLOCK_PENDING;
	assert(STOP() == -EIO && !stops);
	u.mkii_clock = UA_MKII_CLOCK_FAILED;
	assert(STOP() == -EIO && !stops);
	u.mkii_clock = UA_MKII_CLOCK_NEW;
	/* A stale panel must not prevent a verified stop. */
	blocked = true;
	u.mkii_pcm_failed = true;
	u.mkii_pcm_used = true;
	for (u.mkii_pcm_open = 3; u.mkii_pcm_open; --u.mkii_pcm_open)
		assert(STOP() == -EIO);
	u.audio.transport_running = true;
	assert(STOP() == -EIO);
	u.audio.transport_running = false;
	u.audio.ax_fault_latch = true;
	assert(STOP() == -EIO);
	u.audio.ax_fault_latch = false;
	regs[0x2248 / 4] = 1;
	assert(STOP() == -EIO);
	regs[0x2248 / 4] = 0;
	u.shutdown = 1;
	assert(STOP() == -EIO && !stops && !fences);
	u.shutdown = 0;
	assert(STOP() == 4 && stops == 1 && fences == 1);
	fence_error = -ETIMEDOUT;
	assert(STOP() == -ETIMEDOUT && !h.mutex && !u.lock);
}
''', extra=('-Wno-unused-parameter',))


def test_mkii_failed_connect_precedes_rate_ack():
    audio = csrc.source('ua_audio.c')
    connect = csrc.extract(audio, 'static int ua_audio_connect(')
    tail = connect.split('ua_kext_ring_connect(ua);', 1)[1]
    guard = tail.split('ua_audio_rate_ack_real(', 1)[0]
    assert 'if (ua->mkii_duplex && !ua->dsps_connected)' in guard
    assert 'audio->connected = false;' in guard and 'return -EIO;' in guard
    init = csrc.extract(audio, 'int ua_audio_init(')
    assert 'return ua->mkii_duplex ? ret : 0;' in init.split('ret = ua_audio_initial_connect(ua);')[1]


def test_mkii_capture_gate():
    audio = csrc.source('ua_audio.c')
    hdr = csrc.source('ua_apollo.h')
    prep = csrc.extract(audio, 'static int ua_audio_prepare_transport(')
    assert prep.index('ua_io_map_prepare(ua)') < prep.index('!ua_mkii_pcm_ready(ua)') < prep.index('ua_write(')
    assert 'dma_ctrl != 7' in prep and 'frame_ctr != 8' in prep
    macros = ''.join(line+'\n' for line in hdr.replace('\\\n','').splitlines()
                     if line.startswith(('#define UA_RB_PREAMP_GAINC(', '#define UA_RB_PREAMP_MICLINE(',
                                         '#define UA_RB_PREAMP_48V(', '#define UA_RB_HIZ_DETECT(',
                                         '#define UA_RB_PREAMP_LINK(', '#define UA_RB_MON_',
                                         '#define UA_RB_HP1_VOLUME(', '#define UA_RB_HP_FOCUS_VALID(',
                                         '#define UA_RB_SEL_INPUT(', '#define UA_RB_TALKBACK(',
                                         '#define UA_RB_ALTMON_SEL(')))
    clock = csrc.extract(hdr, 'enum ua_mkii_clock {') + ';\n'
    csrc.build_and_run(PREFIX + clock + r"""
#include <stddef.h>
#define READ_ONCE(v) (v)
#define WRITE_ONCE(v,x) ((v) = (x))
#define NSEC_PER_MSEC 1000000ULL
#define ktime_get_boottime_ns() (1000 * NSEC_PER_MSEC)
#define ua_ctl_notify_name(...) ((void)0)
#define ua_event_post(...) ((void)0)
#define dev_info(...) ((void)0)
#define UA_DIR_REC 0
#define UA_DIR_PLAY 1
#define lockdep_assert_held(x) ((void)0)
static bool live = true, link = true;
static int monitoring;
#define ua_strips_mkii_monitor(x) monitoring
#define UA_REG_AX_CONTROL 0
#define UA_REG_DMA_CTRL 1
#define UA_AX_CTRL_START 15
#define UA_AX_CTRL_START_EXT 0x20f
#define U32_MAX (~0u)
#define dev_dbg(...) ((void)0)
static u32 regs[] = {15, 7};
#define ua_read(u, reg) regs[reg]
#define ua_mkii_present(x) true
#define ua_strips_live(x) live
#define ua_mkii_link_failure(x) (link ? NULL : "link")
struct ua_chan_map { unsigned int channels; u8 slot[16]; u16 ch_id[16]; };
struct ua_audio {
    struct ua_chan_map chan_map[2];
    bool dsp_service_running, clock_locked, clock_lock_valid, mkii_clock_confirmed;
    u32 rate_acked, last_rate_info, clock_lock_changes;
    int io_ready, io_layout_stale, transport_running, io_map_active, io_map_rate;
    int ax_fault_latch, buf_frame_size, io_desc_bad[2], rec_channels, play_channels;
    struct { int valid, count; } io_desc[2];
};
struct ua_device { struct ua_audio audio; u32 mixer_rb_data[40];
                   uint64_t mkii_panel_sample_ns;
                   enum ua_mkii_clock mkii_clock;
                   bool mkii_duplex;
                   bool mixer_rb_seen, aceface_done, mkii_pcm_failed; };
""" + macros + '\n'.join(csrc.extract(audio, sig) for sig in (
        'bool ua_mkii_clock_sample(', 'static void ua_clock_lock_update(',
        'static bool ua_mkii_ax_matches(', 'static bool ua_mkii_map_matches(',
        'static bool ua_mkii_cached_layout(', 'static bool ua_mkii_inputs_ready(',
        'bool ua_mkii_cached_ready(', 'bool ua_mkii_admission_ready(',
        'static bool ua_mkii_check_transport(', 'bool ua_mkii_transport_ready(',
        'bool ua_mkii_running_transport(', 'static bool ua_mkii_pcm_ready(')) + r"""
int main(void)
{
    struct ua_device u = {
        .mkii_panel_sample_ns = 900 * NSEC_PER_MSEC, .mkii_duplex = true,
        .audio = { .chan_map = {
                     {16, {0,1,26,27,18,19,20,21,16,17,28,29,30,31,32,33},
                          {1,2,0x901,0x902,0x701,0x702,0x703,0x704,0x501,0x502,0x201,0x202,0x203,0x204,0xb01,0xb02}},
                     {10, {0,1,30,31,20,21,22,23,28,29},
                          {0x901,0x902,0xa03,0xa04,0x701,0x702,0x703,0x704,0xa01,0xa02}}},
                   .io_ready = 1, .io_map_active = 1, .dsp_service_running = true,
                   .clock_locked = true, .clock_lock_valid = true, .last_rate_info = 0x201, .rate_acked = 48000,
                   .io_map_rate = 48000, .buf_frame_size = 8192, .rec_channels = 34,
                   .play_channels = 46, .io_desc = {{1,34},{1,46}} },
        .mixer_rb_data = {65,0,0,28 + (30 << 6)}, .mixer_rb_seen = true, .aceface_done = true
    };
    /* The connect sample precedes the queued rate ACK. An initial
     * settling interval refuses provisioning without losing the probe. */
    ua_clock_lock_update(&u, 0x200);
    assert(!ua_mkii_pcm_ready(&u) && !u.mkii_pcm_failed);
    ua_clock_lock_update(&u, 0x201);
    assert(ua_mkii_pcm_ready(&u) && u.audio.mkii_clock_confirmed);
#define REJECT(field,value) do { struct ua_device bad = u; bad.field = value; \
    assert(!ua_mkii_pcm_ready(&bad)); } while (0)
    REJECT(mkii_pcm_failed, true);
    REJECT(mkii_clock, UA_MKII_CLOCK_PENDING);
    REJECT(mkii_clock, UA_MKII_CLOCK_FAILED);
    REJECT(audio.dsp_service_running, false);
    REJECT(audio.clock_locked, false);
    REJECT(audio.clock_lock_valid, false);
    REJECT(audio.last_rate_info, 0x101);
    /* Confirm that cold provisioning needs parked outputs. A peer can
     * join playback after an operator changes the monitor setting. */
    assert(!ua_mkii_admission_ready(&u, true));
    u.mixer_rb_data[2] = BIT(16);
    assert(ua_mkii_admission_ready(&u, true));
    /* While capture runs, a peer prepare can outlast the panel sample.
     * Only publishing new DSP payloads depends on this freshness. */
    struct ua_device join = u;
    join.audio.transport_running = true;
    join.mkii_panel_sample_ns = 800 * NSEC_PER_MSEC;
    assert(!ua_mkii_admission_ready(&join, true));
    assert(ua_mkii_pcm_ready(&join));
    join.mkii_panel_sample_ns = 0;
    assert(!ua_mkii_admission_ready(&join, true));
    assert(ua_mkii_pcm_ready(&join));
    join.mkii_panel_sample_ns = 999 * NSEC_PER_MSEC;
    assert(ua_mkii_pcm_ready(&join) && join.audio.transport_running && !join.mkii_pcm_failed);
    /* A matched, linked LINE pair cannot be provisioned or join a live peer. */
    struct ua_device paired = join;
    paired.mixer_rb_data[0] = 65 | 0x104;
    paired.mixer_rb_data[3] = 28 | (28 << 6);
    assert(ua_mkii_cached_ready(&paired));
    assert(!ua_mkii_admission_ready(&paired, true) && !ua_mkii_pcm_ready(&paired));
    paired.audio.transport_running = false;
    assert(!ua_mkii_pcm_ready(&paired));
    const unsigned int panel_words[] = {2, 6, 38, 39};
    for (unsigned int i = 0; i < ARRAY_SIZE(panel_words); ++i) {
        struct ua_device bad = u;
        bad.mixer_rb_data[panel_words[i]] = U32_MAX;
        assert(!ua_mkii_admission_ready(&bad, true));
    }
    join.mixer_rb_data[3] = 2 << 28;
    assert(!ua_mkii_admission_ready(&join, true));
    const u32 bad_mon[] = { BIT(0), BIT(8), BIT(16), BIT(17), BIT(31) };
    for (unsigned int i = 0; i < ARRAY_SIZE(bad_mon); ++i) {
        struct ua_device bad = u;
        bad.mixer_rb_data[2] ^= bad_mon[i];
        assert(!ua_mkii_admission_ready(&bad, true));
        assert(ua_mkii_pcm_ready(&bad));
    }
    for (unsigned int bit = 8; bit <= 28; bit += 20) {
        struct ua_device bad = u;
        bad.mixer_rb_data[6] = BIT(bit);
        assert(!ua_mkii_admission_ready(&bad, true));
    }
    u.mkii_panel_sample_ns = 800 * NSEC_PER_MSEC + 1;
    assert(ua_mkii_admission_ready(&u, true));
    const u32 bad_rates[] = {0x200, 0x101, U32_MAX};
    for (unsigned int i = 0; i < ARRAY_SIZE(bad_rates); ++i) {
        for (int duo = 0; duo < 2; ++duo) {
            struct ua_device bad = u;
            bad.mkii_duplex = duo;
            ua_clock_lock_update(&bad, bad_rates[i]);
            ua_clock_lock_update(&bad, 0x201);
            assert(bad.mkii_pcm_failed == duo);
            assert(ua_mkii_pcm_ready(&bad) == !duo);
        }
    }
    REJECT(mixer_rb_seen, false);
    REJECT(aceface_done, false);
    REJECT(audio.io_ready, 0);
    REJECT(audio.io_map_active, 0);
    REJECT(audio.io_map_rate, 44100);
    REJECT(audio.buf_frame_size, 4096);
    REJECT(audio.io_layout_stale, 1);
    REJECT(audio.ax_fault_latch, 1);
    REJECT(audio.rec_channels, 33);
    REJECT(audio.play_channels, 45);
    REJECT(mixer_rb_data[0], U32_MAX);
    REJECT(mixer_rb_data[3], U32_MAX);
    REJECT(mixer_rb_data[0], BIT(24));
    for (int i = 0; i < 2; i++) {
        REJECT(audio.io_desc[i].valid, 0);
        REJECT(audio.io_desc[i].count, 0);
        REJECT(audio.io_desc_bad[i], 1);
        REJECT(audio.chan_map[i].channels, 2);
        REJECT(mixer_rb_data[0], 65 | BIT(6 * i + 2));
        REJECT(mixer_rb_data[0], 65 | BIT(6 * i + 3));
        for (unsigned int j = 0; j < u.audio.chan_map[i].channels; j++) {
            REJECT(audio.chan_map[i].slot[j], 0xff);
            REJECT(audio.chan_map[i].ch_id[j], 0);
        }
    }
    for (monitoring = -1; monitoring <= 3; monitoring++)
        assert(ua_mkii_pcm_ready(&u) == (monitoring == 0));
    monitoring = 0;
    for (int running = 0; running <= 1; running++) {
        u.audio.transport_running = running;
        monitoring = 3;
        assert(ua_mkii_running_transport(&u) == !!running);
        assert(!ua_mkii_pcm_ready(&u));
        monitoring = 0;
        /* Both physically selected input types work without writing a relay. */
        for (int modes = 0; modes < 4; modes++) {
            u.mixer_rb_data[0] = (modes & 1) | ((modes >> 1) << 6);
            assert(ua_mkii_pcm_ready(&u));
        }
    }
    regs[0] = 15 | BIT(5);
    assert(ua_mkii_pcm_ready(&u));
    const u32 bad_ctrl[] = {14, 13, 11, 7, 15 | BIT(7), 15 | BIT(8), 15 | BIT(9), U32_MAX};
    const u32 bad_dma[] = {1, 3, 15, U32_MAX};
    for (unsigned int i = 0; i < ARRAY_SIZE(bad_ctrl) + ARRAY_SIZE(bad_dma); i++) {
        struct ua_device peer = u;
        if (i < ARRAY_SIZE(bad_ctrl))
            regs[0] = bad_ctrl[i];
        else
            regs[1] = bad_dma[i - ARRAY_SIZE(bad_ctrl)];
        assert(!ua_mkii_running_transport(&peer) && peer.mkii_pcm_failed);
        peer.mkii_pcm_failed = false;
        assert(!ua_mkii_pcm_ready(&peer) && peer.mkii_pcm_failed);
        regs[0] = 15;
        regs[1] = 7;
        assert(!ua_mkii_pcm_ready(&peer));
        assert(!ua_mkii_running_transport(&peer));
    }
    assert(ua_mkii_pcm_ready(&u));
    live = false;
    assert(!ua_mkii_pcm_ready(&u));
    live = true;
    link = false;
    assert(!ua_mkii_pcm_ready(&u));
    return 0;
}
""")


def test_mkii_boot_transport_dma_pulse():
    audio = csrc.source('ua_audio.c')
    header = csrc.source('ua_apollo.h')
    names = {
        'UA_REG_AX_BUF_SIZE', 'UA_REG_AX_DMA_BLKSZ', 'UA_REG_AX_SAMPLE_POS',
        'UA_REG_AX_CONTROL', 'UA_REG_AX_FRAME_CFG', 'UA_REG_AX_PLAY_CH',
        'UA_REG_AX_REC_CH', 'UA_REG_AX_P2P_ROUTE', 'UA_REG_AX_STATUS',
        'UA_REG_AX_FRAME_CTR', 'UA_REG_DMA_CTRL', 'UA_AX_CTRL_DMA_EN',
        'UA_AX_CTRL_START_EXT', 'UA_DMA_RESET_V2_MASK',
        'UA_MAX_CHANNELS', 'UA_DEFAULT_PLAY_CH', 'UA_DEFAULT_REC_CH',
        'UA_DMA_BUF_SIZE', 'UA_SAMPLE_BYTES', 'UA_MAX_BUF_FRAMES',
    }
    macros = '\n'.join(line for line in header.splitlines()
                       if line.startswith('#define UA_DEV_') or
                       (line.startswith('#define ') and line.split()[1] in names))
    legacy = csrc.between(audio, 'struct ua_legacy_dma {', 'static const struct ua_legacy_dma *ua_legacy_row(')
    start = legacy + '\n'.join(csrc.extract(audio, sig) for sig in (
        'static const struct ua_legacy_dma *ua_legacy_row(', 'static void ua_legacy_counts(',
        'static unsigned int ua_calc_buf_frame_size(', 'static bool ua_mkii_ax_matches(',
        'int ua_boot_transport_start('))
    csrc.build_and_run(PREFIX + macros + r'''
#include <errno.h>
#define U32_MAX UINT32_MAX
#define dev_dbg(...) ((void)0)
#define dev_warn(...) ((void)0)
#define usleep_range(...) ((void)0)
#define max(a,b) ((a) > (b) ? (a) : (b))
#define rounddown_pow_of_two(x) (1u << (31 - __builtin_clz(x)))
static int play_ch = -1, rec_ch = -1;

struct ua_device {
    bool mkii_duplex;
    u32 device_type;
    u32 status, frame_counter, control, dma, dma_readback;
    int handshake_error;
};
static char events[8];
static unsigned int event_count, pulse_count;
static u32 pulse[2];

static void record(char event)
{
    assert(event_count < ARRAY_SIZE(events) - 1);
    events[event_count++] = event;
}

/* The Twin MkII uses the stereo fallback until the firmware map is available. */
static const struct { u32 reg, value; } boot[] = {
    {UA_REG_AX_BUF_SIZE, 8191}, {UA_REG_AX_DMA_BLKSZ, 23},
    {UA_REG_AX_SAMPLE_POS, 0}, {UA_REG_AX_CONTROL, 0},
    {UA_REG_AX_FRAME_CFG, 16}, {UA_REG_AX_PLAY_CH, 3}, {UA_REG_AX_REC_CH, 2},
    {UA_REG_AX_P2P_ROUTE, 0x102}, {UA_REG_AX_CONTROL, 1}, {UA_REG_AX_CONTROL, 0x20f},
};
static unsigned int writes;

static int ua_aceface_handshake(struct ua_device *ua)
{
    record('H');
    return ua->handshake_error;
}

static u32 ua_read(struct ua_device *ua, u32 reg)
{
    switch (reg) {
    case UA_REG_AX_STATUS: return ua->status;
    case UA_REG_AX_FRAME_CTR: return ua->frame_counter;
    case UA_REG_AX_CONTROL: return ua->control;
    case UA_REG_DMA_CTRL:
        record('R');
        return pulse_count ? ua->dma_readback : ua->dma;
    default:
        assert(false);
        return 0;
    }
}

static void ua_write(struct ua_device *ua, u32 reg, u32 value)
{
    (void)ua;
    if (reg == UA_REG_DMA_CTRL) {
        record('W');
        assert(pulse_count < ARRAY_SIZE(pulse));
        assert(writes == ARRAY_SIZE(boot));
        pulse[pulse_count++] = value;
    } else {
        assert(writes < ARRAY_SIZE(boot));
        assert(reg == boot[writes].reg && value == boot[writes].value);
        writes++;
    }
}

static void msleep(unsigned int milliseconds)
{
    assert(milliseconds == 50);
    record('S');
}
''' + start + r'''

static void check(struct ua_device ua, int error, const char *expected)
{
    memset(events, 0, sizeof(events));
    event_count = pulse_count = writes = 0;
    ua.device_type = UA_DEV_APOLLO_TWIN_MKII;
    assert(ua_boot_transport_start(&ua) == error);
    assert(writes == ARRAY_SIZE(boot) - (error == -ENODEV));
    assert(strcmp(events, expected) == 0);
    if (strchr(expected, 'W')) {
        assert(pulse_count == 2);
        assert(pulse[0] == (ua.dma | UA_DMA_RESET_V2_MASK));
        assert(pulse[1] == ua.dma);
    }
}

int main(void)
{
    const struct ua_device good = {
        .mkii_duplex = true, .frame_counter = 8, .control = UA_AX_CTRL_START_EXT,
        .dma = 7, .dma_readback = 7,
    };
    struct ua_device bad = good;
    const u32 bad_enables[] = {0, 1, 3, 5, 15, U32_MAX};
    const u32 bad_readbacks[] = {0, 3, 7 | UA_DMA_RESET_V2_MASK, U32_MAX};

    check(good, 0, "HRWWRS");
    bad.status = U32_MAX;
    check(bad, -ENODEV, "");
    bad = good;
    bad.frame_counter = 0;
    check(bad, -EIO, "");
    bad.frame_counter = U32_MAX;
    check(bad, -EIO, "");
    bad = good;
    bad.control = good.control | BIT(5);
    check(bad, 0, "HRWWRS");
    const u32 bad_ctrl[] = {0, 15, 0x20e, 0x20d, 0x20b, 0x207,
                            0x20f | BIT(7), 0x20f | BIT(8), U32_MAX};
    for (unsigned int i = 0; i < ARRAY_SIZE(bad_ctrl); i++) {
        bad.control = bad_ctrl[i];
        check(bad, -EIO, ""); /* no ACEFACE, no pulse */
    }
    bad = good;
    bad.handshake_error = -ETIMEDOUT;
    check(bad, -ETIMEDOUT, "H");
    bad = good;
    for (unsigned int i = 0; i < ARRAY_SIZE(bad_enables); i++) {
        bad.dma = bad_enables[i];
        check(bad, -EIO, "HR");
    }
    bad = good;
    for (unsigned int i = 0; i < ARRAY_SIZE(bad_readbacks); i++) {
        bad.dma_readback = bad_readbacks[i];
        check(bad, -EIO, "HRWWR");
    }

    struct ua_device legacy = {
        .status = U32_MAX, .control = U32_MAX, .dma = 1,
        .dma_readback = U32_MAX, .handshake_error = -ETIMEDOUT,
    };
    check(legacy, -ETIMEDOUT, "HRWWRS");
    legacy.handshake_error = 0;
    check(legacy, 0, "HRWWRS");
}
''')


def test_mkii_clock_loss_blocks_prepared_start_after_recovery():
    """Exercise notification, both rate samples and a peer-open DSP fault before START."""
    from test_period_timer_lifetime import PREFIX as timer

    audio = csrc.source('ua_audio.c')
    handler = csrc.extract(audio, 'static void ua_dsp_service_handler(')
    lost = csrc.extract(handler, 'if (notif == 0xFFFFFFFF)')
    fields = """
        bool connected, dsp_service_running, transport_running, mkii_clock_confirmed;
        u32 rate_acked, sample_rate, clock_source, rate_index;
    """
    prefix = timer.replace('PCM_FIELDS', fields).replace('int lock;', 'int lock; bool dsps_connected;')
    funcs = [csrc.extract(audio, sig) for sig in (
        'bool ua_mkii_clock_sample(', 'bool ua_audio_plugin_rate_ready(',
        'static void ua_mkii_stop_playback(', 'static int ua_pcm_trigger(')]
    funcs.append(csrc.extract(csrc.source('ua_core.c'), 'const char *ua_mkii_link_failure('))
    funcs.append(csrc.extract(audio, 'static bool ua_mkii_check_transport('))
    funcs.append(csrc.extract(audio, 'bool ua_mkii_transport_ready('))
    funcs.append(csrc.extract(audio, 'static bool ua_mkii_pcm_ready('))
    csrc.build_and_run(r'''
#define PCM_FIXTURE 1
typedef unsigned int u32;
#define U32_MAX (~0u)
''' + prefix + r'''
#define lockdep_assert_held(p) assert(*(p))
#define mutex_unlock(p) assert(--*(p) == 0)
#define dev_warn(...) ((void)0)
static bool dsp_fault;
#define mkii_direct false
#define atomic_set(p,v) atomic_store(p,v)
#define ua_mkii_dsp_failure(u) (dsp_fault ? "dsp_fault" : NULL)
#define ua_mkii_admission_ready(u, parked) (!(u)->mkii_pcm_failed)
#define ua_mkii_present(u) true
#define ua_strips_live(u) true
#define ua_strips_mkii_monitor(u) 0
#define dev_dbg(...) ((void)0)
#define UA_REG_AX_CONTROL 3
#define UA_REG_DMA_CTRL 4
#define UA_AX_CTRL_START 15
#define ua_mkii_ax_matches(v, expected) ((v) == (expected))
#define UA_REG_NOTIF_RATE_INFO 1
#define UA_REG_AX_SAMPLE_POS 2
static int fail_read, samples;
static u32 ua_read(struct ua_device *ua, u32 reg)
{
    assert(ua->lock);
    if (reg == UA_REG_AX_CONTROL) return UA_AX_CTRL_START;
    if (reg == UA_REG_DMA_CTRL) return 7;
    assert(reg == UA_REG_NOTIF_RATE_INFO);
    return ++samples == fail_read ? 0x101 : 0x201;
}
static void notify(struct ua_device *ua, u32 notif)
{
    struct ua_audio *audio = &ua->audio;
''' + lost + r'''
}
''' + '\n'.join(funcs) + r'''
int main(void)
{
    atomic_store(&permit, 1);
    /* 0 is an unreadable notification. 1 and 2 are the two rate samples
     * during admission of the other direction. 3 is a DSP failure after
     * two good reads. 4 is an unaffected probe. */
    for (int fault = 0; fault <= 4; ++fault) {
        struct ua_device u = { .lock = 1, .dsps_connected = true, .mkii_duplex = true,
            .audio = { .connected = true, .transport_running = true, .mkii_clock_confirmed = true,
                       .sample_rate = 48000, .rate_index = 2,
                       .clock_source = 12, .rate_acked = 48000, .dsp_service_running = true } };
        struct snd_pcm_status st = {0};
        struct snd_pcm_runtime rt = { .buffer_size = 8192, .status = &st };
        struct snd_pcm_substream play = { &u, SNDRV_PCM_STREAM_PLAYBACK, &rt };
        pthread_mutex_init(&u.audio.timer_lock, NULL);
        samples = 0;
        fail_read = fault;
        if (!fault) {
            notify(&u, U32_MAX);
            assert(!u.lock && !u.audio.dsp_service_running);
            u.lock = 1;
            u.audio.dsp_service_running = true;
        } else if (fault < 3) {
            assert(ua_mkii_link_failure(&u) && samples == fault);
        } else {
            dsp_fault = fault == 3;
            assert(ua_mkii_pcm_ready(&u) == (fault == 4));
            assert(samples == 2);
            dsp_fault = false;
        }
        fail_read = 0;
        assert(!ua_mkii_link_failure(&u)); /* link recovered for teardown */
        assert(ua_mkii_pcm_ready(&u) == (fault == 4));
        u.lock = 0;
        assert(ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START) == (fault < 4 ? -EPIPE : 0));
        assert(u.audio.mkii_play_work.pending == (fault == 4));
        assert(u.audio.period_timer_running == (fault == 4));
        pthread_mutex_destroy(&u.audio.timer_lock);
    }
}
''', threads=True)
