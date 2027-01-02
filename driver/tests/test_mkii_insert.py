# SPDX-License-Identifier: GPL-2.0-only
"""Isolated mono host exercise using synthetic rows, licenses and DSP replies."""
import csrc
import test_input_strips as strips
import test_plugin_swap as swap


def pcm_gates():
    """Run strip start and PCM callbacks on the same simulated DUO as the insert."""
    hdr, core, audio, panel = (csrc.source('ua_' + name) for name in
                              ('apollo.h', 'core.c', 'audio.c', 'mkii_panel.h'))
    macros = '\n'.join(line for line in hdr.replace('\\\n', '').splitlines()
                       if line.startswith('#define UA_RB_'))
    return r'''
#undef ua_mkii_layout_ready
#undef ua_mkii_monitor_failure
#define SNDRV_PCM_STREAM_PLAYBACK 0
#define SNDRV_PCM_STREAM_CAPTURE 1
#define SNDRV_PCM_RATE_48000 128
#define mkii_capture_once false
#define capable(...) true
#define ua_mkii_desktop() host.mkii_desktop_insert
static bool fresh = true;
#define ua_mkii_monitor_fresh(u) fresh
#define ua_mkii_link_failure(u,c) (insert_link ? NULL : "link")
#define UA_AX_CTRL_START 15
#define UA_AX_CTRL_EXT_MODE 512
#define ua_read(u,r) ((r) ? 7 : ax_control)
static struct ua_device *dev_get_drvdata(struct device *d) { return &dev; }
#define snd_pcm_substream_chip(s) ((s)->ua)
#define snd_pcm_hw_constraint_minmax(...) ((void)0)
#define snd_pcm_hw_constraint_msbits(...) 0
#define snd_pcm_hw_rule_add(...) ((void)0)
#define ua_io_map_open_channels(u,d,f) (*(f)=(u)->audio.buf_frame_size,(u)->audio.chan_map[d].channels)
#define ua_audio_stop_transport(u) ((u)->audio.transport_running = false)
enum { UA_MKII_CLOCK_NEW, UA_MKII_CLOCK_VERIFIED };
struct device_attribute;
static struct hw { unsigned rates, rate_min, rate_max, channels_min, channels_max; } ua_pcm_hw;
struct snd_pcm_runtime { struct hw hw; };
struct snd_pcm_substream { struct ua_device *ua; unsigned stream; struct snd_pcm_runtime *runtime; };
''' + macros + '\n' + '\n'.join(csrc.extract(src, sig + '(') for src, sig in (
        (hdr, 'static inline int ua_preamp_gain_db_from_code'),
        (panel, 'static bool ua_mkii_panel_words_valid'),
        (panel, 'static bool ua_mkii_parked'),
        (panel, 'static bool ua_mkii_line_parked'),
        (core, 'bool ua_mkii_virtual_panel_ready'),
        (core, 'static ssize_t mkii_strips_start_store'),
        (audio, 'static bool ua_mkii_virtual_map'),
        (audio, 'bool ua_mkii_layout_ready'),
        (audio, 'static const char *ua_mkii_io_failure'),
        (audio, 'const char *ua_mkii_monitor_failure'),
        (audio, 'static bool ua_mkii_pcm_ready'),
        (audio, 'static int ua_pcm_open'),
        (audio, 'static int ua_pcm_close'),
    )) + '\n#undef ua_read\n'


