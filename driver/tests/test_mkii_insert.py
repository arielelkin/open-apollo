# SPDX-License-Identifier: GPL-2.0-only
"""Isolated mono host exercise using synthetic rows, licenses and DSP replies."""
import csrc
import test_plugin_swap as swap


def test_mkii_mono_lease(monkeypatch):
    core = csrc.source('ua_core.c')
    stubs = swap.license.LIC_STUBS
    before = csrc.between(stubs, 'bool ua_mkii_insert_stopped(', 'bool ua_mkii_inventory(')
    real = r"""
#define ua_mkii_duplex true
#define ua_mkii_layout_ready(u,b) insert_link
#define ua_mkii_monitor_failure(u,b) false
#define ua_mkii_link_ready(u) insert_link
#define UA_REG_AX_CONTROL 0
#define UA_REG_DMA_CTRL 1
static unsigned ax_control;
#define ua_read(u,r) ((r) ? 7 : ax_control)
""" + '\n'.join(csrc.extract(core, sig) for sig in (
        'bool ua_mkii_insert_stopped(', 'bool ua_mkii_insert_ready(',
        'static bool ua_mkii_payload_ready(')) + '\n#undef ua_read\n'
    monkeypatch.setattr(swap.license, 'LIC_STUBS', stubs.replace(before, real))
    monkeypatch.setattr(swap.service, 'READ_FAKE', swap.service.READ_FAKE.replace(
        '0x12340000u + k', 'service_mode == 6 ? 0xffcccccc : service_mode == 5 ? k + 8 : k'))
    swap.run(r'''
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
int main(void)
{
    struct ua_plugin_instance q, other;
    const unsigned service = UA_PLUGIN_INST_SERVICE;
    const unsigned activate = UA_PLUGIN_INST_START;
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
