# SPDX-License-Identifier: GPL-2.0-only
"""Cold boot DMA admission and the subsequent mapped PCM transport."""
import csrc
from test_twin_mkii_duplex import PREFIX


def definitions():
    prefixes = ('UA_REG_AX_', 'UA_AX_CTRL_', 'UA_DMA_', 'UA_REG_DMA_CTRL',
                'UA_REG_PLAY_DMA_BASE', 'UA_REG_REC_DMA_BASE', 'UA_PCIE_PAGE_SIZE',
                'UA_REG_TRANSPORT', 'UA_REG_FPGA_REV', 'UA_IRQ_CLEAR_ALL',
                'UA_IRQ_VEC_', 'UA_REG_IRQ_STATUS', 'UA_REG_EXT_IRQ_STATUS',
                'UA_REG_FW_VERSION', 'UA_REG_NOTIF_', 'UA_NOTIF_BANK_', 'UA_RATE_', 'UA_AX_DIAG_FLAGS')
    return '\n'.join(line for line in csrc.source('ua_apollo.h').splitlines()
                     if line.startswith('#define ') and line.split()[1].startswith(prefixes))


def test_mkii_dma_stop_enable_and_unwind():
    """Run the actual probe gates and cold DMA branch with MMIO faults."""
    core = csrc.source('ua_core.c')
    audio = csrc.source('ua_audio.c')
    probe = csrc.extract(core, 'static int ua_probe(')
    master = csrc.between(probe, 'ret = ua_hw_stop_xport_irqs(ua);', 'ua_dsp_cache_firmware(')
    init = csrc.between(probe, 'ret = ua_dsp_init_and_load(', 'ret = ua_audio_init(')
    unwind = probe[probe.index('err_dsp:'):]
    load = csrc.extract(core, 'static int ua_dsp_init_and_load(')
    reset = csrc.between(load, 'ret = ua_program_registers(ua);', 'ua->fw_loaded = false;')
    cold = load[load.index('ret = ua_dsp_rings_init(ua);'):]
    rings = csrc.between(cold, 'ret = ua_dsp_rings_init(ua);', 'if (dsp_was_dead)')
    setup = csrc.between(cold, 'ret = resume ? ua_audio_reprogram_dma(ua)', 'if (mixer_fw_stage')
    stop = csrc.extract(cold[cold.rindex('if (ua_uses_audio_extension('):], 'if (ua_uses_audio_extension(')
    funcs = [csrc.extract(core, sig) for sig in (
        'static int ua_hw_stop_xport_irqs(', 'static int ua_dma_reset_pulse(',
        'int ua_reset_dma(', 'static int ua_program_registers(')]
    funcs.append(csrc.extract(csrc.source('ua_dsp.c'), 'u32 ua_dsp_dma_ctrl_clean('))
    funcs += [csrc.extract(audio, sig) for sig in (
        'static int ua_audio_program_sg(', 'int ua_audio_preinit_dma(',
        'int ua_audio_reprogram_dma(', 'int ua_boot_transport_stop(')]
    csrc.build_and_run(PREFIX + definitions() + r'''
#include <errno.h>
typedef uint64_t dma_addr_t;
#define U32_MAX UINT32_MAX
#define dev_warn(...) ((void)0)
#define PAGE_SIZE UA_PCIE_PAGE_SIZE
#define lower_32_bits(v) ((u32)(v))
#define upper_32_bits(v) ((u32)((v) >> 32))
#define dev_info(...) ((void)0)
#define dev_dbg(...) ((void)0)
#define dev_err(...) ((void)0)
struct ua_audio {
    bool transport_running, connected, play_buf;
    unsigned int play_channels, clock_source;
    struct { dma_addr_t dmas[UA_DMA_SG_ENTRIES]; } play_ring, rec_ring;
};
struct ua_device {
    struct ua_audio audio;
    bool mkii_duplex, fw_v2;
    unsigned int num_dsps;
    u32 dma_ctrl_cache, fpga_rev;
};
static bool dma_per_dsp, warm_transport0, reprogram;
static unsigned int stops, sg, enables, pulses;
static u32 reset_source = 7, reset_flush = 1;
static u32 ax[4], dma[2];
static char events[256];
#define note(s) strcat(events, s " ")
#define ua_irq_mask_all(u,clear) note("mask")
#define ua_dsp_rings_neutralize(u) (note("neutral"), 0)
#define pci_set_master(p) note("master")
#define ua_irq64(u) true
#define ua_check_dsps(u,final) note("check")
#define ua_dsp_rings_init(u) (note("init"), 0)
#define ua_get_model_channels(u) ((u)->audio.play_channels = 3)
#define ua_audio_alloc_dma(u) ((u)->audio.play_buf = true, 0)
#define ua_enable_vector(u,v,c) note("vector")
#define ua_uses_audio_extension(type) true
#define ua_boot_transport_start(u) (note("START"), 0)
#define ua_dsp_rings_reprogram(u) (note("rings"), 0)
/* test_probe_unwind.py exercises the actual drain and buffer frees. */
#define ua_probe_unwind_dsp(u,audio) do { assert(!(audio)); note("unwind"); } while (0)
#define free_irq(...) note("irq")
#define pci_free_irq_vectors(p) note("vectors")
#define put_device(d) note("put")

static u32 ua_read(struct ua_device *ua, u32 reg)
{
    if (reg == UA_REG_FPGA_REV)
        return ua->fpga_rev;
    if (reg == UA_REG_AX_CONTROL)
        return ax[stops];
    if (reg == UA_REG_DMA_CTRL && stops == 1) {
        note("reset-read");
        return pulses ? reset_flush : reset_source;
    }
    assert(reg == UA_REG_DMA_CTRL && sg == UA_DMA_SG_ENTRIES * 4);
    note("read");
    return dma[enables];
}

static void ua_write(struct ua_device *ua, u32 reg, u32 value)
{
    (void)ua;
    if (reg == UA_REG_TRANSPORT) {
        assert(!value);
        note("transport");
    } else if (reg == UA_REG_DMA_CTRL && stops == 1) {
        assert(pulses < 2 && value == (pulses ? 1 : (1 | UA_DMA_RESET_V2_MASK)));
        pulses++;
        note("pulse");
    } else if (reg == UA_REG_IRQ_STATUS || reg == UA_REG_EXT_IRQ_STATUS) {
        assert(value == UA_IRQ_CLEAR_ALL);
        note("clear");
    } else if (reg == UA_REG_AX_CONTROL) {
        assert(!value && ++stops < ARRAY_SIZE(ax));
        note("stop");
    } else if (reg == UA_REG_DMA_CTRL) {
        assert(!enables++ && value == 7);
        note("enable");
    } else {
        assert(stops == 2 && reg >= UA_REG_PLAY_DMA_BASE &&
               reg < UA_REG_REC_DMA_BASE + UA_DMA_SG_ENTRIES * 8);
        if (!sg++)
            note("sg");
    }
}
''' + '\n'.join(funcs) + r'''
static int cold_dma(struct ua_device *ua, bool resume)
{
    int ret;
''' + reset + rings + setup + stop + r'''
    return 0;
}

#define ua_dsp_init_and_load(u,...) cold_dma(u, reprogram)
static int probe(struct ua_device *ua)
{
    int ret;
''' + master + init + r'''
    note("audio");
    return 0;
''' + unwind + r'''

#define MASTER "stop mask neutral master "
#define SOURCE MASTER "transport reset-read "
#define FLUSH SOURCE "pulse pulse reset-read "
#define INIT FLUSH "clear clear check init "
#define SG INIT "stop sg read "
#define ENABLE SG "enable read "
#define START ENABLE "vector START rings stop "
#define UNWIND "unwind irq vectors put "
static void check(bool duo, int err, const char *expected)
{
    struct ua_device ua = { .fw_v2 = true, .num_dsps = 2, .mkii_duplex = duo,
                            .audio.play_buf = reprogram, .fpga_rev = 0x9c0c852b,
                            .dma_ctrl_cache = 0xabc };
    events[0] = 0;
    stops = enables = sg = pulses = 0;
    assert(probe(&ua) == err);
    assert(!strcmp(events, expected));
    assert(ua.dma_ctrl_cache == (strstr(expected, "init ") ? 1 : 0xabc));
}

int main(void)
{
    const u32 bad_source[] = {BIT(17), UINT32_MAX};
    const u32 bad_flush[] = {0, 3, 7, 1 | UA_DMA_RESET_V2_MASK, UINT32_MAX};
    const u32 bad_ax[] = {1, 15, UINT32_MAX};
    const u32 bad_dma[] = {0, 1, 3, 5, 15, 7 | UA_DMA_RESET_V2_MASK, UINT32_MAX};
    for (int resume = 0; resume <= 1; resume++) {
        reprogram = resume;
        dma_per_dsp = true;
        dma[0] = dma[1] = 7;
        for (unsigned int i = 0; i < ARRAY_SIZE(bad_source); i++) {
            reset_source = bad_source[i];
            check(true, -EIO, SOURCE UNWIND);
        }
        reset_source = 7;
        for (unsigned int i = 0; i < ARRAY_SIZE(bad_flush); i++) {
            reset_flush = bad_flush[i];
            check(true, -EIO, FLUSH UNWIND);
        }
        check(false, 0, START "audio "); /* ordinary profile ignores the flush */
        reset_flush = 1;
        check(true, 0, START "audio ");
        for (unsigned int i = 0; i < ARRAY_SIZE(bad_ax); i++) {
            ax[1] = bad_ax[i];
            check(true, -EIO, "stop put ");
            ax[1] = 0;
            ax[2] = bad_ax[i];
            check(true, -EIO, INIT "stop " UNWIND);
            ax[2] = 0;
            ax[3] = bad_ax[i];
            check(true, -EIO, START UNWIND);
            ax[3] = 0;
        }
        for (unsigned int i = 0; i < ARRAY_SIZE(bad_dma); i++) {
            dma[0] = bad_dma[i];
            check(true, -EIO, SG UNWIND);
            dma[0] = 7;
            dma[1] = bad_dma[i];
            check(true, -EIO, ENABLE UNWIND);
            dma[1] = 7;
        }
        dma_per_dsp = false; /* clean mask would enable extra engines */
        check(true, -EIO, SG UNWIND);
        dma_per_dsp = true;
        ax[1] = ax[2] = ax[3] = dma[1] = UINT32_MAX;
        dma[0] = 1; /* ordinary profile restores the engine enables */
        check(false, 0, START "audio ");
        ax[1] = ax[2] = ax[3] = 0;
    }
}
''', extra=('-Wno-unused-label',))


