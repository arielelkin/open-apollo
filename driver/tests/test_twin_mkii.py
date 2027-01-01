# SPDX-License-Identifier: GPL-2.0-only
"""48 kHz Twin MkII routing with the native TB2 DUO descriptors."""
import re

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

DEVICE = r'''
struct ua_device {
	struct {
		const struct ua_model_desc *model;
		struct ua_io_desc io_desc[UA_DIRS];
	} audio;
};
'''

MAIN = r'''
int main(void)
{
	struct ua_device ua = {};
	struct ua_chan_map map;
	char note[UA_MAX_CHANNELS * 5 + 1];
	unsigned int mode;
	struct ua_io_desc *in = &ua.audio.io_desc[UA_DIR_REC];
	struct ua_io_desc *out = &ua.audio.io_desc[UA_DIR_PLAY];

	ua.audio.model = ua_model_lookup(UA_DEV_APOLLO_TWIN_MKII, NULL);
	assert(ua.audio.model && !strcmp(ua.audio.model->name, "Apollo Twin MkII"));
	assert(ua.audio.model->preamps == 2);
	/* Before DSP startup, firmware 0x090f8d84 on MacBookPro11,3. */
	*in = (struct ua_io_desc) { .valid = true, .count = 34, .ids = {
		0x0001, 0x0002, 0x0103, 0x0104, 0x0305, 0x0306, 0x0307, 0x0308,
		0x0401, 0x0402, 0x0403, 0x0404, 0x0405, 0x0406, 0x0407, 0x0408,
		0x0501, 0x0502, 0x0701, 0x0702, 0x0703, 0x0704, 0x0705, 0x0706,
		0x0707, 0x0708, 0x0901, 0x0902, 0x0201, 0x0202, 0x0203, 0x0204,
		0x0b01, 0x0b02,
	} };
	*out = (struct ua_io_desc) { .valid = true, .count = 46, .ids = {
		0x0901, 0x0902, 0x0301, 0x0302, 0x0303, 0x0304, 0x0305, 0x0306,
		0x0307, 0x0308, 0x0401, 0x0402, 0x0403, 0x0404, 0x0405, 0x0406,
		0x0407, 0x0408, 0x0501, 0x0502, 0x0701, 0x0702, 0x0703, 0x0704,
		0x0705, 0x0706, 0x0707, 0x0708, 0x0a01, 0x0a02, 0x0a03, 0x0a04,
		0x0a05, 0x0a06, 0x0a07, 0x0a08, 0x0c01, 0x0c02, 0x0c03, 0x0c04,
		0x0c05, 0x0c06, 0x0c07, 0x0c08, 0x0c09, 0x0c0a,
	} };

	for (mode = 0; mode < UA_DIG_MODES; mode++) {
		ua_chan_map_build(&ua, UA_DIR_REC, 48000, mode, &map, note, sizeof(note));
		assert(map.channels == (mode == UA_DIG_ADAT ? 22 : 16));
		assert(map.ch_id[0] == 1 && map.slot[0] == 0);
		assert(map.ch_id[1] == 2 && map.slot[1] == 1);
		assert(map.slot[2] == 26 && map.slot[3] == 27);
		assert(map.slot[4] == 18 && map.ch_id[4] == 0x0701);

		ua_chan_map_build(&ua, UA_DIR_PLAY, 48000, mode, &map, note, sizeof(note));
		assert(map.channels == 10);
		assert(map.ch_id[0] == 0x0901 && map.slot[0] == 0);
		assert(map.ch_id[1] == 0x0902 && map.slot[1] == 1);
		assert(map.slot[2] == 30 && map.slot[3] == 31);
		assert(map.slot[4] == 20 && map.ch_id[4] == 0x0701);
		assert(map.slot[8] == 28 && map.slot[9] == 29);
		assert(!note[0]);
	}
	/* A missing monitor must not be sent to a headphone output. */
	out->ids[0] = 0x0c0b;
	ua_chan_map_build(&ua, UA_DIR_PLAY, 48000, UA_DIG_SPDIF, &map, note, sizeof(note));
	assert(map.slot[0] == UA_CHAN_NO_SLOT && map.slot[1] == 1);
	return 0;
}
'''


