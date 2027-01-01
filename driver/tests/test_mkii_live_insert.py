# SPDX-License-Identifier: GPL-2.0-only
"""Sequential and concurrent desktop operation on the fake DUO and PCM callbacks."""

import hashlib
import re
import struct

import csrc
import khost
import test_input_strips as strips
import test_mkii_classic as classic
import test_mkii_insert as insert
import test_plugin_catalog as catalog
import test_plugin_swap as swap


def module(n, ident, w2, size):
    header = struct.pack('<5I', 0x6c6c6942, ident, w2, n - 20, size)
    return hashlib.sha256(header + bytes((i * 17 + 3) & 255 for i in range(20, n))).hexdigest()


def live_source(monkeypatch):
    driver = insert.configure_mkii(monkeypatch)
    stubs = strips.HOST_STUBS
    fake = csrc.between(stubs, 'static void sha256(', 'static int snd_card_ro_proc_new')
    monkeypatch.setattr(strips, 'HOST_STUBS', stubs.replace(fake, catalog.SHA) + '\nstatic u32 observed;\n')
    monkeypatch.setattr(swap.service, 'READ_FAKE',
                        swap.service.READ_FAKE.replace('0x12340000u + k', 'observed'))
    # Both reply and command publications must be inside the STOP fence.
    monkeypatch.setattr(swap.license.fake, 'FPGA', swap.license.fake.FPGA.replace(
        'target[ringi(r)] = r->write_ptr;', '''
        if (dev.audio.transport_running)
            assert(dma_locked && timer_locked);
        target[ringi(r)] = r->write_ptr;'''))

    # Build the fake driver's table with synthetic recipe fingerprints.
    # All production validation code runs, including the independent board query.
    rows = [[1, 10, 0xffffffff, 0], [1, 30, 6, 0],
            *[[3, 2048, 0x01000000 + k, 2] for k in (14, 15, 6, 7)], [1, 64, 8, 0]]
    cmd = [0x14000a, 0, 0xa4, 0x40000000, 1, 1, 0x22, 2, 0x83e, 0,
           0x140007, 0x01000000, 0xc, 0x40000000, 1, 1, 256,
           0x140006, 0x06000001, 2, 1, 1, 4]
    body = khost.body
    profiles = body('ua_mkii_classic.h')
    for rid in (2181, 2075, 2070):
        cmd[9] = rid
        cmd[16] = 2048 if rid == 2181 else 256
        pin = classic.recipe_pin(dict(render_id=rid, scratch=[512, 288, 0],
                                     private_rows=rows, commands=cmd,
                                     resources=[module(64, 0xf00001, 0x02000000, 3),
                                                module(60, 0xf00002, 1, 2)]))
        profiles, count = re.subn(rf'({rid}, \d+, ")[0-9a-f]{{64}}', rf'\g<1>{pin}', profiles)
        assert count == 1
    monkeypatch.setattr(khost, 'body', lambda src: profiles if src == 'ua_mkii_classic.h' else body(src))
    return (driver + strips.c_words('cmd', cmd).replace('const ', '') +
             'static struct ua_plugin_private rows[] = {' +
             ','.join('{' + ','.join(map(str, r)) + '}' for r in rows) + '};\n' + r'''
#define SEND(x) ua_plugin_ioctl_instance(&dev,&file_a,(unsigned long)&(x))
static u64 caps(void)
{
    mutex_lock(&dev.lock);
    u64 bits = ua_plugin_host_ops(&dev);
    mutex_unlock(&dev.lock);
    return bits;
}
static void stop_in_service(void)
{
    assert(!timer_locked && !dma_locked && !dev.lock.held);
    assert(pos[2]!=target[2]);
    dev.audio.mkii_stops++;
    dev.audio.running_subs=2;
    dev.audio.mkii_play_stopped=true;
    on_tick=NULL;
}
''')