def transport_callbacks(audio):
    return [csrc.extract(audio, sig) for sig in (
        'static unsigned int ua_rate_idx_band(', 'static u32 ua_frame_cfg_for_rate(',
        'static bool ua_mkii_ax_matches(', 'static int ua_mkii_abort_arm(',
        'static bool ua_mkii_check_transport(', 'bool ua_mkii_transport_ready(',
        'static bool ua_mkii_pcm_ready(', 'static void ua_audio_check_ax_faults(',
        'static int ua_audio_prepare_transport(', 'static int ua_audio_start_transport(')]


AX_FIXTURE = r'''
#define ua_mkii_present(u) true
#define ua_strips_live(u) true
#define ua_strips_mkii_monitor(u) 0
#define ua_mkii_link_failure(u) NULL
#define ua_dsp_dma_ctrl_clean(u,v) (v)
#define ua_enable_vector(u,v,c) assert((v) == UA_IRQ_VEC_END_BUFFER && (c))
#define ua_vector_to_hwbit(v) 62
#define dev_err_ratelimited dev_dbg
#define ua_irq64(u) true
#define ua_pirq_trace_start(u) assert(false)
static bool ax_control_ext, frame_cfg_win;
static int frame_ctr_gate;

static const struct { u32 reg, value; } pcm[] = {
    {UA_REG_AX_BUF_SIZE, 8191}, {UA_REG_AX_DMA_BLKSZ, 367},
    {UA_REG_AX_SAMPLE_POS, 0}, {UA_REG_AX_SAMPLE_POS, 0}, {UA_REG_AX_CONTROL, 0},
    {UA_REG_AX_FRAME_CFG, 8}, {UA_REG_AX_PLAY_CH, 46}, {UA_REG_AX_REC_CH, 34},
    {UA_REG_AX_CONTROL, 1}, {UA_REG_AX_CONTROL, 15},
};
'''