def test_twin_mkii_stereo_map():
    hdr = csrc.source('ua_apollo.h')
    audio = csrc.source('ua_audio.c')
    defines = re.findall(
        r'^#define UA_(?:MAX_CHANNELS|IO_DESC_HDR_WORDS|RATE_192000|'
        r'DEV_APOLLO_TWIN_MKII|CHAN_TYPE_ADAT)\s.*$', hdr + audio, re.M)
    types = csrc.between(hdr, '#define UA_RATE_BAND_LOMID', '/*\n * Period-tracking')
    functions = [csrc.extract(audio, sig) for sig in (
        'const struct ua_model_desc *ua_model_lookup(',
        'static int ua_io_desc_find(',
        'static unsigned int ua_rate_band(',
        'static bool ua_route_hidden_at_rate(',
        'static void ua_chan_map_build(')]
    csrc.build_and_run('\n'.join([PREFIX, *defines, types, DEVICE,
                                  csrc.source('ua_models_gen.h'), *functions, MAIN]))


def test_mkii_probe_modes_before_pci():
    """Only valid mode combinations may proceed to identify or set up PCI."""
    core = csrc.source('ua_core.c')
    assert 'MODULE_INFO(mkii_live_lanes, "2");' in core
    assert 'MODULE_INFO(mkii_live_four, "1");' in core
    assert 'MODULE_INFO(mkii_live_direct, "1");' in core
    assert 'module_param(mkii_live_direct, bool, 0444);' in core
    assert 'MODULE_INFO(mkii_live_inputs, "1");' in core
    assert 'module_param(mkii_live_inputs, bool, 0444);' in core
    assert 'module_param(mkii_live_lanes, uint, 0444);' in core
    desktop = ''.join(csrc.extract(core, name) for name in (
        'bool ua_mkii_desktop(', 'bool ua_mkii_relay_profile(', 'bool ua_mkii_phantom_profile(',
        'static unsigned int ua_mkii_desktop_lanes('))
    probe = csrc.extract(core, 'static int ua_probe(')
    state = csrc.between(core, 'enum ua_mkii_probe_state {', 'bool ua_mkii_panel_test;')
    # Replace the first allocation and everything beyond it with a sentinel.
    guards = csrc.between(probe, 'if (', 'ua = kzalloc(')
    profiles = (csrc.between(csrc.source('ua_plugin_host.h'), 'struct ua_mkii_classic {',
                             'struct ua_plugin_host {') +
                csrc.extract(csrc.source('ua_mkii_classic.h'),
                             'const struct ua_mkii_classic *ua_mkii_classic_lookup('))
    csrc.build_and_run(PREFIX + r'''
#include <errno.h>
typedef int atomic_t;
#define ATOMIC_INIT(v) (v)
#define atomic_read(p) (*(p))
''' + state + profiles + r'''
static const char *mkii_test_bdf, *identify_only;
static bool strips, ua_mkii_panel_test, ua_mkii_duplex, mkii_capture_once;
static unsigned int mkii_controls;
static bool mkii_monitor_test, mixer_mailbox, mkii_inventory;
static bool mkii_source_switch, mkii_mic_controls, mkii_mic_gain, mkii_insert_record;
static bool mkii_insert_virtual, mkii_preamp_edits, mkii_desktop_insert, mkii_live_insert, config;
static bool mkii_live_direct, mkii_live_inputs, mkii_manual_phantom;
static u32 mkii_insert_render_id, mkii_classic, mkii_live_lanes;
#define UA_BOARD_QUERY_BASE 0x800
#define UA_BOARD_QUERY_WORDS 768
static int touched;
#define ua_strips_wanted() strips
#define ua_strips_mkii_desktop_config(n) (config && profile == (n))
static unsigned profile = 1;
#define pci_name(pdev) (pdev)
#define ua_identify_only(pdev) (++touched, 1)
''' + desktop + r'''
static int probe(const char *pdev)
{
	const struct ua_mkii_classic *classic;
''' + guards + r'''
	touched++;
	return 2;
}

int main(void)
{
	enum { PANEL = 16, ONCE = 32, DUPLEX = 64, MONITOR = 128 };
	for (int desktop = 0; desktop < 8; desktop++)
	for (int effect = 0; effect < 16; effect++)
	for (int mode = 0; mode < 16; mode++)
	for (int flags = 0; flags < 1280; flags++) {
		mkii_insert_virtual = effect >= 5;
		mkii_desktop_insert = desktop & 1;
		mkii_preamp_edits = desktop & 2;
		config = desktop & 4;
		mkii_insert_record = effect == 2 || effect == 3 || effect == 5 || effect == 7 || effect == 9;
		mkii_insert_render_id = effect == 4 ? 0xb00 : effect == 1 || effect == 2 ? 2067 : 0;
		if (mkii_insert_virtual)
			mkii_insert_render_id = effect == 9 ? 2068 : effect >= 7 ? 2067 : 2054;
		/* Add matching, disabled, wrong-family and unreviewed developer codes. */
		mkii_classic = 0;
		if (effect >= 14) {
			mkii_insert_record = true;
			mkii_insert_render_id = effect == 14 ? 2067 : 2054;
			mkii_classic = 10;
		} else if (effect >= 10) {
			mkii_insert_record = true;
			mkii_insert_render_id = effect == 13 ? 2120 : 2075;
			mkii_classic = effect == 10 ? 1 : effect == 11 ? 0 : effect == 12 ? 2 : 8;
		}
		mkii_inventory = mode & 1;
		mkii_source_switch = mode & 2;
		mkii_mic_controls = mode & 4;
		mkii_mic_gain = mode & 8;
		mkii_test_bdf = flags & 1 ? "twin" : NULL;
		identify_only = flags & 2 ? "twin" : NULL;
		strips = flags & 4;
		mixer_mailbox = flags & 8;
		ua_mkii_panel_test = flags & PANEL;
		mkii_capture_once = flags & ONCE;
		ua_mkii_duplex = flags & DUPLEX;
		mkii_monitor_test = flags & MONITOR;
		mkii_controls = flags >> 8;
		bool allowed = false;
		switch (flags & (PANEL | ONCE | DUPLEX | MONITOR)) {
		case 0: /* regular probe or identify */
			allowed = true;
			break;
		case PANEL:
		case DUPLEX | MONITOR:
			if (!mixer_mailbox)
				break;
			/* fall through */
		case ONCE:
		case DUPLEX:
			allowed = mkii_test_bdf && strips && !identify_only;
			break;
		}
		if (mkii_controls)
			allowed &= mkii_controls <= 3 && !mkii_monitor_test && ua_mkii_duplex && mixer_mailbox;
		if (mkii_inventory)
			allowed &= mode == 1 && (flags & ~8) == 5;
		if (mkii_desktop_insert)
			allowed &= desktop == 7 && (effect == 5 || effect == 10 || effect == 14) && mode == 6 &&
				   flags == (5 | 8 | DUPLEX | (3 << 8));
		else if (effect)
			allowed &= (effect <= 2 || effect == 5 || effect == 7) && !mode && (flags & ~8) == (5 | DUPLEX);
		touched = 0;
		assert(probe("twin") == (allowed ? (identify_only ? 1 : 2) : -EINVAL));
		assert(touched == allowed);
		mkii_live_direct = true;
		touched = 0;
		assert(probe("twin") == -EINVAL && !touched);
		mkii_live_direct = false;
		mkii_live_insert = true;
		touched = 0;
		bool live = allowed && mkii_desktop_insert && effect == 5;
		assert(probe("twin") == (live ? 2 : -EINVAL) && touched == live);
		mkii_live_direct = true;
		touched = 0;
		assert(probe("twin") == (live ? 2 : -EINVAL) && touched == live);
		mkii_live_direct = false;
		profile = 2;
		mkii_live_inputs = mkii_live_direct = true;
		assert(probe("twin") == -EINVAL);
		mkii_live_inputs = mkii_live_direct = false;
		touched = 0;
		assert(probe("twin") == (live ? 2 : -EINVAL) && touched == live);
		mkii_live_insert = false;
		if (mkii_desktop_insert) {
			touched = 0;
			assert(probe("twin") == -EINVAL && !touched);
		}
		profile = 4;
		touched = 0;
		mkii_live_insert = true;
		assert(probe("twin") == -EINVAL && !touched);
		mkii_live_lanes = 4;
		assert(probe("twin") == (live ? 2 : -EINVAL) && touched == live);
		touched = 0;
		mkii_live_inputs = true;
		assert(probe("twin") == -EINVAL && !touched);
		mkii_live_direct = true;
		assert(probe("twin") == (live ? 2 : -EINVAL) && touched == live);
		mkii_manual_phantom = true;
		touched = 0;
		assert(probe("twin") == (live ? 2 : -EINVAL) && touched == live);
		mkii_live_inputs = false;
		touched = 0;
		assert(probe("twin") == -EINVAL && !touched);
		mkii_manual_phantom = false;
		mkii_live_inputs = mkii_live_direct = false;
		touched = 0;
		mkii_live_insert = false;
		assert(probe("twin") == -EINVAL && !touched);
		if (live) {
			mkii_live_insert = true;
			for (mkii_live_lanes = 1; mkii_live_lanes <= 8; mkii_live_lanes++)
				if (mkii_live_lanes != 4)
					assert(probe("twin") == -EINVAL && !touched);
			mkii_live_lanes = 4;
			for (profile = 1; profile < 4; profile++)
				assert(probe("twin") == -EINVAL && !touched);
			mkii_live_insert = false;
		}
		profile = 1;
		mkii_live_lanes = 0;
		if (mkii_test_bdf) {
			touched = 0;
			assert(probe("other") < 0 && !touched);
			/* A replacement may arrive during the previous session's
			 * cleanup. The old module must leave it untouched. */
			mkii_probe_state = MKII_PROBE_CLAIMED;
			assert(probe("twin") == (allowed ? -ENODEV : -EINVAL) && !touched);
			mkii_probe_state = MKII_PROBE_WARM_REFUSED;
			assert(probe("twin") == (allowed ? -ENODEV : -EINVAL) && !touched);
			mkii_probe_state = MKII_PROBE_UNUSED;
		}
	}
	return 0;
}
''')