def test_live_virtual_lane(monkeypatch):
    swap.run(live_source(monkeypatch) + r'''
static struct ua_pool_usage held[4];
static void physical_phantom(void)
{
    assert(!timer_locked && !dma_locked && !dev.lock.held);
    dev.mixer_rb_data[0] ^= BIT(3);
    on_tick=NULL;
}
static bool lose_clock, lose_upload, unplug;
static void check_pending(void)
{
    struct ua_pool_usage usage[4];
    assert(!timer_locked && !dma_locked && !dev.lock.held);
    assert(!caps() && host.n_instances==1 && host.mkii_started && host.mkii_taps==15);
    assert(!host.fence[1] && host.mkii_writing && host.xact_count==1);
    assert(!ua_pool_read_usage(host.dsp[1].pools,usage));
    assert(!memcmp(usage,held,sizeof(held)));
    if (lose_clock)
        dev.audio.clock_lock_changes += 2;
    if (unplug) {
        dev.shutdown.counter=1;
        ua_plugin_device_lost(&dev, "test unplug during retirement");
    }
    on_tick = NULL;
}
static void relock(void)
{
    dev.audio.clock_lock_changes += 2;
    on_tick = NULL;
    on_fw_read = NULL;
}
static void interrupt_upload(void)
{
    if (dev.dsp[1].cmd.write_ptr != pos[2]) {
        /* Either lose continuity while the first upload is in flight,
         * or let it finish and refuse the next one before publication. */
        if (lose_upload)
            dev.audio.clock_lock_changes += 2;
        else
            fail_put_at=nputs;
        on_tick=NULL;
    }
}
enum { NORMAL, LATE_STOP, ALREADY_STOPPED, CLOSE, LOST_QUERY, LOST_LOOKUP,
       READ_STOP, READ_TIMEOUT, WRITE_STOP,
       PARTIAL, LOST_UPLOAD, LOST_RELEASE, REMOVAL };
static void run(int fault)
{
    const bool desktop=true;
    char pins[321];
    struct snd_pcm_runtime runtime[2] = {};
    struct snd_pcm_substream play = {&dev, 0, runtime}, rec = {&dev, 1, runtime+1};
    struct ua_plugin_instance q={.render_id=2054};
    setup();
    host.mkii_live_insert = true;
''' + insert.VIRTUAL_SETUP + r'''
    struct ua_pool_usage baseline[4], after[4];
    assert(!ua_pool_read_usage(host.dsp[1].pools,baseline));
    assert(!caps() && !ua_pcm_open(&rec) && !ua_pcm_open(&play));
    dev.audio.transport_gen = 1;
    dev.audio.transport_running = dev.audio.period_timer_running = dev.mkii_prepared = true;
    ax_control = UA_AX_CTRL_START;
    dev.audio.running_subs = 3;
    dev.mixer_rb_data[2] = 12 | (18 << 8);
    assert(caps()==3);
    /* A pending response must not be resynchronized under a live owner. */
    struct ua_board_query query={.struct_size=sizeof(query)};
    unsigned generation=dev.dsp[0].resp.gen;
    dev.dsp[0].resp.write_ptr++;
    assert(ua_plugin_ioctl_board_query(&dev,(unsigned long)&query)==-EBUSY);
    assert(!host.board_queries && !host.board_query_failures && dev.dsp[0].resp.gen==generation);
    dev.dsp[0].resp.write_ptr--;
    assert(!ua_plugin_ioctl_board_query(&dev,(unsigned long)&query) && host.board_queries==1);
    for (unsigned pass=0; pass<3; pass++) {
        uintptr_t p = (uintptr_t)cmd;
        cmd[9] = pass==1 ? 2070 : 2075;
        struct ua_plugin_instance create = {
            .struct_size=sizeof(q), .op=UA_PLUGIN_INST_CREATE,
            .flags=UA_PLUGIN_CREATE_F_STAGE | UA_PLUGIN_CREATE_F_CHAIN,
            .render_id=cmd[9], .dsp=1, .n_resources=2, .n_private=ARRAY_SIZE(rows),
            .resources=(uintptr_t)res, .privates=(uintptr_t)rows,
            .reserved={0x00200018,ARRAY_SIZE(cmd),(u32)p,(u64)p>>32,0x1200200}
        };
        unsigned sent=nbells, queries=host.board_queries;
        q=create;
        q.reserved[4]++;
        assert(SEND(q)==-EPERM && nbells==sent);
        q=create;
        bq_table[q.render_id-0x800]=1;
        assert(SEND(q)==-EACCES && caps()==3 && !host.n_instances);
        bq_table[q.render_id-0x800]=0x81000000;
        q=create;
        unsigned c=dev.dsp[1].cmd.write_ptr;
        if (fault==LOST_QUERY || fault==LOST_LOOKUP) {
            if (fault==LOST_QUERY) on_tick=relock;
            else on_fw_read=relock;
            assert(SEND(q)<0 && !host.n_instances && !caps() && uploads()==5);
            assert(host.board_query_failures==(fault==LOST_QUERY));
            break;
        }
        if (fault==PARTIAL || fault==LOST_UPLOAD) {
            lose_upload=fault==LOST_UPLOAD;
            on_tick=interrupt_upload;
            assert(SEND(q)==(lose_upload ? -ESTALE : -EBUSY) && !on_tick && !caps());
            fail_put_at=~0u;
            assert(host.n_instances==1 && host.mkii_failed && !host.mkii_started);
            struct ua_plugin_inst *orphan=list_first_entry(&host.instances,struct ua_plugin_inst,node);
            assert(!orphan->owner && orphan->placed && uploads()==6 && !host.dsp[1].releases);
            assert(orphan->res[0]->res[1].state==(lose_upload ? UA_RES_UNKNOWN : UA_RES_RESIDENT));
            assert(host.dsp[1].quarantined==lose_upload && host.dsp[1].timeouts==lose_upload);
            break;
        }
        assert(!SEND(q) && caps()==12 && host.board_queries==queries+2);
        assert_no_routes(c);
        struct ua_plugin_inst *in=owned(&file_a,&q);
        assert(in && in->mkii_profile->id==q.render_id);
        assert(in->mkii_sequence==(pass==1 ? 14u : 8u));
        assert(SEND(create)==-EBUSY && host.board_queries==queries+2);
        assert(destroy(&file_b,q.handle)==-ENOENT);
        struct ua_plugin_instance start={
            .struct_size=sizeof(q),.op=UA_PLUGIN_INST_START,.handle=q.handle,.epoch=q.epoch
        };
        u32 value;
        struct ua_plugin_instance read={
            .struct_size=sizeof(q),.op=UA_PLUGIN_INST_SERVICE,.handle=q.handle,.epoch=q.epoch,
            .reserved={0,0,0,0,1},.privates=(uintptr_t)&value
        };
        const u32 addresses[]={7,9,0x01000004,0x06000004}, expected[]={0x83e,cmd[9],0,4};
        for (unsigned j=0; j<4; j++) {
            assert(SEND(start)==-EPERM && caps()==12);
            read.reserved[0]=addresses[j];
            observed=expected[j];
            assert(!SEND(read) && value==observed);
        }
        assert(caps()==268);
        if (fault==NORMAL && pass==2) {
            assert(!destroy(&file_a,q.handle) && caps()==3);
            assert_no_routes(c);
            break;
        }
        c=dev.dsp[1].cmd.write_ptr;
        /* Even a valid confirmed startup cannot route with a mismatched
         * control-room weight, or after an unpublished ring refusal. */
        dev.dspx.bus_coef[24][0][0]=1;
        assert(!caps() && SEND(start)==-EPERM && !in->started);
        dev.dspx.bus_coef[24][0][0]=0;
        fail_put_at=nputs+1;
        assert(SEND(start)==-EBUSY && !in->started && !host.mkii_failed && caps()==268);
        fail_put_at=~0u;
        assert(!SEND(start) && caps()==12 && host.mkii_started);
        assert(slots[2][c][1]==0x00200018 && slots[2][c+1][2]==in->lease[in->n_res].base);
        if (fault==NORMAL) {
            u32 before=dev.mixer_rb_data[0];
            for (int step=0;step<2;step++) {
                on_tick=physical_phantom;
                assert(!SEND(read) && !on_tick && value==4 && caps()==12);
                assert(dev.mixer_rb_data[0]==(step ? before : (before ^ BIT(3))));
                assert(!host.mkii_failed && !host.dsp[1].quarantined);
            }
        }
        assert(!SEND(read) && value==4);
        assert(!ua_pool_read_usage(host.dsp[1].pools,held));
        c=dev.dsp[1].cmd.write_ptr;
        sent=nbells;
        if (fault==READ_STOP || fault==READ_TIMEOUT || fault==WRITE_STOP) {
            /* The same STOP invalidates every result. Only a drained
             * read can leave the DSP admitted for stopped restoration. */
            u32 values[6]={};
            read.reserved[0]=0x0600000e;
            read.reserved[4]=ARRAY_SIZE(values);
            read.privates=(uintptr_t)values;
            k_log_reset();
            on_tick=stop_in_service;
            if (fault==WRITE_STOP) {
                u32 batch[24]={};
                const u32 coeffs[]={8,0,0,0,0x3f800000,8};
                uintptr_t ptr=(uintptr_t)batch;
                for (unsigned j=0;j<6;j++) {
                    batch[4*j]=0x140004;
                    batch[4*j+1]=0x0600000e + j;
                    batch[4*j+3]=coeffs[j];
                }
                struct ua_plugin_instance edit={
                    .struct_size=sizeof(q),.op=UA_PLUGIN_INST_SERVICE,.handle=q.handle,.epoch=q.epoch,
                    .reserved={0,ARRAY_SIZE(batch),(u32)ptr,(u64)ptr>>32}
                };
                assert(SEND(edit)==-ESTALE && in->mkii_sequence==8);
            } else {
                stalled=fault==READ_TIMEOUT;
                assert(SEND(read)==(stalled ? -ETIMEDOUT : -ESTALE));
                assert(!memchr_inv(values,0,sizeof(values)));
                if (!stalled)
                    assert(pos[2]==target[2] && pos[3]==target[3] && !host.xact_count);
            }
            assert(!on_tick && host.mkii_failed && !caps() && in->placed && in->started);
            assert(host.dsp[1].quarantined==(fault!=READ_STOP));
            assert(host.dsp[1].timeouts==(fault!=READ_STOP));
            if (fault==READ_STOP) {
                assert(K_HAS("phase=retired check=streams service_read=1"));
                assert(!K_HAS("reply word") && !K_HAS("quarantined"));
            }
            assert(SEND(read)==(fault==READ_STOP ? -EBUSY : -ESTALE));
            break;
        }
        if (fault==CLOSE) {
            ua_plugin_file_release(&file_a);
            assert(host.n_instances==1 && !in->owner && !caps() && nbells==sent);
            break;
        }
        if (fault==LATE_STOP || fault==ALREADY_STOPPED) {
            if (fault==LATE_STOP) late_stop=true;
            else dev.audio.mkii_stops++;
            assert(destroy(&file_a,q.handle)==-EBUSY && nbells==sent && !caps());
            late_stop=false;
            assert(in->placed && in->started && host.mkii_started && !host.mkii_failed);
            break;
        }
        fail_put_at=nputs+2;
        assert(destroy(&file_a,q.handle)==-EBUSY && nbells==sent && caps()==12);
        fail_put_at=~0u;
        assert(in->placed && in->started && host.mkii_started && !host.mkii_failed);
        lose_clock=fault==LOST_RELEASE;
        unplug=fault==REMOVAL;
        on_tick=check_pending;
        if (unplug) {
            assert(destroy(&file_a,q.handle)==-ENODEV && !on_tick && !caps());
            assert(!host.dsp[1].owned && in->lost && !host.fence[1] && !host.mkii_writing);
            ua_plugin_file_release(&file_a);
            assert(!host.n_instances && nbells==sent+1);
            goto finish;
        }
        if (lose_clock) {
            assert(destroy(&file_a,q.handle)==-ESTALE && !on_tick && !caps());
            assert(in->placed && host.dsp[1].quarantined && host.n_instances==1);
            break;
        }
        assert(!destroy(&file_a,q.handle) && !on_tick && caps()==3 && !host.n_instances);
        assert(!host.mkii_service_gen && !host.mkii_started && !host.mkii_taps);
        assert(slots[2][c][1]==0x00200018 && !slots[2][c][2]);
        assert(slots[2][c+1][1]==0x00200018 && slots[2][c+1][2]==plain->strip[2].header);
        for (unsigned j=2;j<5;j++) assert(slots[2][c+j][1]==24);
        assert(slots[2][c+4][2]==7 && slots[2][c+4][3]==0x1ffff);
        assert(!ua_pool_read_usage(host.dsp[1].pools,after));
        assert(!memcmp(baseline,after,sizeof(after)));
        assert(SEND(read)==-ENOENT && !host.fence[1] && host.dsp[1].uploads==host.dsp[1].releases+5);
        assert(dev.audio.transport_gen==1 && dev.audio.running_subs==3 && !dev.audio.mkii_stops);
    }
    assert(dev.mixer_rb_data[2]==(12 | (18 << 8)) && direct_calls==6 && !host.dsp[0].uploads);
    dev.audio.mkii_stops++;
    dev.audio.running_subs=2;
    assert(!ua_pcm_close(&rec) && !caps());
    dev.audio.running_subs=ax_control=0;
    assert(!ua_pcm_close(&play));
    if (fault==PARTIAL)
        assert(!host.n_instances && host.dsp[1].releases==1 && !host.dsp[1].quarantined);
    if (fault==LOST_UPLOAD)
        assert(!host.n_instances && !host.dsp[1].releases && host.dsp[1].quarantined);
    if (host.n_instances) {
        unsigned c=dev.dsp[1].cmd.write_ptr;
        assert(caps()==4);
        bool uncertain=fault==LOST_RELEASE || fault==WRITE_STOP || fault==READ_TIMEOUT;
        assert(destroy(&file_a,q.handle)==(uncertain ? -ESTALE : 0));
        if (fault==READ_STOP)
            assert(slots[2][c+1][2]==plain->strip[2].header && host.dsp[1].releases==2);
    }
    assert(!caps() && !host.n_instances && ua_pcm_open(&play)==-EBUSY);
    mutex_lock(&host.mutex);
    mutex_lock(&dev.lock);
    if (fault!=LOST_RELEASE && fault!=LOST_UPLOAD && fault!=WRITE_STOP && fault!=READ_TIMEOUT)
        assert(!ua_strips_stop_mkii(&dev));
    mutex_unlock(&dev.lock);
    assert(!ua_plugin_fence_wait(&dev,1));
    mutex_unlock(&host.mutex);
finish:
    mutex_lock(&dev.lock);
    ua_strips_free(&dev);
    mutex_unlock(&dev.lock);
    cleanup();
    assert(!k_objects && !dma_live && !sleeps_locked);
}
int main(void)
{
    for (int i=NORMAL; i<=REMOVAL; i++)
        run(i);
    return 0;
}
''')


