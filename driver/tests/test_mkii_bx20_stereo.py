# SPDX-License-Identifier: GPL-2.0-only
"""Retained strip ownership and stereo calibration under synthetic ring traffic."""

import re

import csrc
import khost
import test_mkii_live_insert as live


def stereo_source(monkeypatch):
    driver = live.live_source(monkeypatch)
    stubs = live.strips.HOST_STUBS.replace(
        'if (on_fw_read)', 'if (firmware_error) return firmware_error;\n\tif (on_fw_read)')
    monkeypatch.setattr(live.strips, 'HOST_STUBS',
                        'static int firmware_error;\n' + stubs + 'static const u32 *bx_reply;\n')
    monkeypatch.setattr(live.swap.service, 'READ_FAKE',
                        live.swap.service.READ_FAKE.replace('= observed;', '= bx_reply ? bx_reply[k] : observed;'))
    # Only the carrier, channel counts, tap bits, calibration destinations and
    # marker bounds matter here. Use generated bodies under a test-only pin.
    rows = [[1, 10, 0xffffffff, 0], [1, 30, 6, 0],
            *[[3, 2048, 0x01000000 + k, 2] for k in (14, 15, 6, 7)], [1, 96, 8, 0],
            *[[1, 4, 0x06000000 + i, 0] for i in range(7, 33)], [3, 633955, 0x06000021, 0]]
    cmd = [0x14000a, 0, 0xa4, 0x40000000, 2, 2, 0x22, 2, 0x83e, 2181,
           0x140007, 0x01000000, 0xc, 0x40000000, 2, 2, 2048,
           0x140004, 0x01000010, 0, 26, 0x140006, 0x06000001, 2, 2, 2, 4]
    pin = live.classic.recipe_pin(dict(render_id=2181, scratch=[2048, 2624, 0],
                                       private_rows=rows, commands=cmd,
                                       resources=[live.module(64, 0xf00001, 0x02000000, 3),
                                                  live.module(60, 0xf00002, 1, 2)]))
    body = khost.body
    profiles, n = re.subn(r'(\.id = 2181, .*\.stereo = true,\s*\.pin = ")[0-9a-f]{64}', rf'\g<1>{pin}',
                          body('ua_mkii_classic.h'))
    assert n == 1
    # Simulate clock loss during the real atomic placement and rollback.
    placement = 'static bool lose_clock;\n' + body('ua_plugin_place.c').replace(
        'ret = ua_pool_reserve_batch(',
        'if (lose_clock) ua->audio.clock_lock_changes += 2;\n\t\tret = ua_pool_reserve_batch(')
    sources = {'ua_mkii_classic.h': profiles, 'ua_plugin_place.c': placement}
    monkeypatch.setattr(khost, 'body', lambda src: sources[src] if src in sources else body(src))
    return (driver + live.MULTI_HELPERS + live.strips.c_words('bx_cmd', cmd).replace('const ', '') +
            'static struct ua_plugin_private bx_rows[] = {' +
            ','.join('{' + ','.join(map(str, r)) + '}' for r in rows) + '};\n')


PAIR_IO = r'''
static struct ua_plugin_instance pair(unsigned first)
{
    uintptr_t p=(uintptr_t)bx_cmd;
    struct ua_plugin_instance q=lane_stage(first,2181);
    q.reserved[0]=((25+first)<<16)|(24+first);
    q.reserved[1]=ARRAY_SIZE(bx_cmd);
    q.reserved[2]=(u32)p;
    q.reserved[3]=(u64)p>>32;
    q.reserved[4]=0x0a400800;
    q.n_private=ARRAY_SIZE(bx_rows);
    q.privates=(uintptr_t)bx_rows;
    return q;
}
static int read_bx(struct ua_plugin_instance *q,u32 row,u32 word,const u32 *reply,unsigned n)
{
    u32 out[16]={};
    struct ua_plugin_instance req={
        .struct_size=sizeof(req), .op=UA_PLUGIN_INST_SERVICE, .handle=q->handle, .epoch=q->epoch,
        .reserved={(row<<24)|word,0,0,0,n}, .privates=(uintptr_t)out
    };
    assert(n<=ARRAY_SIZE(out));
    bx_reply=reply;
    int ret=SEND(req);
    bx_reply=NULL;
    if (!ret) assert(!memcmp(out,reply,n*sizeof(u32)));
    else for (unsigned i=0;i<n;i++) assert(!out[i]);
    return ret;
}
static int edit_bx(struct ua_plugin_instance *q,u32 *data,unsigned count)
{
    uintptr_t p=(uintptr_t)data;
    struct ua_plugin_instance req={
        .struct_size=sizeof(req), .op=UA_PLUGIN_INST_SERVICE, .handle=q->handle, .epoch=q->epoch,
        .reserved={0,count,(u32)p,(u64)p>>32}
    };
    return SEND(req);
}
#define ONE 0x3f800000u
'''