def test_mkii_mapped_pcm_transport():
    """Commit the firmware map at connect, then open and prepare on that map."""
    from test_period_timer_lifetime import PREFIX as timer

    audio = csrc.source('ua_audio.c')
    connect = csrc.extract(audio, 'static int ua_audio_connect(')
    assert (connect.index('post_handshake:') < connect.index('ua_io_map_connected(ua);') <
            connect.index('audio->connected = true;'))
    header = csrc.source('ua_apollo.h')
    models = csrc.between(header, '#define UA_RATE_BAND_LOMID', '#define UA_PERIOD_PATH_HRTIMER')
    macros = ('UA_DEV_', 'UA_MAX_CHANNELS', 'UA_MAX_PREAMP_CH', 'UA_DEFAULT_', 'UA_SAMPLE_BYTES',
              'UA_MAX_BUF_FRAMES', 'UA_IO_DESC_', 'UA_REG_IN_NAMES_BASE', 'UA_REG_OUT_NAMES_BASE',
              'UA_RB_', 'UA_CHAN_TYPE_ADAT', 'UA_IO_MAP_HDR_WORDS')
    defines = '\n'.join(line for src in (header, audio, csrc.source('ua_ioctl.h'))
                        for line in src.replace('\\\n', '').splitlines()
                        if line.startswith('#define ') and line.split()[1].startswith(macros))
    funcs = [csrc.between(audio, 'struct ua_legacy_dma {', 'static void ua_dma_ring_free('),
             csrc.between(audio, 'static unsigned int ua_io_desc_hdr_count(', 'static void ua_io_desc_log('),
             csrc.between(audio, 'static bool ua_io_desc_read_locked(', 'static bool toslink_in_bit;'),
             csrc.between(audio, 'static bool ua_route_hidden_at_rate(', 'static void ua_io_map_log(')]
    funcs += [csrc.extract(audio, sig) for sig in (
        'static void ua_io_map_commit(', 'static void ua_io_map_update_into(',
        'static void ua_io_map_update_locked(', 'static void ua_io_map_connected(',
        'static unsigned int ua_io_map_open_channels(', 'static void ua_io_map_prepare(',
        'static bool ua_mkii_map_matches(', 'static bool ua_mkii_cached_layout(',
        'static bool ua_mkii_inputs_ready(', 'bool ua_mkii_cached_ready(', 'bool ua_mkii_admission_ready(')]
    funcs += transport_callbacks(audio)
    funcs += [csrc.extract(audio, sig) for sig in (
        'bool ua_mkii_running_transport(', 'static void ua_audio_poll_transport(',
        'static void ua_mkii_stop_playback(', 'static int ua_pcm_trigger(')]
    fields = """
    const struct ua_model_desc *model;
    struct ua_chan_map chan_map[2];
    struct ua_io_desc io_desc[2];
    struct { int digital_mode; } monitor;
    u32 io_desc_bad_hdr[2][UA_IO_DESC_HDR_WORDS], io_map_mode[2], io_map_rate;
    unsigned int num_preamps, num_hiz, dig_in_mode;
    int io_lock, dma_sem;
    void *play_buf, *mkii_shadow;
    bool io_ready, io_layout_stale, io_desc_bad[2], clock_lock_valid, clock_locked, dsp_service_running;
    u32 sample_rate, last_rate_info;
    unsigned int play_channels, rec_channels, buf_frame_size, rate_index;
    u32 ax_fault_latch, ax_fault_count[2], ax_fault_status, ax_fault_last_ctrl;
    u32 timer_frames, timer_cfg, frame_cfg_last, timer_start_info;
    u32 frame_ctr_first[3], frame_ctr_final[3], frame_ctr_ms[3], frame_ctr_seen[3];
    bool io_map_active, connected, transport_running, timer_last_valid, irq_dead;
    u64 stall_samples, stall_max_ns, stall_hist[5];
    struct { int phase_sum, phase_n, phase_max, phase_win_sum, phase_win_n; } pstats;
    """
    timer = timer.replace('PCM_FIELDS', fields).replace('int lock;', '''
        int lock;
        bool mixer_rb_seen, aceface_done;
        enum ua_mkii_clock mkii_clock;
        u64 mkii_panel_sample_ns;
        u32 mixer_rb_data[40];
        bool mkii_prepared, fw_v2;
        u32 irq_mask_hi, irq_mask_lo, fpga_rev;
    ''')
    prefix = '\n'.join((PREFIX, definitions(), defines, models, csrc.source('ua_models_gen.h')))
    prefix += csrc.extract(header, 'enum ua_mkii_clock {') + ';\n'
    csrc.build_and_run(prefix + r'''
#include <stdlib.h>
#define PCM_FIXTURE 1
typedef uint64_t u64;
#define U32_MAX UINT32_MAX
''' + timer + r'''
#define dev_dbg(d,...) do { if (0) printf(__VA_ARGS__); } while (0)
#define dev_err(...) ((void)0)
#define dev_info_ratelimited(...) ((void)0)
#define dev_warn_ratelimited(...) ((void)0)
#define udelay(...) ((void)0)
#define usleep_range(...) ((void)0)
#define msleep(...) ((void)0)
#define BUILD_BUG_ON(x) _Static_assert(!(x), #x)
#define DIV_ROUND_UP(n,d) (((n)+(d)-1)/(d))
#define min_t(t,a,b) ((t)(a) < (t)(b) ? (t)(a) : (t)(b))
#define max(a,b) ((a) > (b) ? (a) : (b))
#define rounddown_pow_of_two(x) (1u << (31 - __builtin_clz(x)))
#define kzalloc(sz,gfp) calloc(1,sz)
#define kfree free
#define mutex_lock(p) assert(++*(p) == 1)
#define mutex_unlock(p) assert(--*(p) == 0)
#define lockdep_assert_held(p) assert(*(p))
#define down_write mutex_lock
#define up_write mutex_unlock
#define ua_io_map_force_reprepare(u) assert(false)
#define ua_io_desc_log(u,d,why) ((void)(why))
#define ua_io_map_log(u,why,l) assert(!strcmp(why, "connect"))
#define ua_event_post(...) ((void)0)
#define ua_dma_ring_sync(...) ((void)0)
#define dev_info(...) ((void)0)
#define NSEC_PER_MSEC 1000000ULL
#define ktime_get_boottime_ns() 0
static int io_map = -1, play_ch = -1, rec_ch = -1;
#define ua_audio_set_timer(u,f) assert(false)
#define ua_disable_vector(u,v) assert(false)
#define ktime_get_ns() 1
#define ua_err_count(...) ((void)0)
#define ua_audio_stall_qos(u,on) assert(on)
''' + AX_FIXTURE + r'''
static unsigned int writes, guards, disarms, flushes;
/* Synthetic descriptor headers followed by two channel IDs per word.
 * Unused slots omitted. The generated model supplies the ALSA routes. */
static u32 regs[0xc400 / 4] = {
    [UA_REG_IN_NAMES_BASE/4] = 1, 0x46, 0, 34, 0, 0, 0x00020001,
    [UA_REG_IN_NAMES_BASE/4 + 6 + 8] = 0x05020501, 0x07020701, 0x07040703,
    [UA_REG_IN_NAMES_BASE/4 + 6 + 13] = 0x09020901, 0x02020201, 0x02040203, 0x0b020b01,
    [UA_REG_OUT_NAMES_BASE/4] = 1, 0x46, 0, 0, 46, 0, 0x09020901,
    [UA_REG_OUT_NAMES_BASE/4 + 6 + 10] = 0x07020701, 0x07040703,
    [UA_REG_OUT_NAMES_BASE/4 + 6 + 14] = 0x0a020a01, 0x0a040a03,
};
static u32 arm_ack, start_ack;
static bool ack_pending;
static u32 ua_read(struct ua_device *ua, u32 reg)
{
    assert(!ua->shutdown && reg / 4 < ARRAY_SIZE(regs));
    if (reg == UA_REG_FPGA_REV)
        guards++;
    if (reg == UA_REG_AX_CONTROL && ack_pending) {
        /* Fail only the immediate read. The START write reached the device. */
        ack_pending = false;
        return regs[reg / 4] == 1 ? arm_ack : start_ack;
    }
    if (reg == UA_REG_AX_CONTROL && disarms)
        flushes++;
    return regs[reg / 4];
}
static void ua_write(struct ua_device *ua, u32 reg, u32 value)
{
    if (guards) {
        assert(regs[UA_REG_FPGA_REV / 4] == ua->fpga_rev && reg == UA_REG_AX_CONTROL);
        assert(!value && !disarms);
        disarms++;
        regs[reg / 4] = 0;
        return;
    }
    assert(ua->audio.io_map_active && writes < ARRAY_SIZE(pcm));
    assert(reg == pcm[writes].reg && value == pcm[writes].value);
    writes++;
    if (reg == UA_REG_AX_CONTROL && value)
        ack_pending = true;
    regs[reg / 4] = value;
}
''' + '\n'.join(funcs) + r'''
static void check(u32 arm, u32 start, bool present, int failure, u32 poll)
{
    struct ua_device ua = { .fw_v2 = true, .mkii_duplex = true, .fpga_rev = 0x9c0c852b,
        .device_type = UA_DEV_APOLLO_TWIN_MKII, .mixer_rb_seen = true, .aceface_done = true,
        .audio = { .sample_rate = 48000, .rate_index = UA_RATE_48000, .last_rate_info = 0x201,
                   .clock_lock_valid = true, .clock_locked = true } };
    struct ua_audio *a = &ua.audio;
    unsigned int frames;
    writes = guards = disarms = flushes = 0;
    regs[UA_REG_AX_CONTROL / 4] = 0;
    regs[UA_REG_DMA_CTRL / 4] = 7;
    ua_get_model_channels(&ua);
    assert(a->model && !a->io_map_active && a->play_channels == 3 && a->rec_channels == 2);
    a->dig_in_mode = a->model->default_in_mode;
    a->io_ready = true;
    mutex_lock(&ua.lock);
    ua_io_map_connected(&ua);
    assert(a->io_map_active && a->play_channels == 46 && a->rec_channels == 34 && !writes);
    a->connected = a->dsp_service_running = true;
    mutex_unlock(&ua.lock);
    assert(ua_io_map_open_channels(&ua, UA_DIR_PLAY, &frames) == 10 && frames == 8192);
    assert(ua_io_map_open_channels(&ua, UA_DIR_REC, &frames) == 16 && frames == 8192);
    mutex_lock(&ua.lock);
    assert(ua_mkii_pcm_ready(&ua));
    ua.mkii_prepared = true;
    arm_ack = arm;
    start_ack = start;
    regs[UA_REG_FPGA_REV / 4] = present ? ua.fpga_rev : U32_MAX;
    regs[UA_REG_AX_FRAME_CTR / 4] = 8;
    regs[UA_REG_DMA_CTRL / 4] = UINT32_MAX;
    assert(ua_audio_prepare_transport(&ua, 0) == -EIO && !writes);
    regs[UA_REG_DMA_CTRL / 4] = 7;
    int ret = ua_audio_prepare_transport(&ua, 0);
    assert(!ack_pending && writes == ARRAY_SIZE(pcm) - 1);
    assert(ret == ((arm & (BIT(7) | BIT(8))) ? -EIO : 0));
    if (!ret) {
        /* Armed but not started. The service poll must skip AX_CONTROL. */
        ua_audio_poll_transport(&ua);
        assert(!ua.mkii_pcm_failed && !a->stall_samples);
        ret = ua_audio_start_transport(&ua);
        assert(!ack_pending && writes == ARRAY_SIZE(pcm));
    }
    assert(ret == failure);
    mutex_unlock(&ua.lock);
    if (failure) {
        assert(guards == 1 && disarms == present && flushes == present);
        assert(!ua.audio.transport_running && ua.audio.connected);
        assert(regs[UA_REG_AX_CONTROL / 4] == (present ? 0 : 15));
        return;
    }
    assert(!guards && ua.audio.transport_running && !ua.mkii_pcm_failed);
    /* A healthy poll cannot clear a fault before ALSA publishes playback. */
    regs[UA_REG_AX_CONTROL / 4] = poll;
    ua_audio_poll_transport(&ua);
    regs[UA_REG_AX_CONTROL / 4] = 15;
    ua_audio_poll_transport(&ua);
    bool failed = poll != 15 && poll != (15 | BIT(5));
    assert(ua.mkii_pcm_failed == failed && ua.audio.stall_samples == 2);
    struct snd_pcm_status st = {0};
    struct snd_pcm_runtime rt = { .buffer_size = 8192, .status = &st };
    struct snd_pcm_substream play = { &ua, SNDRV_PCM_STREAM_PLAYBACK, &rt };
    pthread_mutex_init(&ua.audio.timer_lock, NULL);
    assert(ua_pcm_trigger(&play, SNDRV_PCM_TRIGGER_START) == (failed ? -EPIPE : 0));
    assert(ua.audio.mkii_play_work.pending == !failed && ua.audio.period_timer_running == !failed);
    pthread_mutex_destroy(&ua.audio.timer_lock);
}
int main(void)
{
    atomic_store(&permit, 1);
    check(1, U32_MAX, true, -EIO, 0);
    check(1, U32_MAX, false, -ENODEV, 0);
    check(1, 0, true, -EIO, 0);
    check(1, 0x20f, true, -EIO, 0);
    for (unsigned int bit = 7; bit <= 8; bit++) {
        check(1 | BIT(bit), 15, true, -EIO, 0);
        check(1, 15 | BIT(bit), true, -EIO, 0);
        check(1, 15, true, 0, 15 | BIT(bit));
    }
    check(1, 15, true, 0, U32_MAX);
    for (unsigned int bit = 0; bit < 4; bit++)
        check(1, 15, true, 0, 15 & ~BIT(bit));
    check(1, 15, true, 0, 0x20f);
    check(1, 15, true, 0, 15);
    check(1 | BIT(5), 15 | BIT(5), true, 0, 15 | BIT(5));

    struct ua_device other = { .audio.transport_running = true };
    regs[UA_REG_AX_CONTROL / 4] = 0x20f;
    ua_audio_poll_transport(&other);
    assert(!other.mkii_pcm_failed && other.audio.stall_samples == 1);
    other.mkii_duplex = true;
    other.audio.transport_running = false;
    regs[UA_REG_AX_CONTROL / 4] = 0;
    ua_audio_poll_transport(&other);
    assert(!other.mkii_pcm_failed && other.audio.stall_samples == 1);
}
''', threads=True)