def direct_source(monkeypatch):
    # Exercise the actual direct transaction and insert gate together.
    # Only the panel snapshot, deadline and hardware remain synthetic.
    state = csrc.extract(csrc.source('ua_apollo.h'), 'struct ua_mkii_monitor_state {')
    fake = strips.HOST_FAKE
    fake = fake.replace(csrc.extract(fake, 'struct ua_mkii_monitor_state {'), state)
    monkeypatch.setattr(strips, 'HOST_FAKE', fake)
    # Observe the command that actually reached each simulated DSP.
    # This state is independent of the driver's requested-gain cache.
    fpga = swap.license.fake.FPGA
    consume = 'u32 *e = slots[c][pos[c]];'
    assert fpga.count(consume) == 1
    monkeypatch.setattr(swap.license.fake, 'FPGA', 'static u32 delivered[2][UA_BUS_COEF_BUSES][2];\n' +
                        fpga.replace(consume, consume + """
        if (e[0] == 0x001d0004) {
            assert(d < 2 && e[1] < UA_BUS_COEF_BUSES && (e[2] == 0 || e[2] == (1u << 24)));
            assert(e[1] < 2 || (e[1] >= 24 && e[1] - 24 < dev.host->mkii_virtual && !e[3]));
            delivered[d][e[1]][e[2] >> 24] = e[3];
        }"""))
    monitor = csrc.source('ua_mkii_monitor.h')
    panel = csrc.source('ua_mkii_panel.h')
    return (csrc.extract(panel, 'struct ua_mkii_observation {') + ';\n' +
            csrc.extract(panel, 'enum ua_mkii_panel_scope {') + ';\n' +
            csrc.extract(csrc.source('ua_core.c'), 'static bool ua_mkii_hold_running(') + r'''
#define mkii_controls 3
#define GENMASK(h, l) ((U32_MAX >> (31 - (h))) & (U32_MAX << (l)))
#define ua_mkii_relay_profile() ua_mkii_desktop()
#define mkii_monitor_test false
#define ua_mkii_panel_test false
#define signal_pending(t) false
#define ua_mkii_monitor_current(expiry) ((expiry)==1)
#define UA_MKII_MON_FIELDS (BIT(16) | 0xffU)
#define ua_mkii_line_ready(u) false
#define ua_mkii_preamp_failed(...) ((void)0)
static u32 panel_seq;
static int ua_mkii_panel_snapshot(struct ua_device *u, struct ua_mkii_observation *o,
                                  enum ua_mkii_panel_scope scope)
{
    const u32 *rb=u->mixer_rb_data;
    assert(u->lock.held);
    if (scope==UA_MKII_BENCH_INPUT)
        assert(u->mkii_monitor.source_busy && !u->host->mutex.held);
    else
        assert(scope==UA_MKII_MONITOR && u->host->mutex.held);
    *o=(struct ua_mkii_observation){.flags=rb[0],.monitor=rb[2],.gain=rb[3],.alt=rb[6],
                                   .seq=panel_seq,.generation=u->mixer_rb_generation};
    return 0;
}
''' + '\n'.join(csrc.extract(monitor, sig + '(') for sig in (
        'static bool ua_mkii_fields_match', 'static bool ua_mkii_matches',
        'static bool ua_mkii_current_panel', 'static void ua_mkii_hp_reset',
        'static void ua_mkii_line_reset', 'static int ua_mkii_monitor_sample',
        'static void ua_mkii_monitor_begin', 'static void ua_mkii_monitor_baseline',
        'static bool ua_mkii_lock_before_write', 'static int ua_mkii_direct_change')))