def test_mkii_warm_refusal_during_registration():
    """Run the real admission guards and module init with synchronous PCI stubs."""
    core = csrc.source('ua_core.c')
    state = csrc.between(core, 'enum ua_mkii_probe_state {', 'bool ua_mkii_panel_test;')
    claim = csrc.extract(core, 'static bool ua_mkii_claim_cold_probe(')
    probe = csrc.extract(core, 'static int ua_probe(')
    guards = csrc.between(probe, '/* A test load', '/* tools/contribute/')
    assert probe.index('ua_detect_capabilities(ua)') < probe.index(guards) < probe.index(
        'ua_hw_stop_xport_irqs(ua);')
    init = csrc.extract(core, 'static int __init ua_init(')
    window = csrc.extract(csrc.source('ua_plugin_place.c'), 'u32 ua_plugin_dsp_window(')
    csrc.build_and_run(PREFIX + r'''
#include <errno.h>
#include <stdatomic.h>
typedef atomic_int atomic_t;
#define ATOMIC_INIT(v) (v)
#define atomic_read(p) atomic_load(p)
static int atomic_cmpxchg(atomic_t *p, int old, int next)
{
	atomic_compare_exchange_strong(p, &old, next);
	return old;
}
static const char *mkii_test_bdf = "twin", *identify_only;
static int dsp_status_check = 2;
static bool ua_kext_connect = true, mixer_fw_stage, full_shutdown, warm_dma_reset;
#define ua_strips_wanted() false
static u32 mkii_insert_render_id;
#define ua_plugin_host_enabled() false
#define ua_plugin_chain_enabled() false
#define UA_DEV_APOLLO_TWIN_MKII 0x92
#define UA_REG_FW_RELEASE 8
#define UA_DSP_WIN_BOOT 0x1a4
static struct ua_device {
	u32 device_type, public_type, num_dsps, subsystem_id, fpga_rev;
	bool fw_v2, mkii_test;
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
	int ret;
	ua->mkii_test = !!mkii_test_bdf;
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
	       (mkii_test_bdf && !identify_only ? PROBE_FORCE_SYNCHRONOUS : 0));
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
''' + init + r'''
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
	dsp_status_check = 1;
	check(3, 0x81c0b, 0x8000b, 0, 0, 0);
	dsp_status_check = 2;
	ua_kext_connect = false;
	check(3, 0x81c0b, 0x8000b, 0, 0, 0);
	ua_kext_connect = true;
	firmware++;
	check(1, 0x81c0b, 0x8000b, 0, 0, 0);
	firmware--;
	register_error = -EBUSY;
	check(0, 0, 0, -EBUSY, 0, 0);
	register_error = 0;
	identify_only = "twin";
	check(0, 0, 0, 0, 0, 0);
	identify_only = mkii_test_bdf = NULL;
	check(1, 0x81c0b, 0x8000b, 0, 0, 1);
}
''')


