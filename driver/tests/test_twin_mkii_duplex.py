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
static unsigned int mkii_controls;
static bool mixer_mailbox = true;
static const char *mkii_duplex_bdf = "0000:01:00.0";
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
	for (mkii_controls = 1; mkii_controls < 5; mkii_controls++)
		if (mkii_controls != 3)
			assert(ua_init() == -EINVAL);
	mkii_controls = 3;
	mixer_mailbox = false;
	assert(ua_init() == -EINVAL);
	mixer_mailbox = true;
	check(3, 0x1c03, 3, 0, 2, 1);
	mkii_controls = 0;
	check(1, 0x81c0b, 0x8000b, -ENODEV, 2, 0);
	check(3, 0x81c0b, 0x8000b, -ENODEV, 2, 0);
	check(3, 0x1c03, 3, 0, 2, 1);
	check(3, 0x1c03, 0x8000b, 0, 2, 0);
	check(3, 0x81c0b, 3, 0, 2, 0);
	check(3, 0x81c0b, 0x8000a, 0, 2, 0);
	check(3, 0x81c0a, 0x8000b, 0, 1, 0);
	check(3, UINT32_MAX, UINT32_MAX, 0, 1, 0);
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
	mkii_controls = 3;
	assert(ua_init() == -EINVAL);
	mkii_controls = 0;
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
    functions = [csrc.extract(core, sig) for sig in (
        'static const char *ua_mkii_dsp_failure(',
        'const char *ua_mkii_link_failure(',
        'static bool ua_mkii_link_ready(',
        'static bool ua_mkii_payload_ready(',
        'static ssize_t mkii_strips_start_store(',
        'static ssize_t mkii_strips_stop_store(')]
    csrc.build_and_run(PREFIX + r'''
#include <errno.h>
#include <sys/types.h>
#define UA_REG_FPGA_REV 0x2218
#define UA_REG_NOTIF_RATE_INFO 0xc07c
#define UA_REG_AX_CONTROL 0x2248
#define UA_DSP_WIN_SIZE 0x10
#define UA_DSP_WIN_BASE 0x184
#define UA_DSP_WIN_BOOT 0x1a4
#define UA_DSP_FAULT_MASK 0x80007f
#define ua_plugin_dsp_window(i) ((i) * 0x800)
#define ua_plugin_dsp_admitted(u, i) ((u)->dsp[i].owned)
#define ua_audio_plugin_rate_ready(u) ((u)->ready)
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
	bool (*payload_ready)(struct ua_device *);
};
struct ua_device {
	struct host *host;
	int lock, shutdown, mkii_pcm_open, mkii_clock;
	bool ready, dsps_connected, mkii_pcm_used;
	u32 fpga_rev;
	struct { bool owned; struct { bool live; } cmd, resp; } dsp[2];
	struct {
		u32 sample_rate, clock_source, rate_index;
		bool transport_running, ax_fault_latch;
	} audio;
};

enum { UA_MKII_CLOCK_NEW, UA_MKII_CLOCK_PENDING, UA_MKII_CLOCK_FAILED, UA_MKII_CLOCK_VERIFIED };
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
		.fpga_rev = 0x9c0c852b, .audio = { 48000, 12, 2, false, false } };
	struct device dev = { &u };
	char hashes[320] = {};
	const u32 geometry[] = { 0x4000, 0xa9b9, 0x1fff, 0xff51b0, 0xe0000, 0x92800,
				  0xc5000, 0x8008e50, 0x80, 0x80, 0x8000 };
#define START() mkii_strips_start_store(&dev, NULL, hashes, sizeof(hashes))
#define STOP() mkii_strips_stop_store(&dev, NULL, "stop", 4)
	regs[0x2218 / 4] = u.fpga_rev;
	regs[0xc07c / 4] = 0x201;
	for (unsigned int i = 0; i < 2; ++i) {
		u.dsp[i].owned = u.dsp[i].cmd.live = u.dsp[i].resp.live = true;
		regs[(0x800 * i + 0x1a4) / 4] = i ? 0x8000b : 0x81c0b;
		for (unsigned int j = 0; j < ARRAY_SIZE(geometry); ++j) {
			u32 off = j < 4 ? 0x10 + j * 4 : 0x184 + (j - 4) * 4;
			regs[(0x800 * i + off) / 4] = h.dsp[i].regs[j] = geometry[j];
		}
	}
#define REJECT(field) do { (field) ^= 1; assert(START() == -EIO); (field) ^= 1; } while (0)
	REJECT(u.shutdown);
	REJECT(u.ready);
	REJECT(u.dsps_connected);
	REJECT(u.audio.sample_rate);
	REJECT(u.audio.clock_source);
	REJECT(u.audio.rate_index);
	REJECT(regs[0xc07c / 4]);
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
	u.ready = false;
	assert(!h.payload_ready(&u));
	u.ready = true;
	jiffies += 1999;
	assert(h.payload_ready(&u));
	jiffies++;
	assert(!h.payload_ready(&u));
	mutex_unlock(&u.lock);

	assert(mkii_strips_stop_store(&dev, NULL, "stop\n", 5) == -EINVAL);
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
    inputs = csrc.extract(csrc.source('ua_apollo.h'), 'static inline bool ua_mkii_inputs_ready(')
    assert prep.index('ua_io_map_prepare(ua)') < prep.index('!ua_mkii_pcm_ready(ua)') < prep.index('ua_write(')
    assert 'dma_ctrl != 7' in prep and 'frame_ctr != 8' in prep
    macros = ''.join(line+'\n' for line in hdr.replace('\\\n','').splitlines()
                     if line.startswith(('#define UA_RB_PREAMP_GAINC(', '#define UA_RB_PREAMP_MICLINE(',
                                         '#define UA_RB_PREAMP_48V(', '#define UA_RB_HIZ_DETECT(',
                                         '#define UA_RB_PREAMP_LINK(')))
    csrc.build_and_run(r"""
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
typedef unsigned int u32;
#define UA_DIR_REC 0
#define UA_DIR_PLAY 1
#define lockdep_assert_held(x) ((void)0)
static bool live = true, link = true;
static int monitoring;
#define ua_strips_mkii_monitor(x) monitoring
#define UA_REG_AX_CONTROL 0
#define UA_REG_DMA_CTRL 1
#define UA_AX_CTRL_START 15
#define UA_AX_CTRL_EXT_MODE 512
#define U32_MAX (~0u)
#define BIT(i) (1u << (i))
#define dev_dbg(...) ((void)0)
static u32 regs[] = {15, 7};
#define ua_read(u, reg) regs[reg]
#define ua_strips_live(x) live
#define ua_mkii_link_failure(x) (link ? NULL : "link")
struct ua_chan_map { int channels, slot[2], ch_id[2]; };
struct ua_audio {
    struct ua_chan_map chan_map[2];
    int io_ready, io_layout_stale, transport_running, io_map_active, io_map_rate;
    int ax_fault_latch, buf_frame_size, io_desc_bad[2], rec_channels, play_channels;
    struct { int valid, count; } io_desc[2];
};
enum { UA_MKII_CLOCK_NEW, UA_MKII_CLOCK_PENDING, UA_MKII_CLOCK_FAILED, UA_MKII_CLOCK_VERIFIED };
struct ua_device { struct ua_audio audio; u32 mixer_rb_data[4], mkii_clock;
                   bool mixer_rb_seen, aceface_done, mkii_pcm_failed; };
""" + macros + inputs + csrc.extract(audio, 'bool ua_mkii_io_ready(') + csrc.extract(audio, 'static bool ua_mkii_pcm_ready(') + r"""
int main(void)
{
    struct ua_device u = {
        .audio = { .chan_map = {{16,{0,1},{1,2}}, {10,{0,1},{0x901,0x902}}}, .io_ready = 1, .io_map_active = 1,
                   .io_map_rate = 48000, .buf_frame_size = 8192, .rec_channels = 34,
                   .play_channels = 46, .io_desc = {{1,34},{1,46}} },
        .mixer_rb_data = {65,0,0,28 + (30 << 6)}, .mixer_rb_seen = true, .aceface_done = true
    };
    assert(ua_mkii_pcm_ready(&u));
#define REJECT(field,value) do { struct ua_device bad = u; bad.field = value; \
    assert(!ua_mkii_pcm_ready(&bad)); } while (0)
    REJECT(mkii_clock, UA_MKII_CLOCK_PENDING);
    REJECT(mkii_clock, UA_MKII_CLOCK_FAILED);
    u.mkii_clock = UA_MKII_CLOCK_VERIFIED;
    assert(ua_mkii_pcm_ready(&u));
    REJECT(mkii_pcm_failed, true);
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
    for (int i = 0; i < 2; i++) {
        REJECT(audio.io_desc[i].valid, 0);
        REJECT(audio.io_desc[i].count, 0);
        REJECT(audio.io_desc_bad[i], 1);
        REJECT(audio.chan_map[i].channels, 2);
        for (int j = 0; j < 2; j++) {
            REJECT(audio.chan_map[i].slot[j], 1 - j);
            REJECT(audio.chan_map[i].ch_id[j], 0);
        }
    }
    for (monitoring = -1; monitoring <= 3; monitoring++)
        assert(ua_mkii_pcm_ready(&u) == (monitoring == 0));
    monitoring = 0;
    for (int running = 0; running <= 1; running++) {
        u.audio.transport_running = running;
        /* Hi-Z, link and phantom affect new direct sends, not PCM. */
        const u32 switches[] = { BIT(24), BIT(2), BIT(8), BIT(3), BIT(9) };
        assert(ua_mkii_inputs_ready(65));
        for (unsigned int j = 0; j < sizeof(switches) / sizeof(switches[0]); j++) {
            u.mixer_rb_data[0] = 65 | switches[j];
            assert(!ua_mkii_inputs_ready(u.mixer_rb_data[0]));
            assert(ua_mkii_pcm_ready(&u));
        }
        /* Both physically selected input types work without writing a relay. */
        for (int modes = 0; modes < 4; modes++) {
            u.mixer_rb_data[0] = (modes & 1) | ((modes >> 1) << 6);
            assert(ua_mkii_pcm_ready(&u));
        }
    }
    regs[0] = 15 | BIT(5);
    assert(ua_mkii_pcm_ready(&u));
    for (unsigned bit = 0; bit < 4; bit++) {
        regs[0] = 15 ^ BIT(bit);
        assert(!ua_mkii_pcm_ready(&u));
    }
    for (unsigned bit = 7; bit <= 9; bit++) {
        regs[0] = 15 | BIT(bit);
        assert(!ua_mkii_pcm_ready(&u));
    }
    regs[0] = ~0u;
    assert(!ua_mkii_pcm_ready(&u));
    regs[0] = 15;
    regs[1] = 1;
    assert(!ua_mkii_pcm_ready(&u));
    regs[1] = 7;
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
    }
    macros = '\n'.join(line for line in header.splitlines()
                       if line.startswith('#define ') and line.split()[1] in names)
    start = csrc.extract(audio, 'int ua_boot_transport_start(')
    csrc.build_and_run(PREFIX + macros + r'''
#include <errno.h>
#define U32_MAX UINT32_MAX
#define dev_dbg(...) ((void)0)
#define dev_warn(...) ((void)0)
#define usleep_range(...) ((void)0)

struct ua_device {
    bool mkii_duplex;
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

static void ua_legacy_counts(struct ua_device *ua, unsigned int *play, unsigned int *rec)
{
    (void)ua;
    *play = 46;
    *rec = 34;
}

static unsigned int ua_calc_buf_frame_size(unsigned int play, unsigned int rec)
{
    assert(play == 46 && rec == 34);
    return 8192;
}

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
        pulse[pulse_count++] = value;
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
    event_count = pulse_count = 0;
    assert(ua_boot_transport_start(&ua) == error);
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
    bad.control = U32_MAX;
    check(bad, -EIO, "");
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
