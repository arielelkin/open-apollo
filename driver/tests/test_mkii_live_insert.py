# SPDX-License-Identifier: GPL-2.0-only
"""Sequential, single-lane desktop operation on the fake DUO and PCM callbacks."""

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


def test_live_virtual_lane(monkeypatch):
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

    def module(n, ident, w2, size):
        header = struct.pack('<5I', 0x6c6c6942, ident, w2, n - 20, size)
        return hashlib.sha256(header + bytes((i * 17 + 3) & 255 for i in range(20, n))).hexdigest()

    # Build the fake driver's table with two synthetic recipe fingerprints.
    # All production validation code runs, including the independent board query.
    rows = [[1, 10, 0xffffffff, 0], [1, 30, 6, 0],
            *[[3, 2048, 0x01000000 + k, 2] for k in (14, 15, 6, 7)], [1, 64, 8, 0]]
    cmd = [0x14000a, 0, 0xa4, 0x40000000, 1, 1, 0x22, 2, 0x83e, 0,
           0x140007, 0x01000000, 0xc, 0x40000000, 1, 1, 256,
           0x140006, 0x06000001, 2, 1, 1, 4]
    body = khost.body
    profiles = body('ua_mkii_classic.h')
    for rid in (2075, 2070):
        cmd[9] = rid
        pin = classic.recipe_pin(dict(render_id=rid, scratch=[512, 288, 0],
                                     private_rows=rows, commands=cmd,
                                     resources=[module(64, 0xf00001, 0x02000000, 3),
                                                module(60, 0xf00002, 1, 2)]))
        profiles, count = re.subn(rf'({rid}, \d+, ")[0-9a-f]{{64}}', rf'\g<1>{pin}', profiles)
        assert count == 1
    monkeypatch.setattr(khost, 'body', lambda src: profiles if src == 'ua_mkii_classic.h' else body(src))
    swap.run(driver + strips.c_words('cmd', cmd).replace('const ', '') +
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
static struct ua_pool_usage held[4];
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
static void stop_in_service(void)
{
    assert(!timer_locked && !dma_locked && !dev.lock.held);
    assert(pos[2]!=target[2]);
    dev.audio.mkii_stops++;
    dev.audio.running_subs=2;
    dev.audio.mkii_play_stopped=true;
    on_tick=NULL;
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