def test_twin_mkii_startup_errors_stop_before_connect():
    init = csrc.extract(csrc.source('ua_core.c'), 'static int ua_dsp_init_and_load(')
    guard = init.index('if (warm_only && dsp_was_dead)')
    assert guard < init.index('return -ENODEV;', guard) < init.index('if (!dsp_was_dead)')
    assert 'bool mkii = ua->device_type == UA_DEV_APOLLO_TWIN_MKII;' in init
    for call in ('ua_dsp_wait_ready', 'ua_dsp_rings_init', 'ua_boot_transport_start'):
        section = init.split('ret = ' + call + '(ua);', 1)[1]
        assert re.match(r'\s*if \(ret && mkii\)\s*(?:\{\s*ua_boot_transport_stop\(ua\);\s*)?return ret;', section)
    warm = init.split('warm boot DMA preinit failed', 1)[0]
    assert 'if (ret && mkii)' in warm.split('ua_audio_preinit_dma(ua);', 1)[1]


def test_capture_slot_activity_before_mapping():
    audio = csrc.source('ua_audio.c')
    helper = csrc.extract(audio, 'static u64 ua_capture_slot_bits(')
    body = csrc.extract(audio, 'static int ua_pcm_copy_mapped(')
    assert body.index('ua_capture_slot_bits(hw, hw_ch)') < body.index('tmp[c] = map->slot[c]')
    csrc.build_and_run(r"""
#include <assert.h>
#include <stdint.h>
typedef uint32_t u32;
typedef uint64_t u64;
#define BIT_ULL(i) (1ULL << (i))
""" + helper + r"""
int main(void)
{
    u32 hw[64] = {0};
    assert(!ua_capture_slot_bits(hw, 34));
    hw[26] = hw[27] = 1;
    hw[33] = 0x80000000;
    hw[63] = 1;
    assert(ua_capture_slot_bits(hw, 34) == (BIT_ULL(33) | (3ULL << 26)));
    hw[0] = hw[1] = 1;
    assert(ua_capture_slot_bits(hw, 2) == 3);
    assert(ua_capture_slot_bits(hw, 64) & BIT_ULL(63));
    return 0;
}
""")