MULTI_HELPERS = r'''
static struct ua_plugin_instance lane_stage(unsigned int lane, unsigned int id)
{
    uintptr_t p=(uintptr_t)cmd;
    cmd[9]=id;
    return (struct ua_plugin_instance){
        .struct_size=sizeof(struct ua_plugin_instance), .op=UA_PLUGIN_INST_CREATE,
        .flags=UA_PLUGIN_CREATE_F_STAGE | UA_PLUGIN_CREATE_F_CHAIN,
        .render_id=id, .dsp=1, .n_resources=2, .n_private=ARRAY_SIZE(rows),
        .resources=(uintptr_t)res, .privates=(uintptr_t)rows,
        .reserved={0x00200018+lane,ARRAY_SIZE(cmd),(u32)p,(u64)p>>32,0x1200200}
    };
}
static struct ua_plugin_instance checked_start(struct ua_plugin_instance *q)
{
    struct ua_plugin_instance start={
        .struct_size=sizeof(*q), .op=UA_PLUGIN_INST_START, .handle=q->handle, .epoch=q->epoch
    };
    u32 value;
    struct ua_plugin_instance read={
        .struct_size=sizeof(*q), .op=UA_PLUGIN_INST_SERVICE, .handle=q->handle, .epoch=q->epoch,
        .reserved={0,0,0,0,1}, .privates=(uintptr_t)&value
    };
    const u32 addresses[]={7,9,0x01000004,0x06000004}, expected[]={0x83e,q->render_id,0,4};
    for (unsigned j=0; j<4; j++) {
        assert(SEND(start)==-EPERM && caps()==12);
        read.reserved[0]=addresses[j];
        observed=expected[j];
        assert(!SEND(read) && value==observed);
    }
    assert(caps()==268);
    return start;
}
static void confirm(struct ua_plugin_instance *q)
{
    struct ua_plugin_instance start=checked_start(q);
    unsigned c=dev.dsp[1].cmd.write_ptr;
    assert(!SEND(start) && caps()==(host.n_instances==host.mkii_virtual ? 12 : 15));
    assert(slots[2][c][1]==q->reserved[0] && slots[2][c+1][1]==q->reserved[0]);
    assert(slots[2][c+1][2]==owned(&file_a,q)->lease[q->n_resources].base);
    for (unsigned i=2;i<5;i++)
        assert(slots[2][c+i][1]==(q->reserved[0]&0xffff));
}
static void check_tap(struct ua_plugin_instance *q)
{
    struct ua_plugin_inst *in=owned(&file_a,q);
    u32 value;
    struct ua_plugin_instance read={
        .struct_size=sizeof(*q), .op=UA_PLUGIN_INST_SERVICE, .handle=q->handle, .epoch=q->epoch,
        .reserved={0x06000004,0,0,0,1}, .privates=(uintptr_t)&value
    };
    unsigned c=dev.dsp[1].cmd.write_ptr;
    observed=4;
    assert(!SEND(read) && value==4);
    assert(slots[2][c][1]==in->lease[in->n_res+6].base+4);
}
'''


DIRECT_HELPERS = r'''
/* Model all CR publication on both fake command rings. The
 * driver caches each requested gain even if the second side fails. */
static int send_side(struct ua_device *u, u32 bus, u32 side, u32 gain)
{
    int ret=0;
    if (u->audio.transport_running) {
        assert(host.mutex.held && dma_locked && timer_locked);
        assert(ua_strips_mkii_monitor(u)==-EINPROGRESS);
    }
    for (unsigned i=0;i<2;i++) {
        struct ua_dsp_ring *r=&u->dsp[1-i].cmd;
        if (ua_dsp_ring_put_words(u,r,0x001d0004,bus,side<<24,gain))
            ret=-ENOSPC;
        else
            ua_dsp_ring_doorbell(u,r,r->reg_base);
    }
    return ret;
}
static void check_gains(unsigned mask)
{
    assert(pos[0]==target[0] && pos[2]==target[2]);
    for (unsigned d=0;d<2;d++)
        for (unsigned side=0;side<2;side++) {
            for (unsigned i=0;i<2;i++)
                assert(delivered[d][i][side]==((mask & BIT(i)) ? UA_MKII_CENTER_GAIN : 0));
            for (unsigned i=0;i<host.mkii_virtual;i++)
                assert(!delivered[d][24+i][side]);
        }
}
static void direct(unsigned input, bool on)
{
    unsigned before=direct_calls, mask=dev.mkii_monitor.direct_mask, sent=nbells;
    assert(!ua_mkii_direct_change(&dev,input,on,1,++dev.mixer_rb_generation));
    assert(direct_calls==before+2 && !dev.mkii_monitor.direct_busy && nbells==sent+4);
    check_gains(mask ^ BIT(input));
    mutex_lock(&dev.lock);
    assert(ua_strips_mkii_monitor(&dev)==(int)(mask ^ BIT(input)));
    mutex_unlock(&dev.lock);
}
static void direct_session(unsigned lanes, struct snd_pcm_substream *rec, struct snd_pcm_substream *play)
{
    const bool desktop=true;
    char pins[321];
    struct ua_plugin_instance q={.render_id=2054};
    setup();
    live_send=send_side;
    /* Require both rings to deliver cold zeros for every retained strip. */
    memset(delivered,0xff,sizeof(delivered));
    host.mkii_live_insert=true;
    host.mkii_virtual=lanes;
    host.mkii_live_direct=true;
''' + insert.VIRTUAL_SETUP + r'''
    assert(!caps() && !ua_pcm_open(rec) && !ua_pcm_open(play));
    dev.audio.transport_gen=1;
    dev.audio.transport_running=dev.audio.period_timer_running=dev.mkii_prepared=true;
    ax_control=UA_AX_CTRL_START;
    dev.audio.running_subs=3;
    dev.mixer_rb_data[2]=12 | (18 << 8);
    assert(caps()==3);
    dev.mkii_monitor.runtime_started=true;
    check_gains(0);
}
'''


def test_direct_with_running_inserts(monkeypatch):
    swap.run(live_source(monkeypatch) + direct_source(monkeypatch) + MULTI_HELPERS + DIRECT_HELPERS + r'''
static void relock_during_send(void)
{
    assert(host.mutex.held && !dev.lock.held && !timer_locked && !dma_locked);
    assert(dev.mkii_monitor.direct_busy && pos[2]!=target[2]);
    dev.audio.clock_lock_changes+=2;
    on_tick=NULL;
}
enum fault { CLEAN, PARTIAL, RELOCK, STOP };
static void run(unsigned count, enum fault fault)
{
    struct snd_pcm_runtime runtime[2] = {};
    struct snd_pcm_substream play = {&dev, 0, runtime}, rec = {&dev, 1, runtime+1};
    struct ua_plugin_instance lane[4];
    direct_session(count,&rec,&play);
    bq_table[2075-0x800]=0x81000000;
    for (unsigned i=0;i<count;i++) {
        lane[i]=lane_stage(i,2075);
        assert(!SEND(lane[i]));
        confirm(&lane[i]);
    }
    for (unsigned i=0;i<count;i++) {
        unsigned sent=nbells;
        dev.dspx.bus_coef[24+i][0][1]=1;
        assert(!caps() && ua_mkii_direct_change(&dev,0,true,1,++dev.mixer_rb_generation)<0);
        assert(nbells==sent && !dev.mkii_monitor.invalid);
        dev.dspx.bus_coef[24+i][0][1]=0;
    }
    for (unsigned i=0;i<2;i++) {
        direct(i,true);
        assert(caps()==12 && host.n_instances==count);
        for (unsigned j=0;j<count;j++) check_tap(&lane[j]);
        direct(i,false);
    }
    k_log_reset();
    unsigned sent=nbells;
    if (fault!=CLEAN) {
        /* Start from off. Even a failed enable can produce sound while
         * the confirmed software mask remains zero. */
        if (fault==RELOCK) on_tick=relock_during_send;
        if (fault==STOP) on_tick=stop_in_service;
        if (fault==PARTIAL) fail_put_at=nputs+1;
        assert(ua_mkii_direct_change(&dev,0,true,1,++dev.mixer_rb_generation)==-EIO);
        fail_put_at=~0u;
        fpga_tick();
        assert(!on_tick && !dev.mkii_monitor.direct_mask && dev.mkii_monitor.direct_failed);
        assert(!caps() && host.mkii_failed && host.dsp[0].quarantined && host.dsp[1].quarantined);
        assert(nbells==sent+(fault==PARTIAL ? 1 : 4));
        if (fault==PARTIAL) {
            assert(delivered[1][0][0]==UA_MKII_CENTER_GAIN && !delivered[1][0][1]);
            assert(!delivered[0][0][0] && !delivered[0][0][1]);
        } else {
            check_gains(1);
        }
        sent=nbells;
    }
    dev.audio.mkii_stops++;
    dev.audio.running_subs=2;
    assert(!ua_pcm_close(&rec));
    dev.audio.running_subs=ax_control=0;
    assert(!ua_pcm_close(&play));
    ua_plugin_file_release(&file_a);
    assert(!host.n_instances);
    if (fault==CLEAN) {
        mutex_lock(&host.mutex);
        mutex_lock(&dev.lock);
        assert(!ua_strips_stop_mkii(&dev));
        mutex_unlock(&dev.lock);
        assert(!ua_plugin_fence_wait(&dev,1));
        mutex_unlock(&host.mutex);
        check_gains(0);
        assert(!K_HAS("physical monitoring may still be on"));
    } else {
        dev.shutdown.counter=1;
        ua_plugin_device_lost(&dev,"test physical removal");
        assert(nbells==sent && !host.dsp[1].releases && K_HAS("physical monitoring may still be on"));
    }
    mutex_lock(&dev.lock);
    ua_strips_free(&dev);
    mutex_unlock(&dev.lock);
    cleanup();
    assert(!k_objects && !dma_live && !sleeps_locked);
}
int main(void)
{
    for (unsigned n=1;n<=4;n*=2)
        for (int fault=CLEAN;fault<=STOP;fault++)
            run(n,fault);
    return 0;
}
''')