VIRTUAL_SETUP = r'''
    dev.device_type = UA_DEV_APOLLO_TWIN_MKII;
    dev.num_dsps = 2;
    dev.mkii_test = dev.audio.connected = dev.audio.dsp_service_running = true;
    dev.audio.rate_acked = 48000;
    dev.audio.clock_source = 12;
    host.epoch = 2;
    host.mkii_insert_id = q.render_id;
    host.mkii_record = true;
    if (!host.mkii_virtual) host.mkii_virtual = 1;
    host.mkii_desktop_insert = desktop;
    dev.mixer_rb_seen = dev.aceface_done = dev.audio.io_ready = dev.audio.io_map_active = true;
    dev.audio.io_map_rate = 48000;
    dev.audio.buf_frame_size = 8192;
    dev.audio.io_desc[0].valid = dev.audio.io_desc[1].valid = true;
    dev.audio.rec_channels = dev.audio.io_desc[0].count = 34;
    dev.audio.play_channels = dev.audio.io_desc[1].count = 46;
    dev.audio.chan_map[0] = (struct ua_chan_map){16,{0,1,26,27,18,19,20,21,16,17,28,29,30,31,32,33},
        {1,2,0x901,0x902,0x701,0x702,0x703,0x704,0x501,0x502,0x201,0x202,0x203,0x204,0xb01,0xb02}};
    dev.audio.chan_map[1] = (struct ua_chan_map){10,{0,1,30,31,20,21,22,23,28,29},
        {0x901,0x902,0xa03,0xa04,0x701,0x702,0x703,0x704,0xa01,0xa02}};
    /* A desktop session starts with the physical source still on MIC 1.
     * The isolated bench still requires two LINE sources. */
    dev.mixer_rb_data[0] = desktop ? 64 : 65;
    dev.mixer_rb_data[3] = (desktop ? 46 : 26) | (26 << 6);
    direct_calls = service_mode = ax_control = 0;
    input_strips = true;
    input_strips_mask = desktop ? 3 : 0;
    input_strips_phantom = false;
    input_strips_virtual = input_strips_dsp = input_strips_form = input_strips_params = 1;
    input_strips_virtual = BIT(host.mkii_virtual) - 1;
    if (desktop) {
        assert(ua_strips_mkii_desktop_config(host.mkii_virtual));
        for (unsigned n=0; n<=8; n++)
            assert(ua_strips_mkii_desktop_config(n) == (n == host.mkii_virtual));
#define BAD_PROFILE(field, value) do { typeof(field) was = field; field = value; \
    assert(!ua_strips_mkii_desktop_config(host.mkii_virtual)); field = was; } while (0)
        BAD_PROFILE(input_strips_mask,0);
        BAD_PROFILE(input_strips_mask,1);
        BAD_PROFILE(input_strips_mask,7);
        BAD_PROFILE(input_strips_virtual,0);
        BAD_PROFILE(input_strips_virtual,host.mkii_virtual > 1 ? 1 : 3);
        BAD_PROFILE(input_strips_virtual,7);
        BAD_PROFILE(input_strips_phantom,true);
        BAD_PROFILE(input_strips_inputs,1);
        BAD_PROFILE(input_strips_steps,1);
        BAD_PROFILE(input_strips_params,0);
        BAD_PROFILE(input_strips_form,0);
        BAD_PROFILE(input_strips_route,0);
        BAD_PROFILE(input_strips_dsp,0);
#undef BAD_PROFILE
    }
    all_blobs(false);
    ua_strips_init(&dev);
    plain = host.strips;
    assert(plain && plain->state == UA_STRIPS_IDLE);
    for (unsigned j = 0; j < 5; j++)
        bin2hex(pins + 64*j, plain->mod[j]->sha256, 32);
    assert(mkii_strips_start_store(NULL,NULL,pins,320) == -EIO); /* MON unmuted */
    dev.mixer_rb_data[2] = BIT(16) | BIT(8);
    assert(mkii_strips_start_store(NULL,NULL,pins,320) == -EIO); /* HP above minimum */
    dev.mixer_rb_data[2] = BIT(16);
    dev.mkii_clock = UA_MKII_CLOCK_VERIFIED;
    assert(mkii_strips_start_store(NULL,NULL,pins,320) == -EIO);
    assert(!host.payload_ready && !plain->start_requested && !uploads());
    dev.mkii_clock = UA_MKII_CLOCK_NEW;
    if (desktop) {
        assert(mkii_strips_start_store(NULL,NULL,pins,320) == -EIO);
        dev.audio.clock_locked = dev.audio.clock_lock_valid = true;
        fresh = false;
        assert(mkii_strips_start_store(NULL,NULL,pins,320) == -EIO);
        fresh = true;
        dev.mixer_rb_data[0] |= BIT(3);
        assert(mkii_strips_start_store(NULL,NULL,pins,320) == -EIO);
        dev.mixer_rb_data[0] = 64;
        dev.mixer_rb_data[2] = 112 | (67 << 8);
        if (!host.mkii_live_insert) {
            assert(mkii_strips_start_store(NULL,NULL,pins,320) == -EIO);
            dev.mixer_rb_data[2] = BIT(16);
        }
    }
    assert(mkii_strips_start_store(NULL,NULL,pins,320) == 320);
    ua_strips_run(&dev);
    assert(ua_strips_live(&dev) && direct_calls == (desktop ? 4u + 2 * host.mkii_virtual : 2u));
    if (desktop) {
        mutex_lock(&dev.lock);
        assert(!ua_strips_mkii_monitor(&dev));
        mutex_unlock(&dev.lock);
        assert(dev.mixer_rb_data[2] == (host.mkii_live_insert ? (112 | (67 << 8)) : BIT(16)));
        struct ua_pool_usage usage[4];
        unsigned extra=host.mkii_virtual-1;
        const unsigned expected[] = {994,206+38*extra,32,17440+1024*extra};
        assert(plain->n == 3+extra && plain->n_mic == 2);
        assert(plain->strip[0].header == 0x9d1b0 && plain->strip[1].header == 0x9d15c);
        assert(plain->strip[2].header == 0x9d108 && plain->strip[2].synch == 24);
        for (unsigned lane=1; lane<host.mkii_virtual; lane++) {
            assert(plain->strip[2+lane].header == 0x9d108 - 38*lane);
            assert(plain->strip[2+lane].synch == 24+lane);
        }
        assert(host.dsp[1].tx_xacts == 8+extra && host.dsp[1].uploads == 5 &&
               host.dsp[1].zero_fills == 26+6*extra && host.dsp[1].memspecs == 3+extra &&
               host.dsp[1].writes == 6+2*extra);
        assert(!ua_pool_read_usage(host.dsp[1].pools,usage));
        for (unsigned i = 0; i < 4; i++) assert(usage[i].used_words == expected[i]);
    }
    disk[ndisk++] = (struct disk){name_code,mod_code,sizeof(mod_code)};
    disk[ndisk++] = (struct disk){name_data,mod_data,sizeof(mod_data)};
    memcpy(res[0].sha256,sha_code,32);
    memcpy(res[1].sha256,sha_data,32);
'''


def configure_mkii(monkeypatch):
    core = csrc.source('ua_core.c')
    stubs = swap.license.LIC_STUBS
    before = csrc.between(stubs, 'bool ua_mkii_insert_stopped(', 'bool ua_mkii_inventory(')
    macros = '\n'.join(line for line in csrc.source('ua_apollo.h').splitlines() if
                       line.startswith(('#define UA_RB_PREAMP_LINK(', '#define UA_RB_HIZ_DETECT(',
                                        '#define UA_RB_PREAMP_MICLINE(')))
    real = macros + r"""
#define ua_mkii_duplex true
#define UA_REAL_MKII_INSERT 1
#define UA_DIR_REC 0
#define UA_DIR_PLAY 1
static bool timer_locked, dma_locked, late_stop, dma_busy;
#define spin_lock_irqsave(l,f) (assert(!timer_locked), timer_locked = true, (f) = 0)
#define spin_unlock_irqrestore(l,f) (assert(timer_locked), timer_locked = false, (void)(f))
#define down_read_trylock(l) (assert(!dma_locked), (late_stop ? ++a->mkii_stops : 0), dma_locked = !dma_busy)
#define up_read(l) (assert(dma_locked && !timer_locked), dma_locked = false)
bool ua_mkii_layout_ready(struct ua_device *ua, bool bench_input, struct ua_mkii_check *check);
const char *ua_mkii_monitor_failure(struct ua_device *ua, bool bench_input, struct ua_mkii_check *check);
#define ua_mkii_layout_ready(u,b,c) ((u)->host->mkii_virtual ? ua_mkii_layout_ready(u,b,c) : insert_link)
#define ua_mkii_monitor_failure(u,b,c) ((u)->host->mkii_virtual ? ua_mkii_monitor_failure(u,b,c) : NULL)
#define ua_mkii_link_ready(u) insert_link
#define UA_REG_AX_CONTROL 0
#define UA_REG_DMA_CTRL 1
static unsigned ax_control;
#define ua_read(u,r) ((r) ? 7 : ax_control)
""" + '\n'.join(csrc.extract(core, sig) for sig in (
        'bool ua_mkii_insert_stopped(', 'static bool ua_mkii_insert_check(',
        'bool ua_mkii_insert_ready(', 'int ua_mkii_input_source(',
        'void ua_mkii_release_running(', 'static const char *ua_mkii_running_failure(',
        'static bool ua_mkii_running_locked(',
        'bool ua_mkii_insert_hold(',
        'static bool ua_mkii_payload_ready(')) + '\n#undef ua_read\n'
    monkeypatch.setattr(swap.license, 'LIC_STUBS', stubs.replace(before, real))
    return pcm_gates() + strips.blob_arrays() + csrc.extract(strips.GLUE, "static void all_blobs(")