def test_mkii_mixer_readback(monkeypatch, tmp_path):
    """Feed the actual proc formatter into the shared daemon's observer."""
    import pytest
    monkeypatch.syspath_prepend(str(csrc.DRIVER.parent / 'mixer-engine'))
    import panel_readback as panel
    macros = csrc.between(csrc.source('ua_apollo.h'), '#define UA_RB_PREAMP_MICLINE',
                          '#define UA_RB_HP2_VOLUME')
    formatter = csrc.extract(csrc.source('ua_audio.c'), 'static void ua_mixer_state_proc_read(')
    mocks = r'''
#define U32_MAX UINT32_MAX
typedef unsigned long long u64;
#define UA_MIXER_RB_WORDS 40
''' + csrc.extract(csrc.source('ua_apollo.h'), 'struct ua_mkii_monitor_state {') + r''';
struct ua_plugin_host { bool mkii_live_inputs; };
struct ua_device {
    struct ua_plugin_host *host;
    struct ua_mkii_monitor_state mkii_monitor;
    u32 mixer_rb_data[UA_MIXER_RB_WORDS];
    u64 mixer_rb_generation;
    bool mixer_rb_seen, mkii_test, mkii_panel_used, mkii_panel_published;
};
struct snd_info_entry { struct ua_device *private_data; };
struct snd_info_buffer { int unused; };
#define snd_iprintf(b, ...) ((void)(b), printf(__VA_ARGS__))
#define mutex_lock(p) ((void)0)
#define mutex_unlock(p) ((void)0)

#include <errno.h>
static int mask;
static int ua_mkii_input_binding(struct ua_plugin_host *h, unsigned int ch)
{
    assert(h->mkii_live_inputs && ch < 2);
    return ch ? 1 : 2;
}
static const char *ua_mkii_input_mode(struct ua_plugin_host *h, unsigned int ch)
{
    assert(h->mkii_live_inputs && ch < 2);
    return ch ? "mon" : "rec";
}
static int ua_strips_mkii_monitor(struct ua_device *ua) { (void)ua; return mask; }
static u32 ua_mkii_hp_ceiling(struct ua_device *ua) { return ua->mkii_monitor.hp_ceiling; }
static bool ua_mkii_line_ceilings(struct ua_device *ua, u32 limits[2])
{
    assert(ua->mkii_test);
    limits[0] = limits[1] = 0;
    return mask != 2;
}
static bool mkii_capture_once, ua_mkii_duplex, ua_mkii_panel_test;
static bool desktop;
static bool ua_mkii_desktop(void) { return desktop; }
static bool ua_mkii_relay_profile(void) { return desktop; }
static bool ua_mkii_phantom_profile(void) { return false; }
'''
    main = r'''
int main(void)
{
    struct ua_device dev = { .mixer_rb_seen = true, .mixer_rb_generation = 37,
        .mixer_rb_data = { [0] = 1 | BIT(9), [2] = 43 | BIT(31) | BIT(16),
                           [3] = 30 | (31 << 6), [6] = 0xc0000040, [9] = 0x03451234 } };
    struct snd_info_entry entry = { &dev };
    ua_mkii_duplex = true;
    ua_mixer_state_proc_read(&entry, NULL);
    dev.mkii_test = true;
    struct ua_plugin_host host = {};
    dev.host = &host;
    int cases[] = {0, 1, 2, 3, -EINPROGRESS, -ENODATA, 4};
    for (unsigned int i = 0; i < ARRAY_SIZE(cases); i++) {
        puts("---");
        dev.mkii_monitor = (struct ua_mkii_monitor_state) {
            .runtime_started = i > 0, .attempted = 4, .published = 4, .verified = 3,
            .busy = i == 1, .invalid = i > 1,
            .changed = 35, .unmuted_at_zero = i == 1, .hp_ceiling = i == 1 ? 12 : 0,
            .sample_ns = 47000000000ULL,
        };
        mask = cases[i];
        desktop = i == 2;
        host.mkii_live_inputs = desktop;
        ua_mixer_state_proc_read(&entry, NULL);
    }
}
'''
    gain = csrc.extract(csrc.source('ua_apollo.h'), 'static inline int ua_preamp_gain_db_from_code(')
    other, twin, *changes = csrc.build_and_run('\n'.join([PREFIX, macros, mocks, gain, formatter, main])).split('---\n')
    assert 'monitor raw' not in other and 'readback generation' not in other
    assert 'controls attempted' not in other + twin
    assert 'panel changed generation' not in other + twin
    assert 'monitor unmuted_at_zero' not in other + twin
    assert 'panel changed generation 35\nmonitor unmuted_at_zero 1\n' in changes[0]
    assert 'panel changed generation 35\nmonitor unmuted_at_zero 0\n' in changes[1]
    assert 'panel sample_ns' not in other + twin + changes[0]
    assert 'relay_' not in other + twin + changes[0]
    assert 'input_fx' not in other + twin + changes[0]
    assert 'input_fx 1 rec\ninput_fx 2 mon\n' in changes[1]
    assert 'input_fx_source 1 line\ninput_fx_source 2 mic\n' in changes[1]
    assert 'input_fx_live_edit 1\n' in changes[1] and 'input_fx_live_edit' not in other
    assert panel.decode(changes[1])[1]['relay_parked_pair'] is True
    assert 'panel sample_ns 47000000000 words 00000201 8001002b 000007de c0000040\n' in changes[1]
    assert 'synch_in 2' not in other + twin + changes[0]
    assert 'synch_in 2 meter 0345\n' in changes[1]
    assert 'monitor hp_ceiling 12\n' in changes[0]
    assert 'monitor hp_ceiling 0\n' in changes[1]
    assert 'monitor line_ceiling 0 0\n' in changes[0]
    assert 'monitor line_ceiling' not in other + twin + changes[1]
    assert 'controls attempted 4 published 4 verified 3 busy 1 invalid 0\n' in changes[0]
    assert 'controls attempted 4 published 4 verified 3 busy 0 invalid 1\n' in changes[1]
    assert [panel.decode(x)[1]['direct_monitor'] for x in changes] == [
        'input1', 'input2', 'on', 'changing', 'unknown', 'unknown']
    generation, state, lanes = panel.decode(twin)
    assert state['direct_monitor'] == 'off' and 'direct monitor' not in other
    for replacement, expected in [('direct monitor on', 'on'), ('', 'unknown'),
                                  ('direct monitor off\ndirect monitor on', 'unknown')]:
        assert panel.decode(twin.replace('direct monitor off', replacement))[1]['direct_monitor'] == expected
    assert generation == 37 and lanes == (0, 0)
    assert state['monitor_level_raw'] == 43 and state['monitor_mute']
    assert state['monitor_dim'] and not state['monitor_mono']
    assert state['preamp_0_micline'] and not state['preamp_0_48v'] and state['preamp_0_gain'] == 39
    assert not state['preamp_1_micline'] and state['preamp_1_48v'] and state['preamp_1_gain'] == 40
    legacy = re.sub(r'^monitor raw .*\n', '', twin, flags=re.MULTILINE)
    for invalid in [legacy, twin + twin, twin.replace('mute 1', 'mute 9'), 'no mixer readback yet']:
        with pytest.raises(ValueError):
            panel.decode(invalid)

    # A repeated snapshot must never establish a live connection.
    monkeypatch.setattr(panel, 'PARAMETER', tmp_path / 'bdf')
    panel.PARAMETER.write_text('0000:01:00.0')
    monkeypatch.setattr(panel, 'ASOUND', tmp_path)
    monkeypatch.setattr(panel.Panel, 'binding', lambda self: (1, 2))
    source = panel.Panel(0)
    source.path.parent.mkdir()
    source.path.write_text(twin)
    assert source.poll() is None
    source.last -= 2
    with pytest.raises(ValueError, match='stalled'):
        source.poll()