def test_dual_virtual_lanes(monkeypatch):
    swap.run(live_source(monkeypatch) + direct_source(monkeypatch) + MULTI_HELPERS + DIRECT_HELPERS + r'''
/* Even without a last module hold, restoring a routed strip needs
 * a real command and must keep both owners until POSITION advances. */
static void check_dual_restore(void)
{
    struct ua_plugin_inst *in;
    assert(!caps() && host.mkii_writing && !host.fence[1] && host.xact_count==1);
    assert(host.n_instances==2 && !host.dsp[1].releases);
    list_for_each_entry(in,&host.instances,node)
        assert(in->placed && in->started && in->owner==&file_a && in->mkii_taps==15);
    on_tick=NULL;
}
enum finish { RETIRE_LIVE, QUIESCE, STOP_IN_SERVICE, OWNER_LOST, SEND_FAILED };
static void exercise_dual(unsigned int first, enum finish finish)
{
    struct snd_pcm_runtime runtime[2] = {};
    struct snd_pcm_substream play = {&dev, 0, runtime}, rec = {&dev, 1, runtime+1};
    direct_session(2,&rec,&play);
    struct ua_pool_usage baseline[4], one[4], after[4];
    assert(!ua_pool_read_usage(host.dsp[1].pools,baseline));
    const unsigned counts[]={5,12,2,18};
    for (unsigned i=0;i<4;i++) assert(baseline[i].unique_allocations==counts[i]);
    unsigned baseline_calls=direct_calls, initial_bells=nbells;
    host.board_query_failures++;
    assert(ua_mkii_direct_change(&dev,first,true,1,++dev.mixer_rb_generation)<0);
    assert(direct_calls==baseline_calls && initial_bells==nbells && !dev.mkii_monitor.invalid);
    host.board_query_failures--;
    direct(first,true);
    assert(caps()==3);
    dev.mkii_monitor.direct_busy=true;
    assert(!caps());
    dev.mkii_monitor.direct_busy=false;
    dev.dspx.bus_coef[first][0][0]=0;
    assert(!caps());
    dev.dspx.bus_coef[first][0][0]=UA_MKII_CENTER_GAIN;
    assert(caps()==3);
    for (unsigned i=0;i<2;i++) {
        dev.audio.chan_map[i].slot[5]^=1;
        assert(!caps());
        dev.audio.chan_map[i].slot[5]^=1;
        dev.dspx.bus_coef[25][0][i]=1;
        assert(!caps());
        dev.dspx.bus_coef[25][0][i]=0;
    }
    struct ua_plugin_instance a=lane_stage(first,2075), b=lane_stage(first^1,2075), bad=lane_stage(2,2075);
    assert(SEND(bad)==-EPERM && !host.board_queries);
    bq_table[2075-0x800]=0x81000000;
    assert(!SEND(a) && host.board_queries==1 && caps()==12);
    assert(SEND(b)==-EBUSY && host.board_queries==1);
    confirm(&a);
    direct(first^1,true);
    assert(dev.mkii_monitor.direct_mask==3 && caps()==15);
    dev.dspx.bus_coef[24][0][1]=1;
    assert(!caps());
    dev.dspx.bus_coef[24][0][1]=0;
    struct ua_plugin_inst *left=owned(&file_a,&a);
    assert(!ua_pool_read_usage(host.dsp[1].pools,one));
    bad=lane_stage(first,2075);
    assert(SEND(bad)==-EBUSY && host.board_queries==1);
    assert(ua_plugin_ioctl_instance(&dev,&file_b,(unsigned long)&b)==-EBUSY && host.board_queries==1);
    bq_table[2075-0x800]=1;
    assert(SEND(b)==-EACCES && caps()==15 && host.board_queries==2);
    b=lane_stage(first^1,2075);
    bq_table[2075-0x800]=0x81000000;
    unsigned tx=host.dsp[1].tx_xacts;
    assert(!SEND(b) && host.dsp[1].tx_xacts==tx+2 && host.board_queries==3);
    check_tap(&a);
    assert(caps()==12 && left->mkii_taps==15 && !owned(&file_a,&b)->mkii_taps);
    unsigned sent=nbells;
    assert(!destroy(&file_a,b.handle) && nbells==sent && caps()==15);
    assert(!ua_pool_read_usage(host.dsp[1].pools,after) && !memcmp(one,after,sizeof(one)));
    assert(host.dsp[1].uploads==7 && !host.dsp[1].releases);
    b=lane_stage(first^1,2075);
    fail_put_at=nputs+4;
    assert(SEND(b)==-EBUSY && caps()==15 && !host.mkii_failed && host.board_queries==4);
    fail_put_at=~0u;
    assert(!ua_pool_read_usage(host.dsp[1].pools,after) && !memcmp(one,after,sizeof(one)));
    b=lane_stage(first^1,2075);
    assert(!SEND(b) && host.board_queries==5 && caps()==12);
    struct ua_plugin_inst *right=owned(&file_a,&b);
    for (unsigned i=0;i<left->n_res;i++)
        assert(left->res[i]==right->res[i] && left->lease[i].base==right->lease[i].base);
    for (unsigned i=left->n_res;i<left->n_res+left->n_priv;i++)
        assert(left->lease[i].base!=right->lease[i].base);
    confirm(&b);
    assert(caps()==12 && uploads()==7 && host.n_instances==2);
    check_tap(&a);
    check_tap(&b);
    bad=lane_stage(first,2075);
    assert(SEND(bad)==-EBUSY && host.board_queries==5);
    if (finish==QUIESCE) {
        /* The worker has ended parameter service but still owns both
         * plug-ins and running streams while Console clears the sends. */
        direct(0,false);
        direct(1,false);
        assert(caps()==12 && !dev.mkii_monitor.direct_mask);
    } else if (finish==SEND_FAILED) {
        sent=nbells;
        fail_put_at=nputs+2;
        assert(ua_mkii_direct_change(&dev,first,false,1,++dev.mixer_rb_generation)==-EIO);
        assert(dev.mkii_monitor.direct_failed && dev.mkii_monitor.invalid && !caps());
        assert(!dev.dspx.bus_coef[first][0][0] && !dev.dspx.bus_coef[first][0][1]);
        assert(nbells==sent+2 && dev.mkii_monitor.direct_mask==3);
        fail_put_at=~0u;
        fpga_tick();
        assert(host.mkii_failed && host.dsp[0].quarantined && host.dsp[1].quarantined);
        for (unsigned d=0;d<2;d++) {
            assert(!delivered[d][first][0]);
            assert(delivered[d][first][1]==UA_MKII_CENTER_GAIN);
        }
        assert(ua_mkii_direct_change(&dev,first,false,1,++dev.mixer_rb_generation)<0);
        assert(nbells==sent+2 && !host.dsp[1].releases);
    } else if (finish==OWNER_LOST) {
        sent=nbells;
        ua_plugin_file_release(&file_a);
        assert(!caps() && nbells==sent && !left->owner && !right->owner);
        assert(host.mkii_failed && dev.audio.running_subs==3);
        assert(ua_mkii_direct_change(&dev,first,false,1,++dev.mixer_rb_generation)<0);
        assert(nbells==sent && dev.mkii_monitor.direct_mask==3);
        for (unsigned d=0;d<2;d++)
            assert(delivered[d][first][0] && delivered[d][first][1]);
    } else if (finish==STOP_IN_SERVICE) {
        u32 value=0;
        struct ua_plugin_instance read={
            .struct_size=sizeof(read), .op=UA_PLUGIN_INST_SERVICE, .handle=b.handle, .epoch=b.epoch,
            .reserved={0x06000004,0,0,0,1}, .privates=(uintptr_t)&value
        };
        on_tick=stop_in_service;
        assert(SEND(read)==-ESTALE && !on_tick && !value && !caps());
        assert(host.mkii_failed && left->started && right->started && !host.dsp[1].quarantined);
    } else {
        unsigned c=dev.dsp[1].cmd.write_ptr;
        fail_put_at=nputs+2;
        sent=nbells;
        assert(destroy(&file_a,a.handle)==-EBUSY && nbells==sent && caps()==12);
        fail_put_at=~0u;
        assert(left->started && right->started);
        k_log_reset();
        on_tick=check_dual_restore;
        assert(!destroy(&file_a,a.handle) && !on_tick && caps()==15);
        char event[96];
        snprintf(event,sizeof(event),"plug-in host: instance %u retired on DSP input %u",a.handle,24+first);
        assert(K_HAS("teardown consumed: 0 stops, 0 releases") && K_HAS(event));
        assert(strstr(k_log,"teardown consumed")<strstr(k_log,event));
        assert(slots[2][c][1]==0x00200018+first && slots[2][c+1][2]==plain->strip[first+2].header);
        assert(right->started && right->mkii_taps==15 && !host.dsp[1].releases);
        assert(destroy(&file_a,a.handle)==-ENOENT);
        check_tap(&b);
        direct(first,false);
        assert(caps()==15);
        a=lane_stage(first,2070);
        bq_table[2070-0x800]=0x81000000;
        assert(!SEND(a) && caps()==12);
        confirm(&a);
        assert(right->mkii_sequence==8 && owned(&file_a,&a)->mkii_sequence==14);
        check_tap(&b);
        check_tap(&a);
        assert(!destroy(&file_a,b.handle) && caps()==15 && !host.dsp[1].releases);
        assert(!destroy(&file_a,a.handle) && caps()==3 && host.dsp[1].releases==2);
        /* Service quiescent, both PCMs still running. No board query
         * or allocation is necessary to silence the last physical send. */
        host.board_query_failures++;
        assert(!caps());
        direct(first^1,false);
        host.board_query_failures--;
        assert(!dev.mkii_monitor.direct_mask && caps()==3);
        assert(!ua_pool_read_usage(host.dsp[1].pools,after) && !memcmp(baseline,after,sizeof(after)));
    }
    k_log_reset();
    if (finish!=RETIRE_LIVE) {
        assert(dev.mkii_monitor.direct_mask==(finish==QUIESCE ? 0u : 3u) && !host.dsp[1].releases);
        assert(host.n_instances==2 && host.dsp[1].quarantined==(finish==SEND_FAILED));
    }
    dev.audio.mkii_stops++;
    dev.audio.running_subs=2;
    assert(!ua_pcm_close(&rec) && !caps());
    dev.audio.running_subs=ax_control=0;
    assert(!ua_pcm_close(&play));
    if (finish==SEND_FAILED) {
        /* Neither PCM close nor a file release proves physical silence.
         * The quarantined host must not issue a restore or a release. */
        ua_plugin_file_release(&file_a);
        assert(!host.n_instances && nbells==sent+2 && !host.dsp[1].releases);
        assert(delivered[0][first][1] && delivered[1][first][1]);
        dev.shutdown.counter=1;
        ua_plugin_device_lost(&dev,"test physical removal");
        assert(nbells==sent+2 && !dev.mkii_monitor.direct_mask);
        assert(delivered[0][first][1] && delivered[1][first][1]);
        assert(K_HAS("physical monitoring may still be on"));
        goto finish;
    }
    if (finish!=RETIRE_LIVE && finish!=OWNER_LOST) {
        unsigned c=dev.dsp[1].cmd.write_ptr;
        assert(caps()==4 && !destroy(&file_a,b.handle) && caps()==4 && !host.dsp[1].releases);
        assert(slots[2][c+1][2]==plain->strip[2+(first^1)].header);
        c=dev.dsp[1].cmd.write_ptr;
        assert(!destroy(&file_a,a.handle) && slots[2][c+1][2]==plain->strip[2+first].header);
    }
    assert(!caps() && !host.n_instances && host.dsp[1].releases==2 && !host.dsp[1].quarantined);
    assert(!ua_pool_read_usage(host.dsp[1].pools,after) && !memcmp(baseline,after,sizeof(after)));
    mutex_lock(&host.mutex);
    mutex_lock(&dev.lock);
    assert(!ua_strips_stop_mkii(&dev));
    mutex_unlock(&dev.lock);
    assert(!ua_plugin_fence_wait(&dev,1));
    mutex_unlock(&host.mutex);
    assert(host.dsp[1].stops==4 && host.dsp[1].releases==7 && !host.fence[1]);
    assert(!dev.mkii_monitor.direct_mask);
    for (unsigned i=0;i<2;i++)
        assert(!dev.dspx.bus_coef[i][0][0] && !dev.dspx.bus_coef[i][0][1]);
    /* PCM close, insert retirement and consumed strip stops cannot
     * substitute for an explicit off transaction during duplex. */
    bool interrupted=finish==STOP_IN_SERVICE || finish==OWNER_LOST;
    check_gains(interrupted ? 3 : 0);
    assert(K_HAS("physical monitoring may still be on")==interrupted);
finish:
    mutex_lock(&dev.lock);
    ua_strips_free(&dev);
    mutex_unlock(&dev.lock);
    cleanup();
    assert(!k_objects && !dma_live && !sleeps_locked);
}
int main(void)
{
    exercise_dual(0,RETIRE_LIVE);
    exercise_dual(1,RETIRE_LIVE);
    exercise_dual(1,QUIESCE);
    exercise_dual(1,STOP_IN_SERVICE);
    exercise_dual(0,OWNER_LOST);
    exercise_dual(0,SEND_FAILED);
    return 0;
}
''')