def test_mkii_mono_lease(monkeypatch):
    driver = configure_mkii(monkeypatch)
    monkeypatch.setattr(swap.service, 'READ_FAKE', swap.service.READ_FAKE.replace(
        '0x12340000u + k', 'service_mode == 6 ? 0xffcccccc : service_mode == 5 ? k + 8 : '
        'e[3] == 7 ? 0x83e : e[3] == 9 ? host.mkii_insert_id : k'))
    swap.run(driver + r'''
static u32 commands[] = {
    0x0014000a,0,0xa4,0x40000000,1,1,0x22,2,0x846,0x806,
    0x00140006,0x01000001,2,1,1,4,
    0x00140006,0x0a000001,2,1,1,0
};
static long create_mono(struct ua_plugin_instance *q)
{
    struct ua_plugin_private rows[11] = {
        {1,10,0xffffffff,0}, {1,32,6,0}, [10] = {1,10,8,0}
    };
    uintptr_t p = (uintptr_t)commands;

    for (unsigned j = 2; j < 10; j++)
        rows[j] = (struct ua_plugin_private){1,4,0x01000004 + j,0};
    memcpy(res[0].sha256,sha_code,32);
    memcpy(res[1].sha256,sha_data,32);
    *q = (struct ua_plugin_instance){
        .struct_size=sizeof(*q), .op=UA_PLUGIN_INST_CREATE,
        .flags=UA_PLUGIN_CREATE_F_STAGE | UA_PLUGIN_CREATE_F_CHAIN,
        .render_id=0x806, .dsp=1, .n_resources=2, .n_private=11,
        .resources=(uintptr_t)res, .privates=(uintptr_t)rows,
        .reserved={0x00200000,ARRAY_SIZE(commands),(u32)p,(u64)p>>32}
    };
    return ua_plugin_ioctl_instance(&dev,&file_a,(unsigned long)q);
}
static long action(struct ua_plugin_instance *in, unsigned op, u32 row, bool tap, u32 write)
{
    u32 out[5], cmd[] = {0x00140004,write,0,7};
    uintptr_t p = (uintptr_t)cmd;
    struct ua_plugin_instance q = {
        .struct_size=sizeof(q), .op=op, .handle=in->handle, .epoch=in->epoch
    };
    if (row) {
        /* Fake replies increment from zero. Read word 4 alone for clear,
         * or a five-word span ending in word 4 for the set bit. */
        q.reserved[0]=(row<<24) | (tap ? 0 : 4);
        q.reserved[4]=tap ? 5 : 1;
        q.privates=(uintptr_t)out;
    }
    if (write) {
        q.reserved[1]=4;
        q.reserved[2]=(u32)p;
        q.reserved[3]=(u64)p>>32;
    }
    return ua_plugin_ioctl_instance(&dev,&file_a,(unsigned long)&q);
}
static u64 caps(void)
{
    mutex_lock(&dev.lock);
    u64 bits = ua_plugin_host_ops(&dev);
    mutex_unlock(&dev.lock);
    return bits;
}
static void bench(void)
{
    setup_plain();
    ax_control = service_mode = 0;
    plain->created = 1;
    host.mkii_insert_id = 0x806;
    dev.mkii_test = true;
    dev.device_type = UA_DEV_APOLLO_TWIN_MKII;
    host.epoch = plain->epoch = 2;
    dev.audio.connected = dev.audio.dsp_service_running = true;
    dev.audio.rate_acked = 48000;
    dev.audio.clock_source = 12;
    direct_calls = 4;
    bus_owner[0] = bus_owner[1] = 1;
    host.payload_ready = ua_mkii_payload_ready;
}
static void check_unproven(unsigned sent)
{
    assert(host.mkii_failed && !host.n_instances && !host.mkii_started &&
           !host.mkii_taps && host.dsp[1].quarantined);
    mutex_lock(&host.mutex);
    mutex_lock(&dev.lock);
    assert(ua_strips_stop_mkii(&dev)==-EPERM && !plain->teardowns);
    ua_strips_teardown(&dev,"remove");
    assert(nputs==sent && !host.fence[1]);
    mutex_unlock(&dev.lock);
    mutex_unlock(&host.mutex);
}
/* Between admission and the real payload check, simulate a capture STOP
 * or a clock loss followed by relock. Both leave the link readable. */
static bool stop_before_payload(struct ua_device *ua)
{
    ua->audio.running_subs &= ~BIT(UA_DIR_REC);
    ua->audio.mkii_stops++;
    return ua_mkii_payload_ready(ua);
}
static bool relock_before_payload(struct ua_device *ua)
{
    ua->audio.clock_lock_changes += 2;
    return ua_mkii_payload_ready(ua);
}
static void pultec_controls(struct ua_plugin_instance *q, bool live)
{
    struct ua_plugin_inst *in = owned(&file_a, q);
    u32 eq[28] = {
        0x00140004,0x0d000007,0,17, 0x00140014,0x0d000008,0,0,
        [8]=0xbf800000, [23]=0x3f800000, [24]=0x00140004,0x0d000020,0,17
    };
    u32 power[] = {
        0x00140004,0x0a000007,0,14, 0x00140004,0x0a000008,0,0x3f800000,
        0x00140004,0x0a000009,0,0, 0x00140004,0x0a00000a,0,14
    };
    uintptr_t p = (uintptr_t)(live ? eq : power);
    struct ua_plugin_instance update = {
        .struct_size=sizeof(update), .op=UA_PLUGIN_INST_SERVICE,
        .handle=q->handle, .epoch=q->epoch,
        .reserved={0, live ? ARRAY_SIZE(eq) : ARRAY_SIZE(power),(u32)p,(u64)p>>32}
    };
    unsigned sent = nputs;
#define SEND(req) ua_plugin_ioctl_instance(&dev,&file_a,(unsigned long)&(req))
#define REJECT(field, value) do { typeof(field) was = field; field = value; \
    assert(SEND(update) < 0); field = was; } while (0)
    assert(ua_plugin_ioctl_instance(&dev,&file_b,(unsigned long)&update) == -ENOENT);
    REJECT(in->render_id,2054);
    REJECT(in->synch,0x00200019);
    REJECT(in->rows[13].flags,2);
    REJECT(update.epoch,3);
    REJECT(update.reserved[1],12);
    if (!live) {
        REJECT(power[3],15);
        REJECT(power[15],15);
        REJECT(power[7],0);
        REJECT(power[11],0x3f800000);
        REJECT(power[5],0x0a000009);
        REJECT(power[6],1);
        assert(nputs == sent && !SEND(update));
        assert(SEND(update) == -EPERM);
        return;
    }
    const u8 spans[][3] = {{10,7,4},{13,7,16},{13,23,2},{13,32,1}};
    u32 values[16];
    struct ua_plugin_instance read = {
        .struct_size=sizeof(read), .op=UA_PLUGIN_INST_SERVICE,
        .handle=q->handle, .epoch=q->epoch, .reserved={0x0600002d,0,0,0,1},
        .privates=(uintptr_t)values
    };
    assert(SEND(read) == -EPERM); /* no 1176 meter */
    REJECT(host.mkii_insert_id,2054);
    REJECT(eq[3],20);
    REJECT(eq[27],20);
    REJECT(eq[7],1);
    REJECT(eq[8],0x7fc00000);
    REJECT(eq[23],0xbf800001);
    for (unsigned i = 0; i < ARRAY_SIZE(eq); i += eq[i] & 0xffff) {
        REJECT(eq[i+1],0x0e000000);
        REJECT(eq[i+2],1);
    }
    assert(nputs == sent);
    for (unsigned j = 0; j < ARRAY_SIZE(spans); j++) {
        read.reserved[0] = (spans[j][0] << 24) | spans[j][1];
        read.reserved[4] = spans[j][2];
        assert(!SEND(read));
        read.reserved[4]++;
        assert(SEND(read) == -EPERM);
    }
    host.payload_ready = stop_before_payload;
    assert(SEND(update) == -EBUSY);
    host.payload_ready = ua_mkii_payload_ready;
    dev.audio.running_subs = 3;
    dev.audio.mkii_stops = 0;
    assert(!SEND(update) && SEND(update) == -EPERM);
    assert(in->mkii_sequence == 20);
    /* Power on follows a live EQ change on the same sequence. */
    power[3] = power[15] = 20;
    power[7] = 0;
    power[11] = 0x3f800000;
    p = (uintptr_t)power;
    update.reserved[1] = ARRAY_SIZE(power);
    update.reserved[2] = (u32)p;
    update.reserved[3] = (u64)p >> 32;
    assert(!SEND(update) && SEND(update) == -EPERM);
    assert(in->mkii_sequence == 23);
#undef REJECT
#undef SEND
}
/* Synthetic native update and gain-reduction read on the leased instance. */
static void live_controls(struct ua_plugin_instance *q, struct snd_pcm_substream *rec,
                          struct snd_pcm_substream *play, bool reads_only)
{
    const u8 scalar[] = {24,29,30,31,32,33,34,35,36,37,38,39,40,41,
                         46,47,48,49,50,53,54,55,58,59,14,15,16,17,19};
    const u8 sizes[] = {5,30,18};
    struct ua_plugin_inst *in = owned(&file_a, q);
    u32 cmd[178] = {}, values[16] = {99};
    uintptr_t p = (uintptr_t)cmd;
    unsigned n = 0, c = dev.dsp[1].cmd.write_ptr, bells_before = nbells;
    unsigned resp = dev.dsp[1].resp.write_ptr, writes = host.dsp[1].writes;
    struct ua_plugin_instance update = {
        .struct_size=sizeof(update), .op=UA_PLUGIN_INST_SERVICE,
        .handle=q->handle, .epoch=q->epoch,
        .reserved={0,ARRAY_SIZE(cmd),(u32)p,(u64)p>>32}
    };
    struct ua_plugin_instance read = {
        .struct_size=sizeof(read), .op=UA_PLUGIN_INST_SERVICE,
        .handle=q->handle, .epoch=q->epoch, .reserved={0x0600002d,0,0,0,1},
        .privates=(uintptr_t)values
    };
    for (unsigned j = 0; j < ARRAY_SIZE(scalar); j++) {
        if (j == 24)
            for (unsigned k = 0; k < ARRAY_SIZE(sizes); k++) {
                cmd[n] = 0x00140003 + sizes[k];
                cmd[n+1] = (9+k) << 24;
                n += sizes[k] + 3;
            }
        cmd[n] = 0x00140004;
        cmd[n+1] = 0x06000000 + scalar[j];
        cmd[n+3] = 0x3f800000;
        n += 4;
    }
    assert(n == ARRAY_SIZE(cmd));
#define SERVICE(req) ua_plugin_ioctl_instance(&dev,&file_a,(unsigned long)&(req))
#define REFUSE(field, value) do { typeof(field) was = field; field = value; \
    assert(SERVICE(update) < 0); field = was; } while (0)
    dev.audio.clock_lock_valid = dev.audio.clock_locked = true;
    dev.audio.period_timer_running = dev.mkii_prepared = true;
    ax_control = UA_AX_CTRL_START;
    for (unsigned mask = 0; mask < 3; mask++) {
        dev.audio.running_subs = mask;
        assert(!caps() && SERVICE(update) == -EBUSY && SERVICE(read) == -EBUSY);
        if (host.mkii_desktop_insert && mask) {
            /* The second PREPARE can join only while still parked. */
            mutex_lock(&dev.lock);
            assert(ua_mkii_pcm_ready(&dev));
            dev.mixer_rb_data[2] = 12;
            assert(!ua_mkii_pcm_ready(&dev));
            dev.mixer_rb_data[2] = BIT(16);
            dev.audio.transport_gen = 2;
            assert(!ua_mkii_pcm_ready(&dev));
            dev.audio.transport_gen = 1;
            dev.audio.mkii_stops = 1;
            assert(!ua_mkii_pcm_ready(&dev));
            dev.audio.mkii_stops = 0;
            mutex_unlock(&dev.lock);
        }
    }
    dev.audio.running_subs = 3;
    assert(caps() == UA_PLUGIN_OP_SERVICE);
    assert(!host.mkii_service_gen);
    if (q->render_id == 2067) {
        if (host.mkii_desktop_insert)
            dev.mixer_rb_data[2] = 12 | (18 << 8);
        pultec_controls(q, true);
        goto close_worker;
    }
    /* The worker can exit after the initial reads, before the first setter. */
    const u8 spans[][3] = {
        {6,14,4}, {6,19,1}, {6,24,1}, {6,29,13}, {6,46,5}, {6,53,3}, {6,58,2},
        {9,3,2}, {10,3,3}, {10,7,16}, {10,23,7}, {11,3,3}, {11,7,11}
    };
    for (unsigned j = 0; j < ARRAY_SIZE(spans); j++) {
        unsigned row = spans[j][0], word = spans[j][1];
        read.reserved[0] = (row << 24) | word;
        read.reserved[4] = spans[j][2];
        assert(!SERVICE(read) && service_addr == in->lease[in->n_res+row].base + word);
        assert(host.mkii_service_gen == dev.audio.transport_gen);
    }
    if (reads_only)
        goto close_worker;
    read.reserved[0] = 0x0600002d;
    read.reserved[4] = 1;
    values[0] = 99;
    c = dev.dsp[1].cmd.write_ptr;
    resp = dev.dsp[1].resp.write_ptr;
    bells_before = nbells;
    REFUSE(ax_control,0);
    REFUSE(dev.mkii_pcm_open,1);
    REFUSE(dev.mkii_prepared,false);
    if (host.mkii_desktop_insert) {
        /* Physical MIC 1, nonzero MON and HP, with no direct signal. */
        dev.mixer_rb_data[0] = 64;
        for (unsigned level = 0; level <= 192; level++) {
            dev.mixer_rb_data[2] = level | (level << 8);
            assert(caps() == UA_PLUGIN_OP_SERVICE);
        }
        dev.mixer_rb_data[2] = 12 | (18 << 8);
        assert(caps() == UA_PLUGIN_OP_SERVICE);
        REFUSE(dev.mixer_rb_data[2],193);
        REFUSE(dev.mixer_rb_data[2],193 << 8);
        REFUSE(dev.mixer_rb_data[6],BIT(28)); /* ALT */
        REFUSE(dev.mixer_rb_data[6],BIT(8));  /* talkback */
        REFUSE(dev.mixer_rb_data[0],64 | BIT(3));
        REFUSE(dev.mixer_rb_data[0],64 | BIT(9));
        REFUSE(dev.audio.clock_lock_changes,2);
        REFUSE(fresh,false);
        REFUSE(dev.audio.mkii_stops,1);
        REFUSE(dev.mkii_monitor.direct_mask,1);
        for (unsigned bus = 0; bus < 3; bus++)
            for (unsigned side = 0; side < 2; side++)
                REFUSE(dev.dspx.bus_coef[bus == 2 ? 24 : bus][0][side],1);
    } else {
        REFUSE(dev.mixer_rb_data[2],0);
    }
    REFUSE(dev.audio.ax_fault_latch,true);
    REFUSE(dev.audio.clock_lock_valid,false);
    REFUSE(dev.audio.clock_locked,false);
    REFUSE(host.mkii_taps,7);
    REFUSE(host.mkii_record,false);
    REFUSE(host.mkii_insert_id,0);
    REFUSE(host.mkii_insert_id,2055);
    REFUSE(in->render_id,2055);
    REFUSE(in->synch,0x00200000);
    REFUSE(in->rows[6].dwords,67);
    REFUSE(in->rows[9].link,0x0600003d);
    REFUSE(update.epoch,3);
    REFUSE(update.reserved[1],174);
    assert(ua_plugin_ioctl_instance(&dev,&file_b,(unsigned long)&update) == -ENOENT);
    read.reserved[4] = 2;
    assert(SERVICE(read) == -EPERM);
    read.reserved[4] = 1;
    read.reserved[0] = 0x07000000;
    assert(SERVICE(read) == -EPERM);
    read.reserved[0] = 0x0600002d;
    for (unsigned i = 0; i < n; i += cmd[i]&0xffff) {
        REFUSE(cmd[i+1],0x0600002d); /* meter */
        REFUSE(cmd[i+1],0x07000000); /* signal */
        REFUSE(cmd[i+2],1);          /* masked */
        REFUSE(cmd[i+3],0x7fc00000); /* NaN */
    }
    update.reserved[0] = read.reserved[0];
    update.reserved[4] = 1;
    update.privates = read.privates;
    assert(SERVICE(update) == -EPERM);
    update.reserved[0] = update.reserved[4] = update.privates = 0;
    /* No implicit resync, even if a stale descriptor precedes a read. */
    dev.dsp[1].resp.write_ptr++;
    assert(SERVICE(read) == -EBUSY && dev.dsp[1].resp.write_ptr == resp+1);
    dev.dsp[1].resp.write_ptr = resp;
    if (host.mkii_desktop_insert) {
        assert(!SERVICE(update) && host.dsp[1].writes == writes + 32);
        assert(!SERVICE(read) && !values[0]);
        assert(nbells == bells_before+3);
        goto close_worker;
    }
    host.payload_ready = stop_before_payload;
    assert(SERVICE(update) == -EBUSY && dev.audio.running_subs == BIT(UA_DIR_PLAY));
    assert(!host.mkii_failed && !host.mkii_writing && nbells == bells_before);
    assert(dev.dsp[1].cmd.write_ptr == c && dev.dsp[1].resp.write_ptr == resp);
    dev.audio.running_subs = 3;
    host.payload_ready = ua_mkii_payload_ready;
    fail_put_at = nputs;
    assert(SERVICE(update) == -EBUSY && nputs > fail_put_at+1);
    fail_put_at = ~0u;
    assert(!host.mkii_failed && !host.mkii_writing && nbells == bells_before);
    /* A prior change is fine in this stable duplex session. A
     * change during this transaction must still reject the publication. */
    dev.audio.clock_lock_changes = 2;
    assert(!dev.mkii_monitor.clock_changes);
    host.payload_ready = relock_before_payload;
    assert(SERVICE(update) == -EBUSY && dev.audio.clock_lock_changes == 4);
    host.payload_ready = ua_mkii_payload_ready;
    /* A STOP/START between validation and doorbell invalidates even a
     * full running mask. Unwind both ring cursors before trying again. */
    late_stop = true;
    assert(SERVICE(update) == -EBUSY && SERVICE(read) == -EBUSY);
    late_stop = false;
    assert(!timer_locked && !dma_locked && !host.mkii_failed && !host.mkii_writing);
    assert(dev.dsp[1].cmd.write_ptr == c && dev.dsp[1].resp.write_ptr == resp);
    assert(nbells == bells_before && host.dsp[1].writes == writes);
    /* Each valid live update arms its own short payload deadline, even
     * when START and the previous edit were a long time ago. */
    jiffies = host.payload_until + 10000;
    assert(!SERVICE(update) && host.dsp[1].writes == writes + 32);
    assert(!dev.mkii_monitor.clock_changes && dev.audio.clock_lock_changes == 4);
    assert(!SERVICE(read) && !values[0] && service_addr == in->lease[in->n_res+6].base + 45);
    assert(!timer_locked && !dma_locked && nbells == bells_before+3);
close_worker:
    assert_no_routes(c);
    assert(caps() == UA_PLUGIN_OP_SERVICE);
    mutex_lock(&dev.lock);
    assert(!ua_mkii_pcm_ready(&dev));
    mutex_unlock(&dev.lock);
    unsigned sent = nputs;
    bells_before = nbells;
    writes = host.dsp[1].writes;
    unsigned long deadline = host.payload_until;
    dev.audio.transport_gen++;
    assert(!caps() && SERVICE(update) == -EBUSY && SERVICE(read) == -EBUSY);
    assert(action(q,UA_PLUGIN_INST_START,0,false,0) == -EPERM);
    dev.audio.transport_gen--;
    if (host.mkii_desktop_insert) {
        dev.audio.mkii_stops++;
        assert(!caps() && SERVICE(update) == -EBUSY && SERVICE(read) == -EBUSY);
        assert(action(q,UA_PLUGIN_INST_START,0,false,0) == -EPERM);
        assert(UA_RB_MON_VOLUME(dev.mixer_rb_data[2]) == 12);
    }
    dev.audio.running_subs = BIT(UA_DIR_PLAY);
    assert(!ua_pcm_close(rec) && !caps());
    assert(SERVICE(update) == -EBUSY && ua_pcm_open(rec) == -EBUSY);
    dev.audio.running_subs = 0;
    ax_control = 0;
    assert(!ua_pcm_close(play) && !dev.mkii_pcm_open && !dev.audio.transport_running);
    assert(caps() == UA_PLUGIN_OP_DESTROY);
    assert(SERVICE(update) == -EBUSY && SERVICE(read) == -EBUSY);
    assert(action(q,UA_PLUGIN_INST_SERVICE,0,false,0x06000005) == -EBUSY);
    assert(ua_pcm_open(play) == -EBUSY && ua_pcm_open(rec) == -EBUSY);
    assert(!host.mkii_failed && !host.mkii_writing && deadline == host.payload_until);
    assert(nputs == sent && nbells == bells_before && host.dsp[1].writes == writes);
#undef REFUSE
#undef SERVICE
}
/* One complete cold pass. Use the composer's Input rows and masked
 * commands, with synthetic effect rows and modules. Keep a row 10 to
 * prove it cannot be mistaken for the analog carrier's effect tap. */
static void virtual_pass(bool desktop, bool pultec)
{
    struct ua_plugin_private rows[15] = {
        {1,10,0xffffffff,0}, {1,30,6,0}, {3,2048,0x0100000e,2},
        {3,2048,0x0100000f,2}, {3,2048,0x01000006,2}, {3,2048,0x01000007,2},
        {1,66,8,0}, {2,4,0x06000014,2}, {1,4,0x06000015,2},
        {1,5,0x0600003c,0}, {1,30,0x06000040,0}, {1,18,0x06000041,0}
    };
    const struct ua_plugin_private eq_rows[] = {
        {1,26,8,0}, {1,14,0x06000009,2}, {1,2,0x0600000a,2}, {2,2,0x0600000b,2},
        {1,11,0x0600000c,0}, {1,24,0x0600000d,2}, {2,24,0x0600000e,2},
        {1,33,0x0600000f,0}, {1,66,0x06000010,2}
    };
    if (pultec)
        memcpy(rows+6, eq_rows, sizeof(eq_rows));
    u32 cmd[] = {
        0x0014000a,0,0xa4,0x40000000,1,1,0x22,2,0x83e,pultec ? 2067 : 2054,
        0x00140009,0x01000000,0xdfffec,0x40000000,1,1,256,0x3a888889,0x3b83126f,
        0x00140008,0x01000001,0x3fb6,1,1,256,0,200,
        0x00140006,0x06000001,2,1,1,4,
        0x00140007,0x0a000007,0,13,0,0x3f800000,13,
        0x00140005,0x0d000007,0xffffff,12,12,
        0x00140005,0x0d000008,0,0,0xbf800000,
    };
    uintptr_t p = (uintptr_t)cmd;
    struct ua_plugin_instance q = {
        .struct_size=sizeof(q), .op=UA_PLUGIN_INST_CREATE,
        .flags=UA_PLUGIN_CREATE_F_STAGE | UA_PLUGIN_CREATE_F_CHAIN,
        .render_id=cmd[9], .dsp=1, .n_resources=2, .n_private=pultec ? 15 : 12,
        .resources=(uintptr_t)res, .privates=(uintptr_t)rows,
        .reserved={0x00200018,pultec ? ARRAY_SIZE(cmd) : 33,(u32)p,(u64)p>>32}
    };
    char pins[321];
    struct snd_pcm_runtime runtime[2] = {};
    struct snd_pcm_substream play = {&dev, 0, runtime}, rec = {&dev, 1, runtime+1};
    unsigned c, service = UA_PLUGIN_INST_SERVICE, activate = UA_PLUGIN_INST_START;
    setup();
''' + VIRTUAL_SETUP + r'''
#define CREATE_VIRTUAL() ua_plugin_ioctl_instance(&dev,&file_a,(unsigned long)&q)
#define DENY(field, val) do { typeof(field) saved = field; field = val; \
    assert(CREATE_VIRTUAL() == -EPERM); field = saved; } while (0)
    if (pultec) {
        DENY(cmd[36],12);
        DENY(cmd[37],0x3f800000);
        DENY(cmd[38],0);
        DENY(cmd[44],13);
        DENY(cmd[48],1);
        DENY(cmd[49],0x7fc00000);
        DENY(cmd[49],0xbf800001);
        DENY(rows[13].dwords,34);
    }
    DENY(q.reserved[0],0x00200000);
    DENY(q.reserved[0],0x00200001);
    DENY(q.reserved[0],0x00200019);
    DENY(cmd[8],0x846);
    DENY(cmd[24],512);
    DENY(cmd[25],1);
    DENY(cmd[26],201);
    DENY(cmd[32],0);
    DENY(rows[2].dwords,256);
    DENY(rows[7].link,0x01000009);
    assert(!host.board_queries);
    if (desktop && pultec) {
        /* A bench recipe cannot opt into the desktop, even with the right ID.
         * Selecting code 10 still requires the exact pinned CREATE. */
        assert(!caps());
        host.mkii_classic = ua_mkii_classic_lookup(10,2067);
        assert(caps() == (UA_PLUGIN_OP_BOARD_QUERY | UA_PLUGIN_OP_CREATE));
        assert(CREATE_VIRTUAL() == -EPERM && !host.board_queries && uploads() == 5);
        host.mkii_classic = NULL;
        assert(CREATE_VIRTUAL() == -EBUSY && !host.board_queries);
        goto stop_strips;
    }
    dev.mixer_rb_data[2] = 0;
    if (desktop)
        assert(!caps() && CREATE_VIRTUAL() == -EBUSY && !host.board_queries);
    assert(ua_pcm_open(&play) == -EBUSY && ua_pcm_open(&rec) == -EBUSY);
    dev.mixer_rb_data[2] = BIT(16) | BIT(8);
    assert(ua_pcm_open(&play) == -EBUSY && ua_pcm_open(&rec) == -EBUSY);
    dev.mixer_rb_data[2] = BIT(16);
    if (desktop) {
        assert(caps() == (UA_PLUGIN_OP_BOARD_QUERY | UA_PLUGIN_OP_CREATE));
        assert(ua_pcm_open(&play) == -EBUSY && ua_pcm_open(&rec) == -EBUSY);
    } else {
        assert(!ua_pcm_open(&play) && !ua_pcm_open(&rec) && dev.mkii_pcm_open == 3);
        dev.audio.transport_running = true;
        assert(CREATE_VIRTUAL() == -EBUSY && !host.board_queries);
        assert(!ua_pcm_close(&play) && !ua_pcm_close(&rec));
    }
    assert(!dev.mkii_pcm_open && !dev.audio.transport_running);
    bq_table[q.render_id - 0x800] = 1;
    assert(CREATE_VIRTUAL() == -EACCES && !host.n_instances && uploads() == 5);
    q.epoch = q.license_word = q.license_state = 0;
    bq_table[q.render_id - 0x800] = 0x81000000;
    const struct ua_plugin_instance request = q;
    enum { READS_ONLY, EDIT, FIXED };
    dev.audio.transport_gen = desktop ? 0 : 1;
    const unsigned passes = desktop ? 1 : FIXED + 1;
    for (unsigned pass = 0; pass < passes; pass++) {
        q = request;
        c = dev.dsp[1].cmd.write_ptr;
        assert(!CREATE_VIRTUAL() && host.board_queries == 2 + pass && q.epoch == 2);
        assert_no_routes(c);
        assert(ua_pcm_open(&play) == -EBUSY && ua_pcm_open(&rec) == -EBUSY);
        assert(!action(&q,service,1,false,0) && !action(&q,service,10,true,0));
        assert(host.mkii_taps == 1);
        assert(!action(&q,service,6,true,0));
        assert(action(&q,activate,0,false,0) == -EPERM);
        for (unsigned word = 7; word <= 9; word += 2) {
            u32 value;
            struct ua_plugin_instance read = {
                .struct_size=sizeof(read), .op=service, .handle=q.handle, .epoch=q.epoch,
                .reserved={word,0,0,0,1}, .privates=(uintptr_t)&value
            };
            assert(!(caps() & UA_PLUGIN_OP_START));
            assert(!ua_plugin_ioctl_instance(&dev,&file_a,(unsigned long)&read));
        }
        assert(caps() == (UA_PLUGIN_OP_START | UA_PLUGIN_OP_SERVICE | UA_PLUGIN_OP_DESTROY));
        assert(ua_pcm_open(&play) == -EBUSY && ua_pcm_open(&rec) == -EBUSY);
        if (desktop) {
            dev.mixer_rb_data[2] = 12;
            assert(caps() == UA_PLUGIN_OP_DESTROY && action(&q,activate,0,false,0) < 0);
            dev.mixer_rb_data[2] = BIT(16);
        }
        assert(!action(&q,activate,0,false,0));
        assert(caps() == (UA_PLUGIN_OP_DESTROY | UA_PLUGIN_OP_SERVICE));
        if (desktop) {
            dev.mixer_rb_data[2] = BIT(16) | BIT(8);
            assert(ua_pcm_open(&rec) == -EBUSY && ua_pcm_open(&play) == -EBUSY);
            dev.mixer_rb_data[2] = BIT(16);
        }
        assert(action(&q,service,0,false,0x05000005) == -EPERM);
        assert(action(&q,service,0,false,0x06000004) == -EPERM);
        assert(action(&q,service,0,false,0x06000005) == (pultec ? -EPERM : 0));
        if (pultec)
            pultec_controls(&q, false);
        assert(!ua_pcm_open(&rec) && !ua_pcm_open(&play) && dev.mkii_pcm_open == 3);
        dev.audio.transport_gen++;
        dev.audio.transport_running = true;
        assert(action(&q,service,0,false,0x06000005) == -EBUSY);
        assert(destroy(&file_a,q.handle) == -EBUSY);
        if (pass == FIXED) {
            /* No live SERVICE on the older fixed probe. */
            dev.audio.running_subs = 3;
            ax_control = UA_AX_CTRL_START;
            assert(caps() == UA_PLUGIN_OP_SERVICE);
            dev.audio.running_subs = ax_control = 0;
            assert(!ua_pcm_close(&rec) && !ua_pcm_close(&play));
            assert(caps() == (UA_PLUGIN_OP_DESTROY | UA_PLUGIN_OP_SERVICE));
            assert(action(&q,service,0,false,0x06000005) == (pultec ? -EPERM : 0));
        } else {
            live_controls(&q, &rec, &play, !desktop && pass == READS_ONLY);
        }
        c = dev.dsp[1].cmd.write_ptr;
        if (desktop) {
            assert(caps() == UA_PLUGIN_OP_DESTROY && dev.audio.mkii_stops);
            assert(UA_RB_MON_VOLUME(dev.mixer_rb_data[2]) == 12 &&
                   UA_RB_HP1_VOLUME(dev.mixer_rb_data[2]) == 18);
        }
        assert(!destroy(&file_a,q.handle));
        assert(slots[2][c][1] == 0x00200018 && !slots[2][c][2]);
        assert(slots[2][c+1][1] == 0x00200018 && slots[2][c+1][2] == plain->strip[plain->n_mic].header);
        assert(!host.n_instances && !host.fence[1] && !host.mkii_taps && !host.mkii_started);
        if (desktop) {
            dev.mixer_rb_data[2] = BIT(16);
            assert(!caps() && !host.mkii_service_gen);
            assert(ua_pcm_open(&rec) == -EBUSY && ua_pcm_open(&play) == -EBUSY);
            q = request;
            assert(CREATE_VIRTUAL() == -EBUSY && host.board_queries == 2);
            break;
        }
        assert(!host.mkii_service_gen && caps() == (UA_PLUGIN_OP_BOARD_QUERY | UA_PLUGIN_OP_CREATE));
        assert(!ua_pcm_open(&play) && !ua_pcm_open(&rec) && dev.mkii_pcm_open == 3);
        assert(!ua_pcm_close(&play) && !ua_pcm_close(&rec));
    }
stop_strips:
    mutex_lock(&host.mutex);
    mutex_lock(&dev.lock);
    unsigned strip_count = plain->n;
    assert(!ua_strips_stop_mkii(&dev));
    assert(plain->n == strip_count && strip_count == (desktop ? 3u : 1u));
    mutex_unlock(&dev.lock);
    assert(!ua_plugin_fence_wait(&dev, 1));
    mutex_unlock(&host.mutex);
    /* Two synthetic resources per admitted instance plus five shared strip modules. */
    assert(host.dsp[1].stops == (desktop ? 3u : 1u) &&
           host.dsp[1].releases == (desktop ? (pultec ? 5u : 7u) : 11u) && all_idle());
    mutex_lock(&dev.lock);
    ua_strips_free(&dev);
    mutex_unlock(&dev.lock);
    cleanup();
    assert(!k_objects && !dma_live && !sleeps_locked);
#undef DENY
#undef CREATE_VIRTUAL
}
int main(void)
{
    struct ua_plugin_instance q, other;
    const unsigned service = UA_PLUGIN_INST_SERVICE;
    const unsigned activate = UA_PLUGIN_INST_START;
    virtual_pass(false, false);
    virtual_pass(true, false);
    virtual_pass(false, true);
    virtual_pass(true, true);
    bench();
    insert_link = false;
    assert(!caps() && create_mono(&q) == -EBUSY);
    insert_link = true;
    assert(caps() == (UA_PLUGIN_OP_BOARD_QUERY | UA_PLUGIN_OP_CREATE));
    assert(start(&file_a,0x00200000,1,&q) == -EPERM);
    assert(stage(&file_a,0x00200001,&q) == -EPERM);
    assert(!host.board_queries);
    host.mkii_insert_id++;
    assert(create_mono(&q) == -EPERM);
    host.mkii_insert_id--;
    commands[4]=2;
    assert(create_mono(&q) == -EPERM);
    commands[4]=1;
    commands[21]=4;
    assert(create_mono(&q) == -EPERM);
    commands[21]=0;
    assert(!host.board_queries);
    bq_table[6]=1; /* a demo is insufficient */
    assert(create_mono(&q) == -EACCES && !uploads() && !host.n_instances);
    bq_table[6]=0x81000000;
    for (unsigned pass=0; pass<2; pass++) {
        unsigned c=dev.dsp[1].cmd.write_ptr, before=host.board_queries;
        assert(!create_mono(&q));
        assert_no_routes(c);
        assert(create_mono(&other) == -EBUSY && host.board_queries == before+1);
        assert(caps() == (UA_PLUGIN_OP_DESTROY | UA_PLUGIN_OP_SERVICE));
        assert(action(&q,UA_PLUGIN_INST_SWAP,0,false,0) == -EOPNOTSUPP);
        assert(action(&q,activate,0,false,0) == -EPERM);
        assert(!action(&q,service,1,!host.mkii_record,0));
        assert(action(&q,activate,0,false,0) == -EPERM);
        assert(!action(&q,service,10,host.mkii_record,0));
        assert(caps() & UA_PLUGIN_OP_START);
        jiffies = host.payload_until + 1;
        assert(!action(&q,activate,0,false,0) && host.mkii_started);
        assert(!(caps() & UA_PLUGIN_OP_START));
        assert(action(&q,service,0,false,0x01000004) == -EPERM);
        assert(action(&q,service,0,false,0x0a000004) == -EPERM);
        assert(!action(&q,service,0,false,0x0a000005));
        jiffies = host.payload_until + 1;
        c=dev.dsp[1].cmd.write_ptr;
        dev.mkii_pcm_open = 1;
        assert(!caps() && destroy(&file_a,q.handle) == -EBUSY);
        dev.mkii_pcm_open = 3;
        dev.audio.transport_running = true;
        assert(caps() == UA_PLUGIN_OP_SERVICE);
        assert(action(&q,service,0,false,0x0a000005) == -EBUSY);
        assert(destroy(&file_a,q.handle) == -EBUSY && dev.dsp[1].cmd.write_ptr == c);
        dev.mkii_pcm_open = 0;
        dev.audio.transport_running = false;
        if (pass) ua_plugin_file_release(&file_a);
        else assert(!destroy(&file_a,q.handle));
        check_restore(c);
        assert(!host.n_instances && !host.fence[1] && !host.mkii_started && !host.mkii_taps);
        assert(caps() == (UA_PLUGIN_OP_BOARD_QUERY | UA_PLUGIN_OP_CREATE));
    }
    /* A separate simulated session with explicit permission for wet REC. */
    cleanup_plain();
    bench();
    host.mkii_record = true;
    assert(create_mono(&q) == -EPERM);
    commands[15]=0;
    commands[21]=4;
    assert(!create_mono(&q));
    assert(!action(&q,service,1,false,0) && !action(&q,service,10,true,0));
    assert(!action(&q,activate,0,false,0));
    assert(!destroy(&file_a,q.handle));
    assert(!create_mono(&q));
    assert(action(&q,service,1,true,0) == -EPROTO);
    assert(caps() == UA_PLUGIN_OP_DESTROY && host.mkii_failed);
    assert(action(&q,activate,0,false,0) == -EPERM);
    assert(!destroy(&file_a,q.handle));
    assert(!caps());
    cleanup_plain();
    commands[15]=4;
    commands[21]=0;
    for (unsigned m=5; m<=6; m++) {
        bench();
        assert(!create_mono(&q));
        service_mode=m;
        assert(action(&q,service,1,true,0)==-EPROTO);
        assert(host.mkii_failed && !host.mkii_taps);
        assert(!destroy(&file_a,q.handle));
        cleanup_plain();
    }
    bench();
    reply_status=1;
    assert(create_mono(&q)<0 && host.mkii_failed && !caps());
    cleanup_plain();
    bench();
    assert(!create_mono(&q));
    assert(!action(&q,service,1,true,0) && !action(&q,service,10,false,0));
    assert(!action(&q,activate,0,false,0));
    unsigned c=dev.dsp[1].cmd.write_ptr;
    dev.mkii_pcm_open=3;
    dev.audio.transport_running=true;
    ua_plugin_file_release(&file_a);
    assert(host.n_instances==1 && host.mkii_failed && !caps());
    assert(!owned(&file_a,&q) && dev.dsp[1].cmd.write_ptr==c);
    dev.mkii_pcm_open=0;
    dev.audio.transport_running=false;
    ua_mkii_retire_orphan(&dev);
    check_restore(c);
    assert(!host.n_instances && !host.fence[1] && !caps());
    cleanup_plain();
    bench();
    assert(!create_mono(&q));
    assert(!action(&q,service,1,true,0) && !action(&q,service,10,false,0));
    assert(!action(&q,activate,0,false,0));
    stalled=true;
    assert(action(&q,service,10,false,0)==-ETIMEDOUT);
    assert(host.dsp[1].quarantined && host.mkii_failed);
    stalled=false;
    fpga_tick(); /* late reply cannot make an unproven DSP safe */
    c=dev.dsp[1].cmd.write_ptr;
    assert(destroy(&file_a,q.handle)==-ESTALE);
    assert(dev.dsp[1].cmd.write_ptr==c && !host.fence[1] && !caps());
    check_unproven(nputs);
    cleanup_plain();
    bench();
    assert(!create_mono(&q));
    unsigned sent = nputs;
    ax_control=1;
    assert(destroy(&file_a,q.handle)==-EIO);
    check_unproven(sent);
    cleanup_plain();
    for (unsigned loss=0; loss<2; loss++) {
        bench();
        assert(!create_mono(&q));
        assert(!action(&q,service,1,true,0) && !action(&q,service,10,false,0));
        assert(!action(&q,activate,0,false,0));
        sent=nputs;
        if (loss) {
            mutex_lock(&dev.lock);
            ua_plugin_disown(&dev,1,"lost");
            mutex_unlock(&dev.lock);
            assert(!host.mkii_started && !host.mkii_taps && host.mkii_failed);
            assert(destroy(&file_a,q.handle)==-EIO);
        } else {
            k_fail_at=k_allocs+1;
            assert(destroy(&file_a,q.handle)==-ENOMEM);
            k_fail_at=0;
        }
        check_unproven(sent);
        cleanup_plain();
    }
    return 0;
}
''')