def test_mkii_inventory_admin_fd_and_ioctl_allowlist():
    core = csrc.source('ua_core.c')
    event = csrc.extract(csrc.source('ua_event.c'), 'int ua_event_open(')
    dispatch = csrc.extract(core, 'static long ua_ioctl_dispatch(')
    probe = csrc.extract(core, 'static int ua_probe(')
    assert 'else if (!mkii_inventory &&' in probe.split('dev_attr_mkii_strips_start')[0]
    gate = csrc.between(dispatch, 'if (ua_mkii_panel_test', 'if (ua_ioctl_touches_dsp_pools')
    opening = csrc.between(event, 'if (ua->mkii_test', 'uf = kzalloc')
    csrc.build_and_run(PREFIX + r'''
#include <errno.h>
static bool mkii_inventory, admin, ua_mkii_panel_test, mkii_monitor_test, mkii_controls;
static bool mkii_desktop_insert;
#define capable(cap) admin
static u32 mkii_insert_render_id;
enum { UA_IOCTL_GET_VERSION = 4, UA_IOCTL_GET_PLUGIN_CAPS = 7,
       UA_IOCTL_BOARD_QUERY = 144, UA_IOCTL_PLUGIN_INSTANCE = 148 };
struct host { u32 mkii_insert_id; };
struct ua_device { bool mkii_test; struct host *host; };
''' + csrc.extract(core, 'bool ua_mkii_inventory(') + r'''
static int open_gate(struct ua_device *ua)
{
''' + opening + r'''
	return 0;
}
static int command_gate(struct ua_device *ua, unsigned int cmd)
{
''' + gate + r'''
	return 0;
}
int main(void)
{
	struct host host = {0};
	struct ua_device u = {true, &host};
	assert(open_gate(&u) == -EBUSY);
	admin = true;
	assert(open_gate(&u) == -EBUSY && command_gate(&u, 144) == -EPERM);
	mkii_inventory = true;
	assert(!open_gate(&u));
	for (int i = 0; i < 256; i++)
		assert(command_gate(&u, i) == ((i == 4 || i == 7 || i == 144) ? 0 : -EPERM));
	assert(command_gate(&u, 144 | 0x10000) == -EPERM);
	mkii_controls = true;
	assert(command_gate(&u, 144) == -EPERM);
	mkii_controls = false;
	admin = false;
	assert(open_gate(&u) == -EPERM && command_gate(&u, 144) == -EPERM);
	mkii_inventory = false;
	mkii_insert_render_id = host.mkii_insert_id = 2067;
	assert(open_gate(&u) == -EPERM);
	admin = true;
	assert(!open_gate(&u));
	for (int i = 0; i < 256; i++)
		assert(command_gate(&u, i) == ((i == 4 || i == 7 || i == 144 || i == 148) ? 0 : -EPERM));
	mkii_controls = mkii_desktop_insert = true;
	mkii_insert_render_id = host.mkii_insert_id = 2054;
	for (int i = 0; i < 256; i++) {
		admin = true;
		assert(command_gate(&u, i) == ((i == 4 || i == 7 || i == 144 || i == 148) ? 0 : -EPERM));
		admin = false;
		assert(command_gate(&u, i) == -EPERM);
	}
	mkii_controls = mkii_desktop_insert = false;
	u.mkii_test = false;
	assert(!open_gate(&u) && !command_gate(&u, 0));
	return 0;
}
''')