def test_four_virtual_lanes(monkeypatch):
    swap.run(live_source(monkeypatch) + MULTI_HELPERS + r'''
enum four_case { REPLACE, ORPHAN, STAGED_CLOCK, START_TIMEOUT, RETIRE_STOP };
static void four(enum four_case fault)
{
    const bool quarantine=fault==START_TIMEOUT || fault==RETIRE_STOP;
    const bool desktop=true;
    char pins[321];
    struct snd_pcm_runtime runtime[2] = {};
    struct snd_pcm_substream play = {&dev, 0, runtime}, rec = {&dev, 1, runtime+1};
    struct ua_plugin_instance q={.render_id=2054}, lanes[4];
    setup();
    host.mkii_live_insert=true;
    host.mkii_virtual=4;
''' + insert.VIRTUAL_SETUP + r'''
    struct ua_pool_owner *pools=host.dsp[1].pools;
    struct ua_pool_usage baseline[4], after[4], before[4];
    assert(!ua_pool_read_usage(pools,baseline));
    const unsigned counts[]={5,16,2,26};
    for (unsigned i=0;i<4;i++) assert(baseline[i].unique_allocations==counts[i]);
    assert(!caps() && !ua_pcm_open(&rec) && !ua_pcm_open(&play));
    dev.audio.transport_gen=1;
    dev.audio.transport_running=dev.audio.period_timer_running=dev.mkii_prepared=true;
    ax_control=UA_AX_CTRL_START;
    dev.audio.running_subs=3;
    dev.mixer_rb_data[2]=12 | (18 << 8);
    assert(caps()==3);
    for (unsigned i=0;i<2;i++) {
        struct ua_chan_map *map=&dev.audio.chan_map[i];
        for (unsigned j=0;j<map->channels;j++) {
            map->slot[j]^=1;
            assert(!caps());
            map->slot[j]^=1;
            map->ch_id[j]^=1;
            assert(!caps());
            map->ch_id[j]^=1;
        }
        for (unsigned j=24;j<28;j++) {
            dev.dspx.bus_coef[j][0][i]=1;
            assert(!caps());
            dev.dspx.bus_coef[j][0][i]=0;
        }
    }
    const u32 invalid[]={0x00200017,0x0020001c,0x001b001a,0x00190018,0x0021001b};
    for (unsigned i=0;i<ARRAY_SIZE(invalid);i++) {
        q=lane_stage(0,2075);
        q.reserved[0]=invalid[i];
        assert(SEND(q)==-EPERM && !host.board_queries);
    }
    /* A mono BX 20 profile cannot run on the four-lane desktop. */
    q=lane_stage(3,2181);
    cmd[16]=2048;
    bq_table[2181-0x800]=0x81000000;
    assert(SEND(q)==-EPERM && !host.board_queries);
    cmd[16]=256;
    bq_table[2075-0x800]=bq_table[2070-0x800]=0x81000000;
    const unsigned order[]={3,0,2,1};
    for (unsigned i=0;i<4;i++) {
        unsigned lane=order[i];
        if (i==3) {
            /* Force allocation failure after shared module and private row
             * claims. All earlier handles must keep their leases and taps. */
            struct ua_pool_lease filler;
            assert(!ua_pool_read_usage(pools,before));
            assert(!ua_pool_reserve(pools,3,before[3].largest_request_words,&filler,false,&filler));
            unsigned tx=host.dsp[1].tx_xacts;
            q=lane_stage(lane,2075);
            unsigned admitted=host.admitted, queries=host.board_queries;
            assert(SEND(q)==-EDQUOT && host.dsp[1].tx_xacts==tx && caps()==15);
            assert(host.admitted==admitted+1 && host.board_queries==queries+1 && !q.handle);
            assert(!ua_pool_release(pools,&filler));
            assert(!ua_pool_read_usage(pools,after) && !memcmp(before,after,sizeof(before)));
        }
        lanes[lane]=lane_stage(lane,2075);
        assert(!SEND(lanes[lane]) && caps()==12 && host.n_instances==i+1);
        unsigned queries=host.board_queries;
        q=lane_stage((lane+1)%4,2075);
        assert(SEND(q)==-EBUSY && host.board_queries==queries);
        for (unsigned j=0;j<i;j++)
            check_tap(&lanes[order[j]]);
        assert(!owned(&file_a,&lanes[lane])->mkii_taps);
        if (i==3 && (fault==STAGED_CLOCK || fault==START_TIMEOUT)) {
            struct ua_plugin_instance start=checked_start(&lanes[lane]);
            assert(!ua_pool_read_usage(pools,before));
            unsigned sent=nbells;
            if (fault==STAGED_CLOCK) {
                /* A lock loss and recovery invalidates this generation.
                 * The fourth handle remains staged and never routes. */
                dev.audio.clock_lock_changes+=2;
                assert(SEND(start)==-EPERM && nbells==sent);
                assert(!owned(&file_a,&lanes[lane])->started);
            } else {
                stalled=true;
                assert(SEND(start)==-ETIMEDOUT && nbells==sent+1);
                stalled=false;
                assert(host.mkii_failed && host.dsp[1].timeouts==1);
                assert(owned(&file_a,&lanes[lane])->started);
            }
            break;
        }
        confirm(&lanes[lane]);
        q=lane_stage(lane,2075);
        assert(SEND(q)==-EBUSY && host.board_queries==queries);
    }
    assert(host.n_instances==4 && uploads()==7);
    if (fault!=STAGED_CLOCK && fault!=START_TIMEOUT) assert(caps()==12);
    if (fault==RETIRE_STOP) {
        assert(!ua_pool_read_usage(pools,before));
        on_tick=stop_in_service;
        assert(destroy(&file_a,lanes[3].handle)==-ESTALE && !on_tick && host.mkii_failed);
    }
    if (fault>=STAGED_CLOCK) {
        /* Until both PCMs close, no peer or shared module can be reclaimed,
         * even if a published START or retirement is unproven. */
        assert(!caps() && host.dsp[1].quarantined==quarantine);
        unsigned sent=nbells;
        for (unsigned j=0;j<4;j++) {
            struct ua_plugin_inst *in=owned(&file_a,&lanes[j]);
            assert(in && in->placed && in->mkii_taps==15);
            assert(in->started==(fault!=STAGED_CLOCK || j!=order[3]));
            assert(destroy(&file_a,lanes[j].handle)==-EBUSY);
        }
        assert(nbells==sent && host.n_instances==4 && !host.dsp[1].releases);
        assert(!ua_pool_read_usage(pools,after) && !memcmp(before,after,sizeof(before)));
    } else if (fault==ORPHAN) {
        unsigned sent=nbells;
        ua_plugin_file_release(&file_a);
        assert(!caps() && nbells==sent && host.n_instances==4);
    } else {
        for (unsigned lane=0;lane<4;lane++) {
            unsigned c=dev.dsp[1].cmd.write_ptr;
            assert(!destroy(&file_a,lanes[lane].handle) && caps()==15);
            assert(slots[2][c][1]==0x00200018+lane);
            assert(slots[2][c+1][2]==plain->strip[2+lane].header);
            for (unsigned j=0;j<4;j++)
                if (lane!=j) check_tap(&lanes[j]);
            q=lane_stage(lane,2070);
            assert(ua_plugin_ioctl_instance(&dev,&file_b,(unsigned long)&q)==-EBUSY);
            assert(!SEND(q) && caps()==12 && q.handle!=lanes[lane].handle);
            assert(destroy(&file_a,lanes[lane].handle)==-ENOENT);
            confirm(&q);
            lanes[lane]=q;
        }
        assert(!host.dsp[1].releases && uploads()==7);
        for (unsigned i=0;i<4;i++) {
            assert(!destroy(&file_a,lanes[order[i]].handle));
            assert(caps()==(i==3 ? 3 : 15) && host.dsp[1].releases==(i==3 ? 2 : 0));
        }
    }
    dev.audio.mkii_stops++;
    dev.audio.running_subs=2;
    assert(!ua_pcm_close(&rec) && !caps());
    dev.audio.running_subs=ax_control=0;
    if (fault>=STAGED_CLOCK) {
        assert(host.n_instances==4 && !host.dsp[1].releases);
        assert(!ua_pool_read_usage(pools,after) && !memcmp(before,after,sizeof(before)));
    }
    assert(!ua_pcm_close(&play));
    if (fault>=STAGED_CLOCK) {
        unsigned sent=nbells;
        for (unsigned i=0;i<4;i++) {
            assert(caps()==4);
            assert(destroy(&file_a,lanes[order[i]].handle)==(quarantine ? -ESTALE : 0));
        }
        if (quarantine) {
            assert(nbells==sent && host.dsp[1].quarantined && !host.dsp[1].releases);
            assert(!host.n_instances && !caps() && !ua_plugin_dsp_admitted(&dev,1));
            goto finish;
        }
    }
    assert(!caps() && !host.n_instances && !host.dsp[1].quarantined && host.dsp[1].releases==2);
    assert(!ua_pool_read_usage(pools,after) && !memcmp(baseline,after,sizeof(baseline)));
    mutex_lock(&host.mutex);
    mutex_lock(&dev.lock);
    assert(!ua_strips_stop_mkii(&dev));
    mutex_unlock(&dev.lock);
    assert(!ua_plugin_fence_wait(&dev,1));
    mutex_unlock(&host.mutex);
    assert(host.dsp[1].stops==6 && host.dsp[1].releases==7);
    assert(ua_pool_owner_idle(pools) && ua_pool_owner_idle(host.dsp[0].pools));
finish:
    mutex_lock(&dev.lock);
    ua_strips_free(&dev);
    mutex_unlock(&dev.lock);
    cleanup();
    assert(!k_objects && !dma_live && !sleeps_locked);
}
int main(void)
{
    for (int fault=REPLACE; fault<=RETIRE_STOP; fault++) four(fault);
    return 0;
}
''')