def test_stereo_lifecycle(monkeypatch):
    assert 'MODULE_INFO(mkii_bx20st, "1");' in csrc.source('ua_core.c')
    driver = stereo_source(monkeypatch)
    # The monitor tests check the hardware sample order. Stand in for the
    # link gate here, changing its sample on a late DMA refusal.
    driver = driver.replace('#define ua_mkii_link_failure(u,c) (insert_link ? NULL : "link")', r'''
static unsigned link_checks;
static bool reply_position_delayed;
static const char *ua_mkii_link_failure(struct ua_device *u, struct ua_mkii_check *check)
{
    assert(u->lock.held);
    link_checks++;
    if (check) {
        check->dsp1_sampled = true;
        check->dsp1_status = dma_busy ? 0x9600 : reply_position_delayed ? 0x20000000 : 0x10000000;
    }
    return insert_link ? NULL : "link";
}''')
    monkeypatch.setattr(live.swap.service, 'READ_FAKE', live.swap.service.READ_FAKE.replace(
        'deliver(d, r, e[2] + 2);', 'if (service_mode != 7) deliver(d, r, e[2] + 2);'))
    live.swap.run(driver + PAIR_IO + r'''
static void mix(u32 *data,u32 seq)
{
    const u32 matrix[]={1,9,10,11,12,13,26,633954};
    const u32 mix[]={1,9,18,20,19,21,26,633954};
    u32 dry=seq==29 ? ONE : seq==35 ? 0 : 0x3f6c0535;
    u32 wet=seq==29 ? 0 : seq==35 ? ONE : 0x3ec64bf8;
    const u32 values[]={seq,seq,dry,dry,wet,wet,seq,seq};
    const u32 stereo[]={seq,seq,ONE,0,0,ONE,seq,seq};
    for (unsigned j=0;j<8;j++) {
        data[4*j]=0x140004;
        data[4*j+1]=0x21000000+(seq==23 ? matrix[j] : mix[j]);
        data[4*j+2]=0;
        data[4*j+3]=seq==23 ? stereo[j] : values[j];
    }
}
static void check_quota(struct ua_plugin_instance q, unsigned pool, bool lost)
{
    struct ua_pool_usage base[4], held[4], after[4];
    struct ua_pool_owner *pools=host.dsp[1].pools;
    struct ua_pool_lease spacer, hole;
    unsigned queries=host.board_queries, admitted=host.admitted, next=host.next_handle;
    unsigned tx=host.dsp[1].tx_xacts, tx0=host.dsp[0].tx_xacts, catalog=host.catalog_count;
    unsigned long until=host.payload_until;
    assert(!ua_pool_read_usage(pools,base));
    unsigned instances=host.n_instances;
    if (q.render_id!=2181) {
        assert(!ua_pool_reserve(pools,3,base[3].largest_request_words,&spacer,false,&spacer));
    } else if (pool==2) {
        /* Fail after raising pool 1 scratch. */
        assert(!ua_pool_reserve(pools,2,base[2].largest_request_words,&spacer,false,&spacer));
    } else {
        /* Two free extents with ample total room but no contiguous delay line.
         * The last row fails after shared and private holds were acquired. */
        assert(!ua_pool_reserve(pools,3,400000,&hole,false,&hole));
        assert(!ua_pool_reserve(pools,3,base[3].largest_request_words-800000,&spacer,false,&spacer));
        assert(!ua_pool_release(pools,&hole));
    }
    assert(!ua_pool_read_usage(pools,held));
    lose_clock=lost;
    assert(SEND(q)==(lost ? -EIO : -EDQUOT) && !q.handle && !q.epoch);
    lose_clock=false;
    assert(caps()==(lost ? 0 : 15) && dev.audio.clock_lock_changes==(lost ? 2u : 0u));
    assert(host.n_instances==instances && !host.mkii_failed && host.next_handle==next);
    assert(host.board_queries==queries+1 && host.admitted==admitted+1 && !host.refused);
    assert(host.dsp[0].tx_xacts==tx0+1 && host.dsp[1].tx_xacts==tx);
    assert(host.payload_until==until && host.catalog_count==catalog);
    assert(!ua_pool_read_usage(pools,after) && !memcmp(held,after,sizeof(held)));
    assert(!ua_pool_release(pools,&spacer));
    assert(!ua_pool_read_usage(pools,after) && !memcmp(base,after,sizeof(base)));
}
static void fail_resource_array(void)
{
    /* After the board response, allocate the instance but fail in->res. */
    assert(pos[0]!=target[0]);
    k_fail_at=k_allocs+2;
    on_tick=NULL;
}
static void fail_private_rows(void)
{
    if (pos[2]!=target[2] && uploads()==6) {
        /* Complete the second upload, refuse the private row transaction. */
        assert(host.n_instances==1 && !caps());
        fail_put_at=nputs;
        on_tick=NULL;
    }
}
static void check_strips(struct ua_plugin_instance *q)
{
    u32 generation;
    mutex_lock(&dev.lock);
    assert(!ua_strips_override_target(&dev,1,q->reserved[0],host.epoch,&generation,0x83e));
    assert(generation==plain->gen);
    mutex_unlock(&dev.lock);
}
static void add_mono_peers(struct ua_plugin_instance *q,unsigned peer)
{
    struct ua_plugin_inst *in=owned(&file_a,q);
    struct ua_plugin_instance a=lane_stage(peer,2075), b=lane_stage(peer+1,2075);
    struct ua_pool_usage before[4], after[4];
    unsigned c=dev.dsp[1].cmd.write_ptr;
    u32 head=in->lease[in->n_res].base, tap=in->lease[in->n_res+6].base;
    assert(!ua_pool_read_usage(host.dsp[1].pools,before));
    check_quota(a,3,false);
    check_tap(q);
    assert(!SEND(a) && host.n_instances==2 && caps()==12);
    check_tap(q);
    confirm(&a);
    assert(!SEND(b) && host.n_instances==3 && caps()==12);
    struct ua_plugin_instance start=checked_start(&b);
    assert(!SEND(start) && caps()==12);
    check_tap(q);
    assert(!destroy(&file_a,a.handle) && host.n_instances==2 && caps()==15);
    assert(!destroy(&file_a,b.handle) && host.n_instances==1 && caps()==15);
    check_tap(q);
    assert(in==owned(&file_a,q) && in->started && in->synch==q->reserved[0] && in->mkii_taps==127);
    assert(in->lease[in->n_res].base==head && in->lease[in->n_res+6].base==tap);
    assert(!ua_pool_read_usage(host.dsp[1].pools,after) && !memcmp(before,after,sizeof(before)));
    /* No command for either peer may stop or restore either BX channel. */
    for (;c!=dev.dsp[1].cmd.write_ptr;c=(c+1)&1023) {
        u32 *slot=slots[2][c];
        if (slot[0]==UA_INST_CMD_SYNCH)
            assert(slot[1]==a.reserved[0] || slot[1]==b.reserved[0]);
        if (slot[0]==UA_INST_CMD_INPUT)
            assert(slot[1]==24+peer || slot[1]==25+peer);
    }
}
enum scenario { OK, ORPHAN, BAD_WIDTH, BAD_POST_WIDTH, BAD_MATRIX, BAD_MIX, STALE_MARKER,
                SECOND_PAIR, PAIR_FIRST, CANCEL_STAGE, PARTIAL, LOST_PLACEMENT, RETIRE_STOP,
                START_REFUSED_SOLO, READ_TIMEOUT, READ_TIMEOUT_SOLO, START_EPOCH,
                START_REFUSED, START_UNPROVEN };
static unsigned prefix;
static void lose_epoch(void)
{
    assert(!dma_locked && !timer_locked && pos[2]!=target[2]);
    host.epoch++;
    on_tick=NULL;
}
static void lose_dma_check(void)
{
    assert(!dma_locked && !timer_locked && pos[2]!=target[2]);
    dma_busy=true;
    on_tick=NULL;
}
static int fail_reply_position(int ring)
{
    assert(ring==2 || ring==3);
    if (ring==2)
        return 0;
    assert(dev.dsp[1].cmd.hw_pos==target[2] && pos[3]!=target[3]);
    if (!reply_position_delayed) {
        /* Time passes during response POSITION, after command POSITION
         * has already reported retirement in this same poll. */
        jiffies+=UA_XACT_WAIT_MS;
        reply_position_delayed=true;
    }
    return -EIO;
}
static void stall_reply_position(void)
{
    assert(!dev.lock.held && pos[2]!=target[2] && pos[3]!=target[3]);
    pos_error=fail_reply_position;
    on_tick=NULL;
}
static void run_pair(unsigned first,enum scenario fault)
{
    const bool desktop=true;
    const bool read_timeout=fault==READ_TIMEOUT || fault==READ_TIMEOUT_SOLO;
    char pins[321];
    struct snd_pcm_runtime runtime[2] = {};
    struct snd_pcm_substream play = {&dev, 0, runtime}, rec = {&dev, 1, runtime+1};
    struct ua_plugin_instance q={.render_id=2054}, bad, a, b;
    setup();
    assert(!ua_mkii_stereo_synch(&host,0x00190018));
    host.mkii_live_insert=true;
    host.mkii_virtual=2;
    assert(!ua_mkii_stereo_synch(&host,0x00190018));
    host.mkii_virtual=4;
''' + live.insert.VIRTUAL_SETUP + r'''
    struct ua_pool_usage baseline[4], after[4], held[4];
    assert(!ua_pool_read_usage(host.dsp[1].pools,baseline));
    assert(!ua_pcm_open(&rec) && !ua_pcm_open(&play));
    dev.audio.transport_gen=1;
    dev.audio.transport_running=dev.audio.period_timer_running=dev.mkii_prepared=true;
    ax_control=UA_AX_CTRL_START;
    dev.audio.running_subs=3;
    dev.mixer_rb_data[2]=12 | (18 << 8);
    assert(caps()==3 && !ua_mkii_classic_lookup(11,2181));
    unsigned peer=first^2;
    bq_table[2075-0x800]=bq_table[2181-0x800]=0x81000000;
    unsigned queries, sent, initial=dev.dsp[1].cmd.write_ptr;
    if (fault==PARTIAL) {
        q=pair(first);
        on_tick=fail_private_rows;
        assert(SEND(q)==-EBUSY && !on_tick && !q.handle && !q.epoch && !caps());
        fail_put_at=~0u;
        struct ua_plugin_inst *orphan=list_first_entry(&host.instances,struct ua_plugin_inst,node);
        assert(host.mkii_failed && host.n_instances==1 && uploads()==7 && !host.dsp[1].releases);
        assert(!orphan->owner && orphan->placed && !orphan->started && !orphan->loaded);
        assert(orphan->synch==q.reserved[0] && orphan->strip_override && orphan->scratch_claim);
        for (unsigned i=0;i<orphan->n_res+orphan->n_priv;i++) assert(orphan->lease[i].cookie);
        assert(!ua_pool_read_usage(host.dsp[1].pools,held) && memcmp(held,baseline,sizeof(held)));
        check_strips(&q);
        ua_plugin_file_release(&file_a);
        goto close;
    }
    if (fault==PAIR_FIRST || fault==CANCEL_STAGE || fault==START_REFUSED_SOLO || fault==READ_TIMEOUT_SOLO)
        goto stage;
    if (fault==OK) {
        bad=pair(first);
        int objects=k_objects;
        on_tick=fail_resource_array;
        assert(SEND(bad)==-ENOMEM && !on_tick && k_allocs>=k_fail_at && k_objects==objects);
        k_fail_at=0;
        assert(!bad.handle && !host.n_instances && host.next_handle==1 && caps()==3);
        assert(!ua_pool_read_usage(host.dsp[1].pools,after) && !memcmp(baseline,after,sizeof(after)));
        firmware_error=-EDQUOT;
        assert(SEND(bad)==-EIO && caps()==3);
        firmware_error=-ENOSPC;
        assert(SEND(bad)==-EIO && caps()==3);
        firmware_error=0;
    }
    a=lane_stage(peer,2075);
    assert(!SEND(a));
    confirm(&a);
    b=lane_stage(peer+1,2075);
    assert(!SEND(b));
    confirm(&b);
    /* Each half of a requested pair conflicts before the license query. */
    bad=pair(peer);
    assert(SEND(bad)==-EBUSY);
    assert(!destroy(&file_a,a.handle) && SEND(bad)==-EBUSY);
    a=lane_stage(peer,2075);
    assert(!SEND(a));
    confirm(&a);
    if (fault==LOST_PLACEMENT) {
        check_quota(pair(first),3,true);
        ua_plugin_file_release(&file_a);
        goto close;
    }
    if (fault==OK) {
        check_quota(pair(first),2,false);
        check_quota(pair(first),3,false);
        check_tap(&a);
        check_tap(&b);
    }
    queries=host.board_queries;
    q=pair(first);
    /* Stand in for the other two pinned families in the admission step.
     * The third request must fail before any board or placement work. */
    struct ua_plugin_inst *left=owned(&file_a,&a), *right=owned(&file_a,&b);
    left->render_id=2120;
    right->render_id=2130;
    sent=nbells;
    assert(SEND(q)==-ENOSPC && nbells==sent && host.board_queries==queries);
    assert(ua_mkii_mix_fits(&host,(u32[]){2054},1));
    left->render_id=2181;
    assert(!ua_mkii_mix_fits(&host,(u32[]){2120},1));
    right->render_id=2120;
    assert(!ua_mkii_mix_fits(&host,(u32[]){2130},1));
    right->render_id=2075;
    assert(!ua_mkii_mix_fits(&host,(u32[]){2054,2130,2120},3));
    right->mkii_chain.count=2;
    right->mkii_chain.effect[0].id=2075;
    right->mkii_chain.effect[1].id=2130;
    assert(!ua_mkii_mix_fits(&host,(u32[]){2054,2120},2));
    assert(ua_mkii_mix_fits(&host,(u32[]){2054,2130},2));
    right->mkii_chain.count=0;
    left->render_id=2075;
    const u32 invalid[]={0x00180019,0x001a0019,0x001b0018,0x001d001c,0x00200018};
    for (unsigned i=0;i<ARRAY_SIZE(invalid);i++) {
        bad=q;
        bad.reserved[0]=invalid[i];
        assert(SEND(bad)==-EPERM);
    }
    bad=lane_stage(0,2181);
    cmd[16]=2048;
    bad.reserved[0]=q.reserved[0];
    assert(SEND(bad)==-EPERM);
    cmd[16]=256;
    bx_cmd[5]=1;
    assert(SEND(q)==-EPERM);
    bx_cmd[5]=2;
    assert(host.board_queries==queries);
stage:
    queries=host.board_queries;
    q=pair(first);
    assert(!SEND(q) && host.board_queries==queries+1 && caps()==12);
    struct ua_plugin_inst *in=owned(&file_a,&q);
    assert(in && in->mkii_profile->stereo && !in->started && in->mkii_sequence==23);
    if (fault==CANCEL_STAGE) {
        assert(!destroy(&file_a,q.handle) && !host.n_instances && caps()==3);
        assert_no_routes(initial);
        check_strips(&q);
        assert(!ua_pool_read_usage(host.dsp[1].pools,after) && !memcmp(baseline,after,sizeof(after)));
        goto close;
    }
    const u32 width[]={2,2}, mono[]={1,1};
    if (fault==BAD_WIDTH) {
        struct ua_plugin_instance early={
            .struct_size=sizeof(q), .op=UA_PLUGIN_INST_START, .handle=q.handle, .epoch=q.epoch
        };
        assert(!read_bx(&q,0,7,(u32[]){0x83e},1));
        assert(!read_bx(&q,0,9,(u32[]){2181},1));
        assert(!read_bx(&q,1,4,(u32[]){0},1) && !read_bx(&q,6,4,(u32[]){4},1));
        assert(!read_bx(&q,0,1,width,2) && !read_bx(&q,6,1,width,2));
        assert(caps()==12 && SEND(early)==-EPERM && !in->started);
        k_log_reset();
        assert(read_bx(&q,1,1,mono,2)==-EPROTO);
        assert(K_HAS("render=2181 SERVICE read staged row=1 word=1 count=2 cmd_elapsed_ms=1 err="));
        goto failed;
    }
    assert(!read_bx(&q,0,1,width,2) && !read_bx(&q,1,1,width,2));
    assert(!read_bx(&q,6,1,width,2));
    struct ua_plugin_instance start=checked_start(&q);
    unsigned c=dev.dsp[1].cmd.write_ptr;
    if (fault==START_REFUSED || fault==START_REFUSED_SOLO) {
        /* Fail any slot, or the DMA guard after packing the entire packet. */
        assert(!ua_pool_read_usage(host.dsp[1].pools,held));
        sent=nbells;
        unsigned before=nputs;
        if (prefix==9 || fault==START_REFUSED_SOLO) dma_busy=true;
        else fail_put_at=nputs+prefix;
        k_log_reset();
        assert(SEND(start)==-EBUSY && nbells==sent && !in->started);
        assert(!K_HAS("cmd_elapsed_ms="));
        if (dma_busy) assert(nputs==before+9);
        dma_busy=false;
        fail_put_at=~0u;
        assert(caps()==268 && dev.dsp[1].cmd.write_ptr==c);
        assert(!ua_pool_read_usage(host.dsp[1].pools,after) && !memcmp(held,after,sizeof(held)));
        if (fault==START_REFUSED_SOLO) {
            assert(!destroy(&file_a,q.handle) && nbells==sent+1 && caps()==3);
            assert(!host.n_instances && host.dsp[1].releases==2 && !host.dsp[1].stops);
            assert_no_routes(initial);
            goto close;
        }
        /* Both synthetic modules are shared with the mono peers. */
        assert(!destroy(&file_a,q.handle) && nbells==sent && caps()==15);
        assert(dev.dsp[1].cmd.write_ptr==c && host.n_instances==2);
        check_tap(&a);
        check_tap(&b);
        assert(!destroy(&file_a,b.handle) && !destroy(&file_a,a.handle));
        goto close;
    }
    if (fault==START_UNPROVEN || fault==START_EPOCH) {
        /* The ring may advance through any prefix of the START packet.
         * This models command consumption, not the resulting routes. */
        unsigned progress=fault==START_EPOCH ? 9 : prefix;
        assert(!ua_pool_read_usage(host.dsp[1].pools,held));
        sent=nbells;
        k_log_reset();
        consume_limit=consumed+progress;
        if (progress==9) on_tick=fault==START_EPOCH ? lose_epoch : lose_dma_check;
        assert(SEND(start)==(progress==9 ? -ESTALE : -ETIMEDOUT));
        assert(K_HAS(first ? "render=2181 START synch=0x001b001a" : "render=2181 START synch=0x00190018"));
        bool retired=progress==9 && fault!=START_EPOCH;
        assert(K_HAS(retired ? "cmd_elapsed_ms=1 err=" : "cmd_elapsed_ms=-1 err="));
        assert(K_HAS(retired ? "status completion=0x00009600" : "status before_publish=0x10000000"));
        if (fault==START_EPOCH) assert(K_HAS("phase=poll check=epoch"));
        else if (progress==9) assert(dma_busy && K_HAS("phase=retired check=dma_busy"));
        assert(!on_tick);
        dma_busy=false;
        assert(nbells==sent+1 && pos[2]==((c+progress)&1023) && target[2]==((c+9)&1023));
        assert(host.dsp[1].quarantined && in->started && host.xact_count==(progress!=9));
        /* A late drain lets us reclaim the transaction, never the resources
         * whose route was not established. Do not retry START or STOP. */
        consume_limit=~0u;
        fpga_tick();
        mutex_lock(&dev.lock);
        ua_xact_reclaim(&dev);
        mutex_unlock(&dev.lock);
        assert(!host.xact_count && host.dsp[1].quarantined && nbells==sent+1);
        assert(SEND(start)<0 && nbells==sent+1);
        assert(!ua_pool_read_usage(host.dsp[1].pools,after) && !memcmp(held,after,sizeof(held)));
        goto failed;
    }
    k_log_reset();
    assert(!SEND(start) && in->started && !K_HAS("cmd_elapsed_ms="));
    if (read_timeout) {
        /* First running directory read with or without the mono peers. */
        const unsigned checks=link_checks, puts=nputs, replies=replies_made;
        const unsigned resp=pos[3];
        unsigned positions[ARRAY_SIZE(pos_reads)];
        memcpy(positions,pos_reads,sizeof(positions));
        sent=nbells;
        service_mode=7;
        on_tick=stall_reply_position;
        assert(read_bx(&q,0,0,(u32[]){0x40000000,2,2},3)==-ETIMEDOUT);
        assert(!on_tick && reply_position_delayed);
        pos_error=NULL;
        reply_position_delayed=false;
        assert(K_HAS("render=2181 SERVICE read running row=0 word=0 count=3 cmd_elapsed_ms=1 err=-110"));
        assert(K_HAS("status before_publish=0x10000000") && !K_HAS("status completion="));
        assert(K_HAS("ended -110 after 1001 ms") && K_HAS("resp POSITION after publication ok=1 failed=1 first_err=-5"));
        assert(link_checks==checks+1 && nputs==puts+2 && replies_made==replies);
        assert(bells[sent&15]==3 && bells[(sent+1)&15]==2);
        positions[2]+=3;
        positions[3]+=4;
        assert(!memcmp(positions,pos_reads,sizeof(positions)));
        assert(nbells==sent+2 && pos[2]==target[2] && pos[3]!=target[3]);
        assert(service_addr==in->lease[in->n_res].base && pos[3]==resp);
        locked_reclaim();
        assert(host.xact_count==1 && host.xact_bytes==4096 && !host.xact_waiting && host.dsp[1].quarantined);
        reply_on(1,(u32[]){0x80010005,0,0x40000000,2,2},5);
        locked_reclaim();
        assert(!host.xact_count && !host.xact_bytes && host.dsp[1].quarantined && nbells==sent+2);
        goto failed;
    }
    if (fault==PAIR_FIRST) {
        assert(host.n_instances==1 && caps()==15);
    } else {
        struct ua_board_query query={.struct_size=sizeof(query)};
        assert(host.n_instances==3 && caps()==12);
        assert(ua_plugin_ioctl_board_query(&dev,(unsigned long)&query)==-EBUSY);
    }
    assert(slots[2][c][1]==0x00200018+first && slots[2][c+1][1]==0x00200019+first);
    assert(slots[2][c+2][1]==q.reserved[0] && slots[2][c+2][2]==in->lease[in->n_res].base);
    for (unsigned i=0;i<2;i++) {
        bad=lane_stage(first+i,2075);
        assert(SEND(bad)==-EBUSY && host.board_queries==queries+1);
        for (unsigned j=0;j<3;j++)
            assert(slots[2][c+3+3*i+j][1]==24+first+i);
    }
    u32 words[32], cut[]={0x140004,0x21000006,0,1};
    mix(words,23);
    assert(edit_bx(&q,words,32)==-EPERM);
    assert(!read_bx(&q,0,1,width,2));
    assert(edit_bx(&q,words,32)==-EPERM);
    if (fault==BAD_POST_WIDTH) {
        assert(read_bx(&q,6,1,mono,2)==-EPROTO);
        goto failed;
    }
    assert(!read_bx(&q,6,1,width,2));
    for (u32 seq=23;seq<=35;seq+=3) {
        mix(words,seq);
        words[11]^=1;
        assert(edit_bx(&q,words,32)==-EPERM);
        words[11]^=1;
        assert(!edit_bx(&q,words,32) && in->mkii_sequence==seq+3);
        assert(edit_bx(&q,words,32)==-EPERM);
        if (seq==23) {
            u32 value[]={23,ONE,0,0,ONE};
            if (fault==BAD_MATRIX) {
                value[3]=ONE;
                assert(read_bx(&q,33,9,value,5)==-EPROTO);
                goto failed;
            }
            assert(!read_bx(&q,33,9,value,5));
        } else {
            u32 value[]={words[11],words[19],words[15],words[23]};
            assert(!read_bx(&q,33,9,&seq,1));
            if (seq==35 && fault==BAD_MIX) {
                value[2]^=1;
                assert(read_bx(&q,33,18,value,4)==-EPROTO);
                goto failed;
            }
            assert(!read_bx(&q,33,18,value,4));
        }
        assert(!read_bx(&q,33,26,&seq,1));
        if (seq<35) {
            mix(words,seq+3);
            assert(edit_bx(&q,words,32)==-EPERM);
        } else assert(edit_bx(&q,cut,4)==-EPERM);
        if (fault==STALE_MARKER && seq==35) {
            assert(read_bx(&q,33,633954,(u32[]){32},1)==-EPROTO);
            goto failed;
        }
        assert(!read_bx(&q,33,633954,&seq,1));
    }
    assert(!edit_bx(&q,cut,4));
    if (fault==PAIR_FIRST) {
        add_mono_peers(&q,peer);
        assert(!destroy(&file_a,q.handle) && !host.n_instances && caps()==3);
        goto close;
    }
    check_tap(&a);
    check_tap(&b);
    if (fault==SECOND_PAIR) {
        assert(!destroy(&file_a,b.handle) && !destroy(&file_a,a.handle));
        assert(host.n_instances==1 && caps()==15);
        bad=pair(peer);
        sent=nbells;
        assert(SEND(bad)==-ENOSPC && host.board_queries==queries+1 && nbells==sent);
        check_tap(&q);
        assert(!destroy(&file_a,q.handle) && caps()==3);
        goto close;
    }
    if (fault==ORPHAN) {
        sent=nbells;
        ua_plugin_file_release(&file_a);
        assert(!caps() && nbells==sent && host.n_instances==3);
    } else {
        assert(!ua_pool_read_usage(host.dsp[1].pools,held));
        c=dev.dsp[1].cmd.write_ptr;
        if (fault==RETIRE_STOP) {
            sent=nbells;
            on_tick=stop_in_service;
            assert(destroy(&file_a,q.handle)==-ESTALE && !on_tick && host.dsp[1].quarantined);
            assert(!ua_pool_read_usage(host.dsp[1].pools,after) && !memcmp(held,after,sizeof(held)));
            goto failed;
        }
        assert(!destroy(&file_a,q.handle) && caps()==15);
        assert(slots[2][c][1]==q.reserved[0] && !slots[2][c][2]);
        for (unsigned j=0;j<2;j++) {
            assert(slots[2][c+1+j*4][1]==0x00200018+first+j);
            assert(slots[2][c+1+j*4][2]==plain->strip[first+j+2].header);
        }
        check_tap(&a);
        check_tap(&b);
        assert(!destroy(&file_a,b.handle) && !destroy(&file_a,a.handle));
    }
    goto close;
failed:
    assert(host.mkii_failed && !caps() && !host.dsp[1].releases && in->placed);
    assert(host.n_instances==(fault==READ_TIMEOUT_SOLO ? 1 : 3));
    if (fault!=READ_TIMEOUT_SOLO)
        assert(owned(&file_a,&a)->started && owned(&file_a,&b)->started);
    assert(destroy(&file_a,q.handle)==-EBUSY);
    ua_plugin_file_release(&file_a);
close:
    dev.audio.mkii_stops++;
    dev.audio.running_subs=2;
    assert(!ua_pcm_close(&rec) && !caps());
    if (fault==PARTIAL) {
        assert(host.n_instances==1 && !host.dsp[1].releases);
        assert(!ua_pool_read_usage(host.dsp[1].pools,after) && !memcmp(held,after,sizeof(held)));
        check_strips(&q);
    }
    dev.audio.running_subs=ax_control=0;
    assert(!ua_pcm_close(&play) && !host.n_instances && !caps());
    if (fault==PARTIAL) {
        assert_no_routes(initial);
        check_strips(&q);
    }
    if (fault==RETIRE_STOP || fault==START_UNPROVEN || fault==START_EPOCH || read_timeout) {
        assert(host.dsp[1].quarantined && !host.dsp[1].releases);
        assert(nbells==sent+(read_timeout ? 2 : 1));
        mutex_lock(&dev.lock);
        assert(!ua_plugin_dsp_admitted(&dev,1));
        mutex_unlock(&dev.lock);
    } else {
        assert(!host.dsp[1].quarantined && host.dsp[1].releases==2);
        assert(!ua_pool_read_usage(host.dsp[1].pools,after) && !memcmp(baseline,after,sizeof(after)));
        mutex_lock(&host.mutex);
        mutex_lock(&dev.lock);
        assert(!ua_strips_stop_mkii(&dev));
        mutex_unlock(&dev.lock);
        assert(!ua_plugin_fence_wait(&dev,1));
        mutex_unlock(&host.mutex);
        assert(host.dsp[1].stops==6 && host.dsp[1].releases==7);
    }
    mutex_lock(&dev.lock);
    ua_strips_free(&dev);
    mutex_unlock(&dev.lock);
    cleanup();
    assert(!k_objects && !dma_live && !sleeps_locked);
}
int main(void)
{
    for (unsigned first=0;first<=2;first+=2) {
        for (int fault=OK;fault<=START_EPOCH;fault++) run_pair(first,fault);
        for (prefix=0;prefix<=9;prefix++) {
            run_pair(first,START_REFUSED);
            run_pair(first,START_UNPROVEN);
        }
    }
    return 0;
}
''')