def test_live_receipt_diagnostics(monkeypatch):
    """Same nine commands and no replies, with one guard lost either side of the doorbell."""
    # Move the epoch only when the lock is reacquired after successful retirement.
    monkeypatch.setattr(swap.license.fake, 'FPGA', swap.license.fake.FPGA + r'''
static struct ua_xact *bump_after;
static void test_lock(struct mutex *lock)
{
    mutex_lock(lock);
    if (lock==&dev.lock && bump_after && bump_after->state==UA_XACT_RETIRED) {
        host.epoch++;
        bump_after=NULL;
    }
}
#define mutex_lock(l) test_lock(l)
''')
    swap.run(live_source(monkeypatch) + direct_source(monkeypatch) + MULTI_HELPERS + DIRECT_HELPERS + r'''
static unsigned fault;
static const char *reasons[] = {
    "panel_freshness", "panel_clock", "io_layout", "strips", "transport", "stop",
    "streams", "link", "ax_control", "dma_busy", "locked_stop", "period_timer",
    "panel_volume", "pcm_failed", "ax_fault", "panel", "channel_map", "host_failed",
    "io_geometry", "strips_live", "epoch", "cmd_generation", "epoch"
};
static void inject(void)
{
    assert(!timer_locked && !dma_locked);
    switch (fault) {
    case 0: fresh=false; break;
    case 1: dev.audio.clock_lock_changes++; break;
    case 2: dev.audio.io_layout_stale=true; break;
    case 3: dev.mkii_monitor.direct_busy=true; break;
    case 4: dev.audio.transport_gen++; break;
    case 5: dev.audio.mkii_stops++; break;
    case 6: dev.audio.running_subs=2; break;
    case 7: insert_link=false; break;
    case 8: ax_control |= BIT(7); break;
    case 9: dma_busy=true; break;
    case 10: late_stop=true; break;
    case 11: dev.audio.period_timer_running=false; break;
    case 12: dev.mixer_rb_data[2]=193; break;
    case 13: dev.mkii_pcm_failed=true; break;
    case 14: dev.audio.ax_fault_latch=true; break;
    case 15: dev.mixer_rb_data[6] |= BIT(28); break; /* ALT */
    case 16: dev.audio.chan_map[0].slot[2]++; break;
    case 17: host.mkii_failed=true; break;
    case 18: dev.audio.io_desc_bad[0]=true; break;
    case 19: plain->state=0; break;
    case 20: host.epoch++; break;
    case 21: dev.dsp[1].cmd.gen++; break;
    }
    on_tick=NULL;
}
static void run(bool posted)
{
    struct snd_pcm_runtime runtime[2] = {};
    struct snd_pcm_substream play = {&dev, 0, runtime}, rec = {&dev, 1, runtime+1};
    fresh=insert_link=true;
    dma_busy=late_stop=false;
    direct_session(4,&rec,&play);
    assert(!ua_mkii_line_parked(dev.mixer_rb_data[2]));
    pos[2]=target[2]=dev.dsp[1].cmd.write_ptr=dev.dsp[1].cmd.hw_pos=567;
    pos[3]=target[3]=dev.dsp[1].resp.write_ptr=dev.dsp[1].resp.hw_pos=310;
    struct ua_xact *x=ua_xact_alloc(1,0);
    x->epoch=host.epoch;
    ua_mkii_bind_live(&host,x);
    for (unsigned i=0;i<9;i++) ua_xact_inline(x,0,0,0,0);
    unsigned sent=nbells;
    k_log_reset();
    mutex_lock(&host.mutex);
    if (fault==22) bump_after=x;
    else if (posted) on_tick=inject;
    else inject();
    assert(ua_xact_run(&dev,x,UA_XACT_WAIT_MS)==(posted ? -ESTALE : -EBUSY));
    assert(!bump_after && !on_tick && !dma_locked && !timer_locked && nbells==sent+posted);
    assert(host.dsp[1].quarantined==posted && host.dsp[1].timeouts==posted);
    assert(x->check.reason && !strcmp(x->check.reason,reasons[fault]));
    if (!posted) {
        assert(x->state==UA_XACT_MAPPED && !K_HAS("stale transaction"));
        assert(dev.dsp[1].cmd.write_ptr==567 && pos[2]==567);
    } else if (fault==20 || fault==21) {
        assert(x->state==UA_XACT_PUBLISHED && K_HAS("phase=poll check="));
    } else {
        assert(x->state==UA_XACT_RETIRED && K_HAS("phase=retired check="));
        assert(K_HAS("9 entries, 0 replies") && K_HAS("cmd end 576 pos 576, resp end 0 pos 310"));
        if (fault==8) assert(K_HAS("value=0x0000008f"));
    }
    if (posted) assert(K_HAS(reasons[fault]));
    assert(K_HAS("sample_dsp=")==(posted && fault==8));
    locked_done(x);
    assert(host.xact_count==(fault==21) && !host.xact_waiting);
    if (fault==21) ua_xact_fini(&dev,true); /* Reset made DMA quiet. */
    mutex_unlock(&host.mutex);
    mutex_lock(&dev.lock);
    ua_strips_free(&dev);
    mutex_unlock(&dev.lock);
    cleanup();
    assert(!k_objects && !dma_live && !sleeps_locked);
}
int main(void)
{
    for (fault=0;fault<ARRAY_SIZE(reasons);fault++) {
        if (fault<20) run(false);
        run(true);
    }
    return 0;
}
''')
